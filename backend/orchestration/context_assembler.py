# -*- coding: utf-8 -*-
"""L3 上下文装配：把「她这一轮该知道什么」装成一份可发给模型的消息列表。

从 ``backend.core.pipeline._process_locked`` 的中段抽出（Phase 1 Slice 1.5a）。
这一段有三种上下文来源，本类负责的是**定序与降级**，具体活分给三个既有模块：

- :mod:`backend.core.turn_context_gather` —— 只读检索（记忆/知识/活动/事件/搜索/局势）；
- :mod:`backend.core.turn_prompt` —— 每个 system 注入点（时间/关系/记忆/活动/约束…）；
- :mod:`backend.plugins.context` —— 插件语境 provider（``plugin_context_providers``）。

插件语境 provider 的**调用点**就在这里（状态机重塑 Slice C）：``_inject_prompt`` 取一次
快照放进 ``turn.plugin_providers``，再在语境注册表之后把各 provider 的非空产出拼成
一条 system 注入。provider 是本层唯一的「插件决定这一轮该知道什么」的接口，
所以调用契约也定在这一层：鸭子类型调度（``provide`` 对象 → 直接可调用 → 静默跳过）、
任何异常只记 ``logger.debug`` 并跳过——插件语境是增量，永远不许阻塞主回复。

三条硬规则（照抄原实现的理由，改之前先读）：

1. **顺序即语义**：压缩 → 意图 → 生图 → 行为帧 → 人格 → 时间/关系注入 →
   记忆/知识/活动注入 → 了解/约束/行程 → 思考/话题/技能 → 最后才是 user 消息。
   user 必须是发送前的最后一条，否则部分端点会拒绝。
2. **技能必须排在工具循环判定之前**：技能正文点名了工具时，这一轮就得给模型工具通道，
   否则「用 agent_fanout 并行派发」这类指令只能嘴上照做。
3. **降级不阻塞**：任何一路注入失败都只是「这一轮少一点背景」，回复照常生成。
"""
from __future__ import annotations

from typing import Any

from ..core import affection
from ..core.config import config
from ..core.log import logger
from ..core.memory import short_term_messages
from ..core.persona import build_system_prompt
from ..core.privacy import ephemeral_prompt
from ..core.turn_context_gather import gather_all
from ..core.turn_prompt import (
    build_drawn_note,
    build_think_block,
    build_topic_block,
    inject_activity_contexts,
    inject_anniversary_eve,
    inject_bad_address,
    inject_conversation_context,
    inject_due_promises,
    inject_early_confession,
    inject_expression_exemplars,
    inject_knowledge,
    inject_memory_block,
    inject_memory_correction,
    inject_night_boundary,
    inject_pending_unlock,
    inject_preference_constraints,
    inject_presence,
    inject_search_context,
    inject_shared_terms,
    inject_skills,
    inject_stage_transition,
    inject_today_dates,
    inject_understanding,
    inject_wake_prompt,
)
from . import hooks
from .behavior_lines import _awareness_line, _cost_line, _evolution_line, _style_line
from .reply_postprocess import _requested_internal_explanation
from .routing_policy import _needs_search, _needs_strong_model, _tool_loop_enabled
from .turn_preprocessor import TurnContext

# 生图开始标记：流式模式下在发起生图前推送给前端，用于显示"正在画图"占位
_IMAGE_START_MARK = "\x00IMAGESTART\x00"


