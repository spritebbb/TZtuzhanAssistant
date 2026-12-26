# -*- coding: utf-8 -*-
"""L3 轮前预处理：睡醒门控、用户消息落库、称呼解析、本轮确定性副作用。

从 ``backend.core.pipeline._process_locked`` 的第一段抽出（Phase 1 Slice 1.5a）。
这一段决定「这一轮到底要不要真的聊」，顺序不能动：

1. **休息门控**（``sleep_gate``）——休息状态下前两条消息只存档、不调模型；
2. **好感度即时规则**——写完刷新用户快照，后面的 prompt/阶段判定用最新值；
3. **确定性旁路副作用**（``turn_effects``）——关系入账/教学/派活等 14 项，
   统一进 ``EffectLedger``，失败不抛；
4. **用户消息落库**——即使后面 LLM 挂了，对话历史也不丢；落库后发布
   :class:`backend.foundation.events.UserMessagePersisted`；
5. **称呼解析**——``ADDRESS_RE`` 命中才调 LLM，候选再过黑名单与「过分称呼」扣分。

本模块同时是这一轮状态的**唯一容器**（:class:`TurnContext`）：后面三个组件
读它、往里写，不互相回读对方的模块属性。

后台感知任务（``_perceive_and_settle``）与派发器（``_spawn_memory_task``）住在
:mod:`backend.orchestration.post_turn_committer`（那才是「记忆/结算」的归属），
这里只负责把它们挂到本轮台账上；反向依赖只有这一条，且 ``committer`` 对
``TurnContext`` 只在类型检查期引用，运行期不存在环。
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from ..core import affection
from ..core.effect_ledger import EffectLedger
from ..core.llm import extract_address as _llm_extract_address
from ..core.log import logger
from ..core.privacy import is_ephemeral_request
from ..core.turn_effects import run_turn_effects
from ..foundation.events import UserMessagePersisted
from . import hooks
from .post_turn_committer import _perceive_and_settle, _spawn_memory_task
from .reply_postprocess import _ADDRESS_BLACKLIST, ADDRESS_RE, clean_address

# 会话空闲判定：离上一条消息超过该分钟数，视为上一场聊完，补提尾部事实
_IDLE_SESSION_MINUTES = 30
_IDLE_MIN_NEW = 4

_ADDRESS_ASK_WORDS = ("称呼你", "怎么称", "怎么叫", "叫你什么", "想让你怎么称呼", "叫法")


def _long_gap(ts: str | None) -> bool:
    """判断某时间戳是否距现在超过空闲阈值。"""
    if not ts:
        return False
    now_dt = hooks.now()
    try:
        t = now_dt.fromisoformat(ts)
    except ValueError:
        return False
    return (now_dt - t).total_seconds() >= _IDLE_SESSION_MINUTES * 60


def _asked_address(last_assistant: str | None) -> bool:
    """判断菟菚上一句是否在问称呼（用于捕捉用户直接报名字的情况）。"""
    return bool(last_assistant) and any(w in last_assistant for w in _ADDRESS_ASK_WORDS)


async def _veto_life_templates(user_id: str) -> None:
    """后台：用户意见取消当日生活模板（L06 拍板 #10，同步 kv 无网络调用）。"""
    from ..core.life_templates import mark_vetoed

    await asyncio.to_thread(mark_vetoed, user_id)


async def _extract_profile(user_id: str) -> None:
    """画像提炼（共用游标，一次取消息、LLM 调用、一次推进游标）。"""
    from ..core.features import flag
    from ..core.profile import extract_profile

    db = hooks.db()
    if not flag("profile_enabled"):
        return
    last_id = db.get_last_profile_msg_id(user_id)
    rows = db.messages_after(user_id, last_id, 60)
    if len(rows) < 8:
        return
    done = rows[-1]["id"]
    await extract_profile(user_id, rows=rows, done=done)


async def _extract_topic_lazy(user_id: str) -> None:
    """后台惰性提炼话题记忆（失败静默，不阻塞对话）。"""
    try:
        from ..core.memory.topic_memory import extract_topic

        await extract_topic(user_id)
    except Exception:
        logger.debug("[orchestration] 后台话题记忆提炼失败（不影响本轮回复）")


