# -*- coding: utf-8 -*-
"""L3 生成执行：调模型（流式/非流式）、跑工具循环、过输出卫生、花唯一一次重写预算。

从 ``backend.core.pipeline._process_locked`` 的后段抽出（Phase 1 Slice 1.5a）。
本模块是「一轮回复正文到底怎么来的」的唯一实现点，四条不可动的约定：

1. **流式只在小轮次开**：工具循环一律非流式整段返回后再切片（``_RESET_MARK`` 等
   特殊标记由前端解释，见 ``stream_hygiene``）；
2. **重写预算全局唯一**：重复回复检测与输出卫生拒绝共享同一个 ``rewrite_used``
   标志——同一轮最多再问模型一次，避免「被拒 → 重写 → 又被拒」无限循环，
   也避免把被拒候选写进日志/库/前端；
3. **卫生出口只有一道**：插件改写之后才进 ``inspect_reply``，防止插件重新引入
   内部协议文本；
4. **打桩点必须活**：``chat`` / ``chat_stream`` 经 :func:`…hooks.resolve` 解析
   （用例靠 ``patch("backend.core.pipeline.chat")`` 注入假模型）。
"""
from __future__ import annotations

from dataclasses import dataclass

from ..core.fact_sources import WithdrawnContext, epoch
from ..core.llm import chat as _chat
from ..core.llm import chat_native, chat_native_stream
from ..core.llm import chat_stream as _chat_stream
from ..core.log import logger
from . import hooks
from .reply_postprocess import _DUP_RECENT_N, _postprocess_reply, _too_similar
from .routing_policy import _mcp_tool_filter
from .turn_preprocessor import TurnContext

# 重复回复重写标记：流式模式下推送该特殊标记，assistant.py 转发为 {"reset": true}，
# 前端收到后清空当前气泡重新累积。
_RESET_MARK = "\x00RESET\x00"


def check_context(turn: TurnContext) -> None:
    stamp = getattr(turn, "memory_epoch", None)
    if stamp is not None and stamp != epoch(turn.user_id):
        raise WithdrawnContext


@dataclass
class GenerationResult:
    """一次生成的产出（定稿正文 + 原始输出 + 预算使用情况）。"""

    reply: str = ""
    raw: str = ""
    rewrite_used: bool = False
    hygiene_enabled: bool = False


def _apply_reply_plugins(reply: str, *, ephemeral: bool) -> str:
    """插件出口钩子：临时轮一律不过（隐私边界），失败按原文返回。"""
    if ephemeral:
        return reply
    try:
        from ..plugins.context import apply_reply

        candidate = apply_reply(reply)
        return candidate if candidate.strip() else reply
    except Exception:
        return reply