class UnifiedContextAssembler:
    """采集 + 注入 + 路由决策，产出「可以直接送去生成」的轮次状态。"""

    async def assemble(self, turn: TurnContext) -> TurnContext:
        """按固定顺序装配 ``turn.messages``，并填好生成所需的全部开关。"""
        user_id, text = turn.user_id, turn.text
        mock, ephemeral = turn.mock, turn.ephemeral
        messages = turn.messages
        ledger = turn.ledger

        # 3) 记忆与上下文：全部只读检索，任一路失败都降级成「这一轮少一点背景」。
        from ..core.fact_sources import epoch
        from ..core.session_turns import regenerating, replacing

        retry = regenerating()
        # 检索期间若发生撤销，丢弃已读出的整份上下文。最多重读一次，
        # 不重复触发联网搜索；再次变化由发送前的检查拦住。
        for attempt in range(2):
            turn.memory_epoch = epoch(user_id)
            gathered, gather_failures = await gather_all(
                user_id, text, mock=mock, ephemeral=ephemeral, turn_id=turn.turn_id,
                needs_search=not retry and not attempt and _needs_search(text),
            )
            if turn.memory_epoch == epoch(user_id):
                break
        else:
            return turn
        for effect_name, effect_exc in gather_failures:
            ledger.fail(effect_name, effect_exc)
        turn.gathered = gathered

        # 3.1) 长会话压缩：总消息超阈值时，把旧消息摘要成一段记忆，只保留最近的完整消息
        conversation = short_term_messages(user_id)
        compact_summary = None
        if replacing():
            # 保留原回复直至新稿成功。组装重生成上下文时不带入原稿或压缩摘要。
            if conversation and conversation[-1].get("role") == "assistant":
                conversation = conversation[:-1]
        elif not ephemeral:
            try:
                from ..core.memory import compact_context

                compacted = await compact_context(user_id, mock=mock)
                if compacted is not None:
                    compact_summary, conversation = compacted
            except Exception:
                logger.exception("[orchestration] 长会话压缩失败，保持原上下文")
        turn.compact_summary = compact_summary
        turn.conversation = conversation

        # 4.0) 意图路由：判断这条消息是闲聊还是需要工具/回忆/情感注入。
        # 闲聊时跳过最大的堆砌源（热梗 + 对对方的了解），只保留 persona + 短上下文，
        # 让回复更自然轻快；需要工具/回忆/情感时仍全量注入（安全优先）。
        try:
            from ..core.intent import classify as _classify_intent

            turn.intent = _classify_intent(text)
        except Exception:
            turn.intent = None
            logger.exception("[orchestration] 意图路由失败，按全量注入")
        is_chitchat = bool(turn.intent and turn.intent.get("chitchat"))
        turn.is_chitchat = is_chitchat

        # 4.0.1) 生图
        if not retry:
            await self._maybe_draw(turn)

        # 捕获“这条回复真正看到的状态”，同时交给 persona 和解释快照，避免 UI
        # 事后读取当前状态而与当轮 prompt 不一致。
        self._snapshot_behavior(turn)

        # 4.0.2 ~ 5.3) 人格 + 全部 system 注入
        await self._inject_prompt(turn, is_chitchat=is_chitchat)

        # 用户消息统一在最后追加（所有 system 注入之后），确保 user 是发给模型的最后一条。
        messages.append({"role": "user", "content": text})

        # D5 模型路由：写作/代码/长文类请求走强模型（已配置 LLM_MODEL_STRONG 时）
        deep_request = not mock and _needs_strong_model(text)
        turn.reply_model = config.llm_model_strong if config.llm_model_strong and deep_request else None
        turn.reply_task = "chat_deep" if deep_request else "chat_routine"
        self._prepare_hygiene(turn)
        return turn

    # ---- 插件语境 provider ----
    def _plugin_context_providers(self, *, ephemeral: bool) -> list:
        """插件语境 provider 快照（临时轮一律不接插件上下文）。

        真正的注入点仍在 ``persona.build_system_prompt(include_plugins=...)``：
        插件 provider 是「按需注册的语境源」，由 persona 在拼 system prompt 时统一
        调用一次；本模块只取一次快照，同一轮不重复调用钩子（避免重复注入）。
        """
        if ephemeral:
            return []
        try:
            from ..plugins.context import plugin_context_providers

            return plugin_context_providers()
        except Exception:
            logger.debug("[orchestration] 插件语境 provider 读取失败（按无 provider 继续）")
            return []

    @staticmethod
    def _call_provider(provider: Any, *, user_id: str, text: str) -> Any:
        """按鸭子类型调用一个语境 provider，返回它的原始产出（失败一律 None）。

        本层不解释 provider 的内容（插件基建层只负责登记与卸载归属），只认三种
        常见形态，按「更具体的签名优先」排序：

        1. 对象带 ``provide``（推荐形态）：先 ``provide(user_id=..., text=...)``，
           签名不匹配（``TypeError``）时退化成位置调用 ``provide(user_id, text)``——
           插件按老签名写的 provider 不该因为这次接线升级而失效；
        2. 直接可调用对象：``provider(user_id, text)``，``TypeError`` 时退化 ``provider()``；
        3. 都不是（例如 ``tests/test_plugin_context_v3.py`` 里登记的纯探针
           ``object()``／dict）：静默跳过，连日志都不打——那不是故障。

        外层再兜一层 ``except Exception``：provider 是插件代码，任何异常都只降级为
        「这一轮少一段语境」，绝不冒泡到装配/生成路径。
        """
        try:
            provide = getattr(provider, "provide", None)
            if callable(provide):
                try:
                    return provide(user_id=user_id, text=text)
                except TypeError:
                    return provide(user_id, text)
            if callable(provider):
                try:
                    return provider(user_id, text)
                except TypeError:
                    return provider()
        except Exception:
            logger.debug(
                "[orchestration] 插件语境 provider {} 调用失败（本轮跳过）",
                type(provider).__name__,
            )
        return None

    def _inject_plugin_provider_context(self, turn: TurnContext) -> None:
        """把 ``turn.plugin_providers`` 的非空产出拼成一条 system 注入。

        - 只在**非临时轮**注入：临时轮按契约不接插件上下文（``_plugin_context_providers``
          已返回空表，这里再挡一次，避免别处手工塞 provider 绕过那条守卫）；
        - 没有 provider 时零开销直接返回（绝大多数轮次走这条）；
        - 单条而非逐条：provider 产出是「这一轮的语境补充」，合成一段让模型当整体读，
          也避免多条 system 消息把 user 与人格挤得更远。
        """
        if turn.ephemeral:
            return
        providers = turn.plugin_providers
        if not providers:
            return
        parts: list[str] = []
        for provider in list(providers):
            out = self._call_provider(provider, user_id=turn.user_id, text=turn.text)
            if isinstance(out, str) and out.strip():
                parts.append(out.strip())
        if parts:
            turn.messages.append({"role": "system", "content": "\n\n".join(parts)})

    # ---- 生图 ----
    async def _maybe_draw(self, turn: TurnContext) -> None:
        """意图命中「要画」且前端能收图时，先生成一张，结果交给 image_cb。"""
        if (
            turn.ephemeral
            or turn.mock
            or turn.image_cb is None
            or turn.intent is None
            or not turn.intent.get("need_draw")
        ):
            return
        try:
            # 先推"开始生图"标记，让前端显示占位反馈（生图较慢，避免看似卡住）
            if turn.stream_cb is not None:
                try:
                    await turn.stream_cb(_IMAGE_START_MARK)
                except Exception:
                    logger.debug("[orchestration] 生图开始标记推送失败（前端少一个占位，不影响生成）")
            from ..core import imagegen

            if imagegen.enabled():
                from ..core.aesthetic_preferences import image_prompt

                turn.drawn_image_path = await imagegen.generate(
                    image_prompt(turn.user_id, turn.text)
                )
                if turn.drawn_image_path:
                    await turn.image_cb(turn.drawn_image_path)
        except Exception:
            logger.exception("[orchestration] 生图失败（不影响回复）")

    # ---- 行为帧快照 ----
    def _snapshot_behavior(self, turn: TurnContext) -> None:
        """冻结「这一轮实际看到的状态/行为帧/季节/阶段」，供 prompt 与解释快照共用。"""
        user_id = turn.user_id
        try:
            from ..core.behavior import build_behavior_frame
            from ..core.calendar_modulation import compose_line, effective_modulation
            from ..core.seasons import current_season
            from ..core.state import load_state

            turn.reply_state = load_state(user_id, create_if_missing=not turn.ephemeral)
            turn.reply_season = current_season(user_id, turn.reply_state)
            cal_mod = effective_modulation(
                user_id,
                hooks.now().date(),
                energy=turn.reply_state.energy,
                tension=turn.reply_state.tension,
            )
            turn.reply_frame = build_behavior_frame(
                turn.reply_state,
                season_line=turn.reply_season["line"],
                calendar_line=compose_line(cal_mod),
                style_line=_style_line(user_id),
                evolution_line=_evolution_line(user_id),
                cost_line=_cost_line(user_id),
                awareness_line=_awareness_line(),
            )
        except Exception:
            logger.exception("[orchestration] 行为帧快照失败（按旧路径继续）")
        turn.stage = (
            turn.reply_state.stage
            if turn.reply_state is not None
            else affection.stage_of(turn.user["affection"])
        )

    # ---- system 注入 ----
    async def _inject_prompt(self, turn: TurnContext, *, is_chitchat: bool) -> None:
        """人格 + 全部 system 注入（顺序见模块 docstring 的三条硬规则）。"""
        user_id, text = turn.user_id, turn.text
        ephemeral, merged_msg = turn.ephemeral, turn.merged_msg
        mock = turn.mock
        messages = turn.messages
        gathered = turn.gathered

        turn.plugin_providers = self._plugin_context_providers(ephemeral=ephemeral)
        if turn.plugin_providers:
            logger.debug(
                "[orchestration] 本轮接入插件语境 provider {} 个", len(turn.plugin_providers)
            )

        system = build_system_prompt(
            stage=turn.stage,
            address=turn.pref,
            lover_confirm=bool(turn.user["lover_confirm"]),
            first_chat=turn.first_chat,
            affection=turn.user["affection"],
            user_id=user_id,
            behavior_text=(
                turn.reply_frame.compose() if turn.reply_frame is not None else None
            ),
            include_plugins=not ephemeral,
        )
        # 人格与临时声明插到最前；派活的系统提示（若已追加）保持在其后。
        messages.insert(0, {"role": "system", "content": system})
        if ephemeral:
            messages.insert(1, {"role": "system", "content": ephemeral_prompt()})

        # 4.1 / 4.2 / 4.3 / 4.4 / 4.5 / 4.6：时间与关系类注入
        await inject_today_dates(messages, user_id, text, mock=mock, ephemeral=ephemeral)
        inject_anniversary_eve(messages, user_id)
        inject_due_promises(messages, user_id)
        inject_memory_correction(messages, user_id, text, mock=mock, ephemeral=ephemeral)
        # 当前时刻属于编排层的依赖（用例通过 patch pipeline.datetime 替换时钟），
        # 注入函数只消费 hour，不自己读时钟。
        inject_night_boundary(messages, turn.stage, hour=hooks.now().hour)
        inject_shared_terms(messages, user_id, stage=turn.stage)

        # 4.1 / D2 / 活动与事件类注入
        await inject_memory_block(
            messages,
            user_id,
            compact_summary=turn.compact_summary,
            remembered=gathered["remembered"],
            facts=gathered["facts"],
        )
        # D9 局势档案：常驻世界快照，人格之后、记忆召回之前（钩子不靠检索命中）
        if gathered["situation_ctx"]:
            messages.append({"role": "system", "content": gathered["situation_ctx"]})
        inject_knowledge(messages, gathered["kb_hits"])
        inject_activity_contexts(
            messages,
            event_recall_result=gathered["event_recall_result"],
        )
        # 语境注册表（Prune-1 后只剩观点/心事/项目上下文三源）
        if gathered["list_ctx"]:
            messages.append({"role": "system", "content": gathered["list_ctx"]})
        # Slice C：插件语境 provider 的产出紧接语境注册表落地（临时轮内部自行跳过）。
        # 放在这里而不是更后面：它和 list_ctx 同属「这一轮该知道的背景」，
        # 而后面那批注入（了解/约束/行程/搜索/技能）各有一票否决式的强语义。
        self._inject_plugin_provider_context(turn)
        from ..core.session_turns import regenerating

        retry = regenerating()
        if not retry:
            turn.pending_unlock = inject_pending_unlock(messages, user_id, ephemeral=ephemeral)

        # 4.2 / 4.2b / 杂项：对对方的了解、硬约束、行程、唤醒、搜索求证
        inject_understanding(messages, user_id, is_chitchat=is_chitchat)
        inject_preference_constraints(messages, user_id)
        inject_presence(messages, user_id)
        inject_expression_exemplars(messages, user_id, turn.stage)
        inject_wake_prompt(messages, turn.sleep_gate_state)
        inject_search_context(messages, gathered["search_report"])
        turn.conversation = inject_conversation_context(
            messages, turn.conversation, text, merged_msg=merged_msg
        )
        inject_bad_address(messages, turn.bad_address)
        inject_stage_transition(messages, user_id, turn.stage, ephemeral=ephemeral)
        inject_early_confession(messages, user_id, text, turn.stage, ephemeral=ephemeral)

        # 5) 先思考再说话：流式模式下不能用两段式（思考会随流推给用户）。
        turn.think_block = build_think_block(streaming=turn.stream_cb is not None)

        # 5.0) 话题锚定：明确"当前在聊什么"，避免回复被旧上下文带偏/跑题/串话题
        turn.topic_block = build_topic_block(text, turn.conversation)

        # 5.1) 技能匹配：必须排在工具循环判定之前——技能正文点名了工具时，
        # 这一轮就得给模型工具通道，否则指令落进纯流式轮次只能嘴上照做。
        matched_skills, skill_texts = inject_skills(messages, text, is_chitchat=is_chitchat)
        turn.skill_texts = skill_texts or []

        # 5.2) 工具调用循环：有明确工具需求时启用；临时对话禁用，避免旁路写入。
        # A new version of the wording must never reissue the original action.
        turn.use_tool_loop = not retry and _tool_loop_enabled(
            text, turn.intent, matched_skills, ephemeral=ephemeral, mock=mock
        )

        # 5.3) 生图提示：图已在 4.0.1 生成好，让菟菟知道自己画了。
        turn.drawn_note = build_drawn_note(turn.drawn_image_path)

        # 思考/话题/生图三类 system 提示统一在 user 之前注入，保证「user 是最后一条」。
        if turn.think_block:
            messages.append({"role": "system", "content": turn.think_block})
        if turn.topic_block:
            messages.append({"role": "system", "content": turn.topic_block})
        if turn.drawn_note:
            messages.append({"role": "system", "content": turn.drawn_note})

    # ---- 输出卫生出口 ----
    def _prepare_hygiene(self, turn: TurnContext) -> None:
        """准备输出卫生的上下文与增量流（关闭时保持 provider 原始逐块回调）。"""
        try:
            from ..core.features import flag as _feature_flag

            hygiene_enabled = _feature_flag("output_hygiene_enabled")
        except Exception:
            hygiene_enabled = False
        turn.hygiene_enabled = hygiene_enabled
        if not hygiene_enabled:
            return
        # 保持函数内导入：用例会替换 streaming 卫生层的内部实现来观察切分行为。
        from ..core.output_hygiene import HygieneContext
        from ..core.stream_hygiene import IncrementalHygieneStream

        turn.hygiene_ctx = HygieneContext(
            kind="chat",
            user_requested_explanation=_requested_internal_explanation(turn.text),
            persona_id=turn.user_id,
        )
        turn.hygiene_stream = IncrementalHygieneStream(
            turn.stream_cb, context=turn.hygiene_ctx, enabled=not turn.mock
        )


__all__ = ["UnifiedContextAssembler", "_IMAGE_START_MARK"]