@dataclass
class TurnContext:
    """一轮对话的完整状态（跨四个组件共享的唯一容器）。

    字段分三段：**输入**（来自 ``process`` 的实参）、**轮前**（本模块产出）、
    **上下文/生成**（后续两个组件填充）。提交段只读不写，除 ``reply`` /
    ``sticker_path`` 这类定稿件。
    """

    # ---- 输入 ----
    user_id: str = ""
    text: str = ""
    mock: bool = False
    merged_msg: bool = False
    ephemeral: bool = False
    stream_cb: Any = None
    image_cb: Any = None
    progress_cb: Any = None
    explain_cb: Any = None
    draft_cb: Any = None
    # ---- 轮前 ----
    silent: bool = False           # 休息门控沉默轮：只存档用户消息，不生成
    persona_name: str = ""
    user: dict = field(default_factory=dict)
    first_chat: bool = True
    prev_ts: str | None = None
    sleep_gate_state: str = "active"
    turn_id: int = 0               # 用户消息 id，即本轮 conversation turn id
    messages: list = field(default_factory=list)
    ledger: Any = None             # 本轮旁路副作用台账（EffectLedger("turn")）
    effects_ledger: Any = None     # turn_effects 的台账（末尾并入 ledger）
    pref: str | None = None        # 当前生效称呼
    bad_address: str | None = None  # 本轮被拒的「过分称呼」候选
    # ---- 上下文 ----
    gathered: dict = field(default_factory=dict)
    compact_summary: str | None = None
    conversation: list = field(default_factory=list)  # 短期消息（含压缩后的）
    intent: dict | None = None
    is_chitchat: bool = False
    plugin_providers: list = field(default_factory=list)
    drawn_image_path: str | None = None
    reply_state: Any = None
    reply_frame: Any = None
    reply_season: dict | None = None
    stage: str = ""
    pending_unlock: dict | None = None
    triples: list = field(default_factory=list)
    # ---- 生成 ----
    reply_model: str | None = None
    reply_task: str = "chat_routine"
    use_tool_loop: bool = False
    skill_texts: list = field(default_factory=list)
    think_block: str = ""
    topic_block: str = ""
    drawn_note: str = ""
    hygiene_enabled: bool = False
    hygiene_ctx: Any = None
    hygiene_stream: Any = None
    # ---- 定稿 ----
    reply: str = ""
    rewrite_used: bool = False
    sticker_path: str | None = None