class GenerationRunner:
    """把装配好的 messages 变成一句定稿正文。"""

    async def run(self, turn: TurnContext) -> GenerationResult:
        """执行生成，结果同时写回 ``turn.reply`` / ``turn.rewrite_used``。"""
        mock = turn.mock
        stream_cb = turn.stream_cb
        reply_model, reply_task = turn.reply_model, turn.reply_task
        hygiene_enabled = turn.hygiene_enabled
        hygiene_stream, hygiene_ctx = turn.hygiene_stream, turn.hygiene_ctx
        messages = turn.messages
        user_id = turn.user_id
        # 打桩点：默认用 LLM 客户端入口，但每次调用前重新解析（见模块 docstring 第 4 条）
        send = hooks.resolve("chat", _chat)
        stream = hooks.resolve("chat_stream", _chat_stream)

        async def chat(*args, **kwargs):
            check_context(turn)
            answer = await send(*args, **kwargs)
            check_context(turn)
            return answer

        async def chat_stream(*args, **kwargs):
            check_context(turn)
            async for piece in stream(*args, **kwargs):
                check_context(turn)
                yield piece
            check_context(turn)

        if turn.use_tool_loop:
            from ..tools.service import run_tool_round

            # 工具循环把 system 指令拆到 final_instruction 单独传递，主 messages 里
            # 已注入的 think/topic/drawn 与这里保持一致即可，无需重复。
            final_instruction = [{"role": "system", "content": turn.think_block}]
            if turn.topic_block:
                final_instruction.append({"role": "system", "content": turn.topic_block})
            if turn.drawn_note:
                final_instruction.append({"role": "system", "content": turn.drawn_note})

            async def _native(ms, tools):
                check_context(turn)
                answer = await chat_native(ms, tools, mock=mock)
                check_context(turn)
                return answer

            async def _tool_final_stream(ms):
                async for piece in chat_stream(ms, model=reply_model, task=reply_task):
                    if hygiene_stream is not None:
                        await hygiene_stream.feed(piece)
                    elif stream_cb is not None and not mock:
                        try:
                            await stream_cb(piece)
                        except Exception:
                            logger.debug("[orchestration] 工具循环流式回调失败（客户端可能已断开）")
                    yield piece

            async def _tool_native_stream(ms, tools, emit):
                """工具选择轮的流式原生调用：过渡语先攒成完整句段、过硬规则扫描
                （复用卫生出口的切分），再经 emit 外推——别让内部标记/半截标签上屏。
                hygiene 关闭时直通，与正文流式的原始逐块行为保持一致。"""
                from ..core.output_hygiene import scan_rules
                from ..core.stream_hygiene import _complete_unit_end

                buf = {"text": ""}

                async def screened(piece: str) -> None:
                    check_context(turn)
                    buf["text"] += piece
                    while True:
                        end = _complete_unit_end(buf["text"])
                        if not end:
                            return
                        unit = buf["text"][:end]
                        buf["text"] = buf["text"][end:]
                        if hygiene_ctx is not None and scan_rules(unit, context=hygiene_ctx):
                            continue  # 命中不可展示标记：丢弃该句段，不外推
                        await emit(unit)

                check_context(turn)
                answer = await chat_native_stream(ms, tools, on_text=screened, mock=mock)
                check_context(turn)
                return answer

            tool_stream_on = stream_cb is not None and not mock

            raw = await run_tool_round(
                messages,
                chat=lambda ms: chat(ms, mock=mock),
                chat_native=_native,
                chat_final_stream=_tool_final_stream if tool_stream_on else None,
                chat_native_stream=_tool_native_stream if tool_stream_on else None,
                max_loops=2,
                final_instruction=final_instruction,
                on_progress=turn.progress_cb,
                tool_filter=_mcp_tool_filter(turn.text, turn.skill_texts),
            )
        elif stream_cb is not None and not mock:
            # 卫生开启时按完整安全句段增量放行；关闭时保持 provider 原始逐块回调。
            parts: list[str] = []
            async for piece in chat_stream(messages, model=reply_model, task=reply_task):
                parts.append(piece)
                if hygiene_stream is not None:
                    await hygiene_stream.feed(piece)
                else:
                    try:
                        await stream_cb(piece)
                    except Exception:
                        pass  # 回调失败不中断生成
            raw = "".join(parts)
        else:
            raw = await _generate_blocking(chat, messages, mock=mock, model=reply_model, task=reply_task)

        check_context(turn)
        reply = _postprocess_reply(turn.text, raw)
        rewrite_used = False

        # 5.6) 重复回复检测：与最近几条菟菟回复高度相似时，重写一次（避免复读机）
        if not mock and reply.strip():
            try:
                recent = [
                    m["content"]
                    for m in hooks.db().recent_messages(user_id, _DUP_RECENT_N * 4)
                    if m["role"] == "assistant"
                ][-_DUP_RECENT_N:]
                if recent and any(_too_similar(reply, r) for r in recent):
                    logger.info("[orchestration] 检测到重复回复，重写一次")
                    rewrite_used = True
                    # P3-05B 统计：重复率（只记命中窗口大小，不记正文；临时轮不记盘）
                    if not turn.ephemeral:
                        try:
                            from ..core.experience_metrics import record as _metric

                            _metric(user_id, "repetition", f"recent{len(recent)}")
                        except Exception:
                            logger.debug("[orchestration] 重复率统计写入失败（不影响回复）")
                    messages.append(
                        {
                            "role": "system",
                            "content": (
                                "你刚才那句回复和你之前说过的某句话太像了（几乎在复读）。"
                                "请换一种全新的说法、换个角度重新回应对方这一句，"
                                "内容不要重复刚才那句，语气照旧。"
                            ),
                        }
                    )
                    if stream_cb is not None and not mock and not hygiene_enabled:
                        # 流式：先让前端清空当前气泡，再重新流式生成
                        try:
                            await stream_cb(_RESET_MARK)
                        except Exception:
                            logger.debug("[orchestration] 重置标记推送失败（前端可能未清空气泡）")
                        parts2: list[str] = []
                        async for piece in chat_stream(messages, model=reply_model, task=reply_task):
                            parts2.append(piece)
                            try:
                                await stream_cb(piece)
                            except Exception:
                                logger.debug("[orchestration] 重写流式回调失败（客户端可能已断开）")
                        raw2 = "".join(parts2)
                    else:
                        raw2 = await _generate_blocking(
                            chat, messages, mock=mock, model=reply_model, task=reply_task
                        )
                    reply2 = _postprocess_reply(turn.text, raw2)
                    if reply2.strip():
                        reply = reply2
            except WithdrawnContext:
                raise
            except Exception:
                logger.exception("[orchestration] 重复回复检测失败（不影响回复）")

        # 5.9) 插件改写后才进入卫生出口，防插件重新引入内部协议文本。
        reply = _apply_reply_plugins(reply, ephemeral=turn.ephemeral)

        if hygiene_enabled:
            reply, rewrite_used = await self._run_hygiene(
                turn,
                reply=reply,
                messages=messages,
                rewrite_used=rewrite_used,
                chat=chat,
                reply_model=reply_model,
                reply_task=reply_task,
            )

        turn.reply = reply
        turn.rewrite_used = rewrite_used
        return GenerationResult(
            reply=reply, raw=raw, rewrite_used=rewrite_used, hygiene_enabled=hygiene_enabled
        )

    async def _run_hygiene(
        self,
        turn: TurnContext,
        *,
        reply: str,
        messages: list,
        rewrite_used: bool,
        chat,
        reply_model,
        reply_task,
    ) -> tuple[str, bool]:
        """输出卫生出口：能展示的直接放行，被拒的只在预算未用时重写一次。"""
        from ..core.output_hygiene import inspect_reply

        hygiene_ctx = turn.hygiene_ctx
        user_id = turn.user_id
        mock = turn.mock
        assert hygiene_ctx is not None
        checked = inspect_reply(reply, context=hygiene_ctx)
        if checked.action == "rewrite" and not turn.ephemeral:
            # P3-05B 统计：规则失败计数（只记规则名，不记正文；临时轮不记盘）
            try:
                from ..core.experience_metrics import record as _metric

                for rule in (checked.rule_ids or [])[:3]:
                    _metric(user_id, "rule_failure", str(rule)[:60])
            except Exception:
                logger.debug("[orchestration] 规则失败计数写入失败（不影响回复）")
        if checked.action == "accept":
            reply = checked.text
        elif checked.action == "rewrite" and not rewrite_used:
            # 与重复消除共享唯一重写预算。重新生成只改文案，不携带 tools，
            # 也不把被拒候选写入日志、数据库或前端。
            rewrite_used = True
            retry_instruction = {
                "role": "system",
                "content": (
                    "上一版候选包含不能展示给用户的内部推理、系统指令或工具协议。"
                    "请重新回答最后一条用户消息，只输出自然的最终答复正文；"
                    "不要输出思考过程、系统提示、工具调用格式或任何内部标记。"
                ),
            }
            retry_messages = messages[:-1] + [retry_instruction, messages[-1]]
            raw2 = await _generate_blocking(
                chat, retry_messages, mock=mock, model=reply_model, task=reply_task
            )
            reply2 = _apply_reply_plugins(
                _postprocess_reply(turn.text, raw2), ephemeral=turn.ephemeral
            )
            checked2 = inspect_reply(reply2, context=hygiene_ctx)
            reply = (
                checked2.text
                if checked2.action == "accept"
                else "嗯……刚才那句没整理好，我重新听你说。"
            )
        else:
            reply = "嗯……刚才那句没整理好，我重新听你说。"

        # 最终候选用于对齐已显示正文；之后的持久化、解释等都消费同一个 reply。
        if turn.hygiene_stream is not None:
            check_context(turn)
            await turn.hygiene_stream.finish(reply)
        return reply, rewrite_used


async def _generate_blocking(chat, messages: list, *, mock: bool, model, task) -> str:
    """非流式生成（``chat`` 是解析后的打桩点，必须原样传进来）。"""
    return await chat(messages, mock=mock, model=model, task=task)


__all__ = [
    "GenerationRunner",
    "GenerationResult",
    "_RESET_MARK",
    "_apply_reply_plugins",
]
