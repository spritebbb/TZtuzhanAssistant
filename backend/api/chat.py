# -*- coding: utf-8 -*-
"""SSE 流式对话接口。"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import AsyncGenerator

from fastapi import APIRouter, Form, Request
from fastapi.responses import JSONResponse, StreamingResponse

from ..core.log import logger
from ..core.pipeline import process
from ..core.current_user import current_user_id
from ..session.store import CURRENT_SESSION_ID, append_messages, get_messages
from ._schemas import ChatFeedbackResponse, OkResponse

# 公共会话 id 保持 current；数据层按当前人格映射到独立用户命名空间。
def _user_id(session_id: str) -> str:
    from ..core.persona_profiles import active_user_id

    return active_user_id()

router = APIRouter(prefix="/api", tags=["chat"])

# 后台生成任务的强引用集合：asyncio.create_task 返回的 Task 若无强引用，
# 可能在任意 await 点被 GC 回收导致 _runner 被静默取消（回复不落库）。
# 与 pipeline._memory_tasks / agent._agent_bg_tasks 同一做法。
_bg_tasks: set[asyncio.Task] = set()
_bg_by_request: dict[str, asyncio.Task] = {}

_MAX_TEXT_LENGTH = 20_000
_MAX_IMAGE_REF_LENGTH = 1_024


def _sse(obj: dict) -> str:
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


@router.post("/chat", response_class=StreamingResponse, response_model=None)
async def api_chat(
    request: Request,
    text: str = Form(""),
    session_id: str = Form(""),
    mock: bool = Form(False),
    image: str = Form(""),
    request_id: str = Form(""),
    ephemeral: bool = Form(False),
    regenerate: bool = Form(False),
):
    """SSE 流式对话：逐字推送 data: {"piece": "..."}，结束时发 {"done": "完整回复"}。

    单一会话模式：session_id 固定为 'current'。不传则自动使用固定会话；
    传了则校验是否为 'current'，其余 id 一律视为不存在。

    ephemeral=true 或文本明确表达“陪我说完但别记住”时，本轮只通过 SSE 暂时展示，
    不写 sessions、对话记忆、画像、日记或关系状态。

    regenerate=true（NP-08 重发切片）：不追加新的用户消息，直接基于现有历史
    重新生成最后一条回复；要求历史末条是 user，否则 400。与 ephemeral 互斥。

    可选 image：识图等场景下 user 消息附带的图片 URL（已落盘的 /api/images/...），
    会随 user 消息一起持久化，保证刷新/归档后仍能看到原图。
    """
    text = text.strip()
    if regenerate:
        if ephemeral:
            return JSONResponse({"ok": False, "error": "重新生成不支持临时模式"}, status_code=400)
        if image:
            return JSONResponse({"ok": False, "error": "重新生成不支持附带图片"}, status_code=400)
    if not text and not regenerate:
        return JSONResponse({"ok": False, "error": "消息为空"}, status_code=400)
    if len(text) > _MAX_TEXT_LENGTH:
        return JSONResponse({"ok": False, "error": "消息过长"}, status_code=413)
    if len(image) > _MAX_IMAGE_REF_LENGTH:
        return JSONResponse({"ok": False, "error": "图片引用过长"}, status_code=413)
    from ..core.privacy import is_ephemeral_request

    ephemeral = is_ephemeral_request(text, explicit=ephemeral)
    uid = _user_id(session_id)
    from ..core.persona_profiles import active_id
    from ..core.telemetry import TraceContext, bind_trace, duration_bucket, record_event

    trace_request_id = str(getattr(request.state, "request_id", ""))
    logical_message_id = request_id or trace_request_id
    trace = TraceContext(
        user_id=uid,
        request_id=trace_request_id,
        logical_message_id=logical_message_id,
        persona_id=active_id(),
        ephemeral=ephemeral or mock,
    )

    def _observe(event_name: str, **fields: object) -> None:
        try:
            record_event(
                uid,
                {
                    "event_name": event_name,
                    "request_id": trace_request_id,
                    "logical_message_id": logical_message_id,
                    "persona_id": trace.persona_id,
                    **fields,
                },
                ephemeral=trace.ephemeral,
            )
        except Exception:
            # 可观测性不能影响聊天主链，也不能把用户正文带进错误日志。
            logger.warning("[telemetry] event={} 记录失败", event_name)
    from ..core.reset import ResetSuperseded, reset_epoch, reset_in_progress, user_write_guard
    if reset_in_progress():
        return JSONResponse({"ok": False, "error": "正在重置，请稍后再试"}, status_code=409)
    request_epoch = reset_epoch()

    # 单一会话：无 session_id 时落到固定会话 'current'（首次写入时 store 已保证存在）
    if not session_id:
        session_id = CURRENT_SESSION_ID

    msgs = await get_messages(session_id)
    if msgs is None:
        return JSONResponse({"ok": False, "error": "会话不存在，请刷新页面"}, status_code=404)

    if regenerate:
        # 重发切片：必须站在一条 user 消息上重新生成（历史末条为 user）。
        # 语义取「你把这句话又说了一遍」：pipeline 走完全正常路径（含记账与
        # 记忆提取），本端点只跳过 sessions 侧的 user 重复落库；text 回填为
        # 落库的那条 user 消息内容。
        if not msgs or msgs[-1].get("role") != "user":
            return JSONResponse(
                {"ok": False, "error": "最后一条不是你的消息，无法重新生成"}, status_code=400
            )
        text = str(msgs[-1].get("content") or "").strip()
        if not text:
            return JSONResponse({"ok": False, "error": "原消息内容为空，无法重新生成"}, status_code=400)
        # DF-8 节流：重发本身语义合法，但连点「重新生成」会以每轮一条的速度
        # 向 long_memory 冲刷重复原文、并反复驱动情绪入账——60 秒内只放行一次。
        uid = _user_id(session_id)
        try:
            from ..core.userdb import kv_get, kv_set

            now_ts = time.time()
            last = kv_get(uid, "chat:regen_last_at")
            if last and now_ts - float(last) < 60:
                return JSONResponse(
                    {"ok": False, "error": "刚刚才重新生成过，稍等一下再试"},
                    status_code=429,
                )
            kv_set(uid, "chat:regen_last_at", str(now_ts))
        except Exception:
            logger.warning("[chat] 重发节流检查失败，按放行处理")

    if not ephemeral and not regenerate:
        # 普通对话立即持久化；临时对话只存在于当前浏览器内存。
        user_msg = {"role": "user", "content": text, "ts": time.time()}
        if image:
            user_msg["image"] = image
        try:
            async with user_write_guard(request_epoch):
                saved = await append_messages(session_id, [user_msg])
        except ResetSuperseded:
            return JSONResponse({"ok": False, "error": "请求因重置而取消"}, status_code=409)
        if not saved:
            # 会话可能在校验后被删除：用户消息不落库会静默丢失，这里明确报错
            from ..core.log import logger as _lg

            _lg.warning("[chat] 用户消息持久化失败（会话 {} 可能已不存在）", session_id)
            return JSONResponse({"ok": False, "error": "会话不存在或已删除，请刷新页面"}, status_code=410)
        _observe("session_persisted", source_ids=["session:user"], outcome="success")

    q: asyncio.Queue = asyncio.Queue()
    # 共享状态：在 _runner（后台任务）和 SSE 生成器之间传递
    _state: dict = {"pending_img": None, "explanation": None, "draft": None}
    # 累积流式已推送的文本片段（不含控制标记 \x00...\x00）：供 _cb 追加、_runner 在
    # 流式中途失败时落库「已生成的部分回复」，避免刷新/归档后这段内容丢失。
    _partial: list[str] = []
    _tool_started_at: dict[str, list[float]] = {}

    async def _cb(piece: str) -> None:
        # 控制字符包裹的标记（\x00RESET\x00 / \x00IMAGESTART\x00）只用于前端指令，
        # 不计入「已生成的回复正文」；真正的文本片段才累积，供流式中途失败时落库。
        if not (isinstance(piece, str) and piece.startswith("\x00") and piece.endswith("\x00")):
            _partial.append(piece)
        await q.put(piece)

    async def _image_cb(local_path: str) -> None:
        # 生图成功：把本地路径转成 Web URL 推给前端（前端据此渲染 <img>）
        name = Path(local_path).name
        url = f"/api/images/{name}"
        _state["pending_img"] = url
        await q.put(("__image__", url))

    async def _progress_cb(event: dict) -> None:
        # 工具循环阶段进展：把事件透传给前端（前端气泡显示「正在思考/调用 XX」）
        kind = str(event.get("type") or "")
        name = str(event.get("name") or "")
        if kind == "tool" and name:
            _tool_started_at.setdefault(name, []).append(time.monotonic())
            _observe("tool_started", source_ids=[f"tool:{name}"], outcome="started")
        elif kind == "tool_done" and name:
            starts = _tool_started_at.get(name) or []
            started = starts.pop() if starts else None
            elapsed_ms = (time.monotonic() - started) * 1000 if started is not None else None
            _observe(
                "tool_finished",
                source_ids=[f"tool:{name}"],
                duration_bucket=duration_bucket(elapsed_ms),
                outcome=("success" if event.get("ok") is True else (
                    "failure" if event.get("ok") is False else ""
                )),
                error_code=str(event.get("error_code") or ""),
            )
        await q.put(("__tool__", event))

    async def _explain_cb(snapshot: dict) -> None:
        _state["explanation"] = snapshot
        await q.put(("__explanation__", snapshot))

    async def _draft_cb(draft: dict) -> None:
        # F06：可确认的活动草稿，独立事件露出（不藏进回复正文）
        _state["draft"] = draft
        await q.put(("__draft__", draft))

    async def _runner() -> None:
        """后台生成任务：完成时自行持久化，不依赖 SSE 连接生命周期。"""
        # 设置当前会话的用户身份（工具/记忆/待办按此隔离）
        current_user_id.set(uid)
        # 设置当前会话的 SSE 推送器（供确认钩子把 confirm_request 推给前端）
        from ..tools.confirm import current_sse_push

        async def _push_event(event: dict) -> None:
            await q.put(("__confirm__", event))

        current_sse_push.set(_push_event)
        # _partial 在 api_chat 作用域定义，_cb 与 _runner 共享（流式片段累积 + 中途失败落库）
        # 总超时：process 内部虽有 LLM/子进程等各环节超时，但 to_thread 内的
        # 同步调用（embedding 下载/DNS 解析等）可能远超单环节超时，这里兜底，
        # 防止客户端断开后后台任务无限累积
        _PROCESS_TOTAL_TIMEOUT = 300
        try:
            from ..core.reset import epoch_is_current
            if not epoch_is_current(request_epoch):
                await q.put(("__error__", "请求因重置而取消"))
                return
            _t0 = time.monotonic()
            _observe("chat_started", outcome="started")
            with bind_trace(trace):
                reply = await asyncio.wait_for(
                    process(
                        uid, text, mock=mock, ephemeral=ephemeral, stream_cb=_cb,
                        image_cb=_image_cb, progress_cb=_progress_cb, explain_cb=_explain_cb,
                        draft_cb=_draft_cb,
                    ),
                    timeout=_PROCESS_TOTAL_TIMEOUT,
                )
            # 延迟档位由 telemetry 统一记录（chat_completed.duration_bucket），
            # 此处不再经 experience_metrics 双记（2026-09-30 观测账本合并）。
            if not epoch_is_current(request_epoch):
                await q.put(("__error__", "请求因重置而取消"))
                return
            if not ephemeral and reply:
                # 后台完成：持久化 bot 消息到原会话（即使客户端已断开）
                bot_msg = {"role": "bot", "content": reply, "ts": time.time()}
                if _state.get("pending_img"):
                    bot_msg["image"] = _state["pending_img"]
                if _state.get("explanation"):
                    bot_msg["explanation"] = _state["explanation"]
                if _state.get("draft"):
                    bot_msg["draft"] = _state["draft"]
                async with user_write_guard(request_epoch):
                    await append_messages(session_id, [bot_msg])
                _observe("session_persisted", source_ids=["session:assistant"], outcome="success")
            _observe(
                "chat_completed",
                duration_bucket=duration_bucket((time.monotonic() - _t0) * 1000),
                outcome="success" if reply else "silent",
            )
            await q.put(("__done__", reply))
        except ResetSuperseded:
            # reset 可在 epoch 检查和落库之间开始。无论发生在哪个写入点，
            # SSE 都必须有终止帧，不能让前端永久等待 q.get()。
            _observe("chat_failed", outcome="cancelled", error_code="reset_superseded")
            await q.put(("__error__", "请求因重置而取消"))
        except asyncio.CancelledError:
            from ..core.reset import epoch_is_current
            if epoch_is_current(request_epoch):
                note = "（已停止）"
                if not ephemeral:
                    try:
                        async with user_write_guard(request_epoch):
                            await append_messages(session_id, [{"role": "bot", "content": note, "ts": time.time()}])
                    except ResetSuperseded:
                        await q.put(("__error__", "请求因重置而取消"))
                        raise
                await q.put(("__error__", note))
            _observe("chat_failed", outcome="cancelled", error_code="user_cancelled")
            raise
        except asyncio.TimeoutError:
            _observe("chat_failed", outcome="timeout", error_code="process_timeout")
            if ephemeral:
                logger.warning(
                    "[chat] 临时对话处理超时（{}s），会话 {} 已中止；本轮未持久化",
                    _PROCESS_TOTAL_TIMEOUT, session_id,
                )
            else:
                logger.warning(
                    "[chat] 处理超时（{}s），会话 {} 已中止。副作用核对：sessions 已存用户消息；"
                    "userdb 已存用户消息（assistant 回复与长期记忆未写入，后台向量任务未调度）",
                    _PROCESS_TOTAL_TIMEOUT, session_id,
                )
            note = f"处理超时（>{_PROCESS_TOTAL_TIMEOUT}s），请重试或换个说法"
            # 失败也补存一条 bot 消息：避免会话历史出现"只有用户消息、没有回复"的残缺回合
            if not ephemeral:
                try:
                    async with user_write_guard(request_epoch):
                        await append_messages(session_id, [{"role": "bot", "content": note, "ts": time.time()}])
                except ResetSuperseded:
                    await q.put(("__error__", "请求因重置而取消"))
                    return
            await q.put(("__error__", note))
        except Exception as e:
            _observe("chat_failed", outcome="failure", error_code="pipeline_exception")
            logger.exception("[chat] 处理用户消息失败（会话 {}）", session_id)
            # 流式中途失败：把已流式输出、但 process 未成功返回完整回复的「部分文本」
            # 落库，保证刷新/归档后这段已生成的回复不丢失；内部异常细节只写日志、不外泄。
            partial = "".join(_partial).strip()
            if partial and not ephemeral:
                bot_msg = {"role": "bot", "content": partial, "ts": time.time()}
                if _state.get("pending_img"):
                    bot_msg["image"] = _state["pending_img"]
                try:
                    async with user_write_guard(request_epoch):
                        await append_messages(session_id, [bot_msg])
                except ResetSuperseded:
                    await q.put(("__error__", "请求因重置而取消"))
                    return
                except Exception:
                    # P3-24：兜底写库自身故障（磁盘满/库锁）不允许冲出处理器——
                    # 否则 q 永远收不到终止帧，前端永久等待
                    logger.exception("[chat] 部分文本落库失败（双重故障，会话 {}）", session_id)
            # 面向用户的通用错误提示（不泄露内部异常原文），并作为 error 帧回传。
            note = "回复生成中断，请重试"
            if not ephemeral:
                try:
                    async with user_write_guard(request_epoch):
                        await append_messages(session_id, [{"role": "bot", "content": note, "ts": time.time()}])
                except ResetSuperseded:
                    await q.put(("__error__", "请求因重置而取消"))
                    return
                except Exception:
                    logger.exception("[chat] 错误提示落库失败（双重故障，会话 {}）", session_id)
            # P3-24：无论落库成败，终止帧必须入队
            await q.put(("__error__", note))
        finally:
            current_sse_push.set(None)

    async def sse() -> AsyncGenerator[str, None]:
        task = asyncio.create_task(_runner())
        _bg_tasks.add(task)
        task.add_done_callback(_bg_tasks.discard)
        if request_id:
            _bg_by_request[request_id] = task
            def _drop_request(done: asyncio.Task) -> None:
                if _bg_by_request.get(request_id) is done:
                    _bg_by_request.pop(request_id, None)
            task.add_done_callback(_drop_request)
        try:
            while True:
                item = await q.get()
                if isinstance(item, tuple) and item[0] == "__confirm__":
                    # 工具确认请求：转发给前端，用户批准后 POST /api/confirm
                    yield _sse({"confirm_request": item[1]})
                    continue
                if isinstance(item, tuple) and item[0] == "__image__":
                    yield _sse({"image_url": item[1]})
                    continue
                if isinstance(item, tuple) and item[0] == "__tool__":
                    # 工具循环进度事件：转发给前端展示「正在思考/调用 XX」
                    yield _sse({"tool": item[1]})
                    continue
                if isinstance(item, tuple) and item[0] == "__explanation__":
                    yield _sse({"explanation": item[1]})
                    continue
                if isinstance(item, tuple) and item[0] == "__draft__":
                    yield _sse({"draft": item[1]})
                    continue
                if isinstance(item, tuple) and item[0] == "__done__":
                    yield _sse({"done": item[1]})
                    break
                if isinstance(item, tuple) and item[0] == "__error__":
                    yield _sse({"error": item[1]})
                    break
                if item == "\x00RESET\x00":
                    # 重复回复重写：让前端清空当前气泡重新累积
                    yield _sse({"reset": True})
                    continue
                if item == "\x00IMAGESTART\x00":
                    # 生图开始：前端显示占位提示（生图较慢）
                    yield _sse({"image_start": True})
                    continue
                yield _sse({"piece": item})
        finally:
            # 客户端断开 / 生成器关闭：不 cancel 任务，
            # 让后台继续完成生成并持久化到原会话
            pass

    return StreamingResponse(sse(), media_type="text/event-stream")


@router.post("/chat/{request_id}/cancel", response_model=OkResponse)
async def api_chat_cancel(request_id: str):
    task = _bg_by_request.get(request_id)
    if task is None or task.done():
        return JSONResponse({"ok": False, "error": "请求不存在或已结束"}, status_code=404)
    task.cancel()
    return {"ok": True}


@router.post("/chat/feedback", response_model=ChatFeedbackResponse)
async def api_chat_feedback(request: Request):
    """38项#32 整轮反馈：「这轮回答不好」→ reply_quality 学习候选。

    整轮方案（零 id 链路改造）：不收消息 id，服务端定位最近一轮
    （userdb messages 最近 assistant 行 + 其前 user 行）后走
    learning_pipeline.propose；候选先入账，确认权在用户（候选管理 UI），
    V1 确认后仅入档、不自动改行为参数。body 可选 {"reason": "≤80 字"}。
    """
    try:
        body = await request.json()
        body = body if isinstance(body, dict) else {}
    except Exception:
        body = {}
    reason = str(body.get("reason") or "").strip()[:80] or None
    uid = _user_id("")
    from ..core.learning_pipeline import LearningError, propose_reply_quality

    try:
        result = await asyncio.to_thread(propose_reply_quality, uid, reason=reason)
    except LearningError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=422)
    if not result.get("duplicate"):
        logger.info("[反馈] {} 标记整轮回复不佳（候选 #{}）", uid, result.get("id"))
    return {"ok": True, **result}