class TurnPreProcessor:
    """把「一条原始用户消息」变成「一份可继续组 prompt 的轮次状态」。"""

    async def prepare(
        self,
        user_id: str,
        text: str,
        *,
        mock: bool = False,
        merged_msg: bool = False,
        ephemeral: bool = False,
        stream_cb=None,
        image_cb=None,
        progress_cb=None,
        explain_cb=None,
        draft_cb=None,
    ) -> TurnContext:
        """执行轮前全部步骤，返回 :class:`TurnContext`（``silent`` 时提前返回）。"""
        db = hooks.db()
        # 临时语义在这里重新识别一次：process() 里那一次用于「别让插件持久化本轮」，
        # 这里针对插件钩子改写后的文本再判一次（原文契约，勿合并）。
        ephemeral = is_ephemeral_request(text, explicit=ephemeral)
        turn = TurnContext(
            user_id=user_id,
            text=text,
            mock=mock,
            merged_msg=merged_msg,
            ephemeral=ephemeral,
            stream_cb=stream_cb,
            image_cb=image_cb,
            progress_cb=progress_cb,
            explain_cb=explain_cb,
            draft_cb=draft_cb,
        )

        from ..core.persona_profiles import persona_name_for_user_id

        persona_name = persona_name_for_user_id(user_id)
        user = db.get_user(user_id) if ephemeral else db.ensure_user(user_id)
        if user is None:
            # 尚未建档的临时会话也能回复，初始关系值只存在于本轮内存。
            user = {
                "first_chat_done": 0,
                "nickname_pref": None,
                "lover_confirm": 0,
                "affection": 0,
            }
        turn.persona_name = persona_name
        turn.user = user
        turn.first_chat = not user["first_chat_done"]
        # 取存档前的最后一条消息时间戳：跨场判定必须基于「本轮之前」的消息，
        # 否则 add_message 后 last_message_ts 恒为 now，_long_gap 恒 False
        turn.prev_ts = db.last_message_ts(user_id)

        # 休息状态下保持输入可用，但前两条消息不调用模型；十分钟内第三条消息
        # 才把她吵醒。沉默轮只保存用户消息，不制造空助手消息或其它关系副作用。
        sleep_gate_state = "active"
        try:
            from ..core.sleep_gate import before_user_message

            sleep_gate_state = before_user_message(
                user_id,
                now=hooks.now().astimezone(),
                persist=not ephemeral,
            )
        except Exception:
            logger.exception("[orchestration] 休息唤醒门控失败（回退为正常回复）")
        turn.sleep_gate_state = sleep_gate_state
        if sleep_gate_state == "silent":
            if not ephemeral:
                db.add_message(user_id, "user", text)
            turn.silent = True
            return turn

        # 1) 好感度即时规则（含跨天回滚）
        if not ephemeral:
            await affection.on_message(user_id, text)
            # 好感度可能已变：刷新快照，后续 system prompt / 阶段判定用最新值
            turn.user = user = db.get_user(user_id)

        # 本轮副作用台账：所有「不影响回复的旁路动作」统一登记，失败不再静默。
        ledger = EffectLedger("turn")
        turn.ledger = ledger

        # 1.0.0) C4 解锁时刻检测 + 1.0.1) 拟人核心层：语义感知丢后台执行，消除
        # 「每条消息首字前死等感知 LLM」的串行瓶颈；显式状态交互必须同步落账。
        spawn = hooks.resolve("_spawn_memory_task", _spawn_memory_task)
        if not ephemeral:
            from ..core import unlock as _unlock_mod

            ledger.run("解锁检测", _unlock_mod.check_and_enqueue, user_id)

            from ..core.state import handle_state_interaction

            ledger.run("显式状态交互", handle_state_interaction, user_id, text)
            ledger.run(
                "拟人感知后台任务",
                spawn,
                _perceive_and_settle(user_id, text, mock=mock),
            )

            # L06 用户意见取消（拍板 #10）：「别出门」类关键词命中 → 当日候选作废
            from ..core.life_templates import veto_keywords_hit

            if ledger.run("生活模板取消检查", veto_keywords_hit, text):
                ledger.run("生活模板取消", spawn, _veto_life_templates(user_id))

        # 1.0) 用户消息先存档：即使后续 LLM 调用失败，对话历史也不丢、
        # 失败重发时不至于重复计好感（assistant 消息在生成成功后补存）。
        # message id 即本轮 conversation turn id（P1-02 语境生命周期按它计数）。
        if not ephemeral:
            turn.turn_id = db.add_message(user_id, "user", text)
            hooks.publish(
                UserMessagePersisted(
                    user_id=user_id,
                    message_id=int(turn.turn_id or 0),
                    role="user",
                    ts=hooks.now().isoformat(),
                )
            )

        # 1.0b)~1.8) 本轮确定性旁路副作用（关系入账 / 用户教学 / 即时奖励 / 惰性提炼 /
        # 聊天派活）。messages 先建空表，派活的系统提示才能落在本轮 prompt 里。
        turn.effects_ledger = await run_turn_effects(
            user_id,
            text,
            turn_id=turn.turn_id,
            ephemeral=ephemeral,
            nickname_pref=user["nickname_pref"],
            persona_name=persona_name,
            prev_ts=turn.prev_ts,
            draft_cb=draft_cb,
            messages=turn.messages,
        )

        # 2) 称呼与过分称呼处理（无论是否已设称呼，过分称呼都要检测并扣分）
        await self._resolve_address(turn)

        return turn

    async def _resolve_address(self, turn: TurnContext) -> None:
        """称呼解析：只在意图片段/上一句问称呼时才调 LLM，候选一律过黑名单。"""
        db = hooks.db()
        user_id, text = turn.user_id, turn.text
        ephemeral = turn.ephemeral
        pref = turn.user["nickname_pref"]
        bad_address = None
        address_intent = ADDRESS_RE.search(text) is not None
        candidate = None
        if not pref:
            if turn.mock:
                m = ADDRESS_RE.search(text)
                candidate = clean_address(m.group(1)) if m else None
            elif address_intent or _asked_address(db.last_assistant_message(user_id)):
                candidate = await self._extract_address_llm(text)
        elif address_intent:
            # 已设称呼：仅在用户主动设置/更改称呼时检测（过分称呼同样扣分）
            if turn.mock:
                m = ADDRESS_RE.search(text)
                candidate = clean_address(m.group(1)) if m else None
            else:
                candidate = await self._extract_address_llm(text)
        if candidate:
            # 黑名单过滤：含动词/功能词的候选不是真正要设置的称呼
            if any(b in candidate for b in _ADDRESS_BLACKLIST):
                candidate = None
        if candidate:
            if affection.check_bad_address(candidate):
                if not ephemeral:
                    db.update_affection(user_id, affection.BAD_ADDRESS_PENALTY, "要求不合适的称呼")
                bad_address = candidate
            elif not ephemeral:
                db.set_nickname(user_id, candidate)
                pref = candidate
        turn.pref = pref
        turn.bad_address = bad_address

    @staticmethod
    async def _extract_address_llm(text: str) -> str | None:
        """调模型判断称呼（失败按「没提到称呼」处理，不阻塞回复）。"""
        extract_address = hooks.resolve("extract_address", _llm_extract_address)
        try:
            return await extract_address(text)
        except Exception:
            logger.exception("[orchestration] 称呼提取失败")
            return None


__all__ = [
    "TurnContext",
    "TurnPreProcessor",
    "_IDLE_SESSION_MINUTES",
    "_IDLE_MIN_NEW",
    "_long_gap",
    "_asked_address",
    "_extract_profile",
    "_extract_topic_lazy",
    "_veto_life_templates",
]
