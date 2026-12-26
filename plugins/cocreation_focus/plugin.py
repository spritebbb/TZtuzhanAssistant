# -*- coding: utf-8 -*-
"""内置目录插件：共创专注态（状态机重塑 Slice C）。

一句话：**日常陪伴与共创专注是同一个她的两种节奏**。本插件只负责识别「此刻
该收敛推进还是该放松陪着」，以及把这份判断用一句自然语言交给模型；其余全部
交给既有内核（注意力、关系事件、关系气质），不新建核心状态。

四条设计取舍（每条都对应一处「不做就会悄悄错」的地方）：

1. **判定在插件里，状态不在 core 里**：全部状态落在 ``ctx.storage``（键
   ``mode_state``，落地键 ``plugin:cocreation_focus:mode_state``，走既有
   ``kv_store``）——``backend/core/state.py`` 一行不改、零新增字段、零新增表。
   创作者节奏不是核心关系状态：插件被禁用/卸载后，核心表里不该留它的残渣。
2. **一轮只做一次状态转移**：``on_after_turn`` 拿到的是**已落库**的只读轮次摘要
   （:class:`backend.plugins.context.TurnSummary`），据此决定 mode / streak /
   expires_at。任何异常都在插件内部吞掉——插件是旁路，不许阻塞主回复。
3. **日常陪伴态零额外 token**：provider 在 ``mode != "cocreate"`` 或已过期时
   直接返回 ``None``，L3 装配层因此不追加任何 system 消息。默认态下这个插件
   对 prompt 的贡献恰好是零。
4. **默契靠事件沉淀，不靠插件自述**：单日共创推进达 3 轮记一条
   ``cocreation_milestone`` 关系事件（单日幂等），气质是否成立仍由
   ``relationship_style`` 的 90 天窗口 + 30 天半衰期判定——插件只投喂事实，
   不给自己发「我们已经很有默契了」的结论。

时间来源统一走 :func:`_now`（而不是各处直接 ``datetime.now()``）：状态机的
过期判定、当日累计、里程碑幂等都挂在同一个时钟上，单测把它换掉就能确定性
地跨越 TTL 与自然日。
"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta

from backend.core import attention_state, relationship_events
from backend.core.log import logger
from backend.foundation.events import UserResetRequested

_STORAGE_LOCK = threading.RLock()

#: 私有 kv 里的键名（落地键由 ``PluginStorage`` 拼成 ``plugin:cocreation_focus:mode_state``）。
_STATE_KEY = "mode_state"

#: 关系事件的来源标识（与 ``relationship_events.EVENT_TYPES`` 的新条目配套）。
_MILESTONE_SOURCE = "plugin_cocreation"
_MILESTONE_EVENT = "cocreation_milestone"

#: 单日达到几次共创推进算「完成了一段连续共创协作」。
_MILESTONE_DAY_TURNS = 3

#: 退出/回落信号：用户明确说「先停下」。命中即立刻回日常陪伴态，不做二次挽留。
_EXIT_CUES: tuple[str, ...] = (
    "先歇会儿", "不搞了", "聊点别的", "休息吧", "结束专注", "退出专注",
)

#: 显式切入词：命中就一次性达到进入阈值（用户已经自己表态了）。
_EXPLICIT_ENTER_CUES: tuple[str, ...] = ("进入专注", "共创模式")

#: 共创/协作意图信号：命中即累计 streak，连续 ``enter_streak`` 轮后进入专注态。
_COCREATE_CUES: tuple[str, ...] = (
    "一起写", "一起改", "排查", "重构", "设计方案", "架构", "代码", "文档",
    "写个", "调试", "需求", "实现", "方案", "接口", "单测",
)

#: 共创回复节奏 → 行为提示（只说做法，不出现分数/内部字段名）。
_TONE_HINTS: dict[str, str] = {
    "balanced": (
        "你们此刻正围绕「{topic}」一起推进。保持专注又不失陪伴：先给结论和下一步，"
        "需要细节再展开；遇到卡点主动说清打算怎么做，不必寒暄铺垫。"
    ),
    "concise": (
        "你们此刻正围绕「{topic}」一起推进。用最少的字说清结论与下一步：直接给方案"
        "或改动点，删掉客套与重复解释，只在真的需要确认时才追问。"
    ),
    "warm": (
        "你们此刻正围绕「{topic}」一起推进。语气可以再软一点：先接住对方的情绪和"
        "意图，再给建议；结论照旧简短，但别让人感到被催。"
    ),
}

#: 模块级上下文（``register`` 时注入；provider 与钩子共用同一份）。
_CTX = None


# --------------------------------------------------------------------------- #
# 小工具
# --------------------------------------------------------------------------- #


def _now() -> datetime:
    """当前时间（单测替换这一个函数即可控制 TTL 与自然日）。"""
    return datetime.now()


def _default_state() -> dict:
    """全新用户的初始状态：日常陪伴态、零累计、未过期。"""
    return {
        "mode": "companion",
        "topic": "",
        "streak": 0,
        "total_cocreate_turns": 0,
        "day_turns": 0,
        "day_key": "",
        "updated_at": "",
        "expires_at": "",
        "last_milestone_day": "",
    }


def _config(ctx) -> dict:
    """本插件的配置快照（一次读盘拿全量，避免一轮里反复 stat）。"""
    try:
        values = ctx.config.all()
        return dict(values) if isinstance(values, dict) else {}
    except Exception:
        logger.debug("[共创专注] 配置读取失败（按默认值继续）")
        return {}


def _int_config(values: dict, key: str, default: int) -> int:
    """取正整数配置；写坏/非正数一律回落默认值（配置不该让状态机崩）。"""
    try:
        value = int(values.get(key, default))
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _match(text: str, cues: tuple[str, ...]) -> bool:
    """文本是否命中任一线索词（子串匹配，中英混排也够用）。"""
    return any(cue in text for cue in cues)


def _parse_iso(raw: object) -> datetime | None:
    try:
        return datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return None


def _expired(state: dict, now: datetime) -> bool:
    """专注态是否已过 ``expires_at``（缺字段/坏格式都按「已过期」处理）。"""
    if state.get("mode") != "cocreate":
        return False
    expires = _parse_iso(state.get("expires_at") or "")
    if expires is None:
        return True
    try:
        return now >= expires
    except TypeError:  # 一边 naive 一边 tz-aware：按过期处理，不抛给调用方
        return True


def _load_state(ctx, user_id: str, now: datetime) -> dict:
    """读状态并与默认值对齐；跨自然日时把「当日累计」清零。

    刻意**不**在这里做过期回落：回落是一次真实的状态变化，必须由钩子显式做，
    这样「变了才写盘」的判断才有依据（读路径不该偷偷改状态）。
    """
    raw = ctx.storage.get(user_id, _STATE_KEY, None)
    state = _default_state()
    if isinstance(raw, dict):
        for key, default in state.items():
            value = raw.get(key, default)
            if isinstance(default, int) and not isinstance(default, bool):
                try:
                    value = int(value)
                except (TypeError, ValueError):
                    value = default
            elif isinstance(default, str):
                value = value if isinstance(value, str) else default
            state[key] = value
    today = now.date().isoformat()
    if state["day_key"] != today:
        state["day_key"] = today
        state["day_turns"] = 0
    return state


def _current_topic(user_id: str, text: str) -> str:
    """当前主题：注意力快照的最高权重主题，没有就退回本轮文本前 24 字。

    跳过 ``misc``：那是 ``attention_state.topic_key`` 在「提不出内容词」时的
    占位键（明确不参与衰减竞争），把它当主题会把提示写成「围绕「misc」推进」。
    """
    try:
        for item in attention_state.snapshot(user_id):
            candidate = str((item or {}).get("topic_id") or "").strip()
            if candidate and candidate != "misc":
                return candidate[:40]
    except Exception:
        logger.debug("[共创专注] 注意力快照读取失败（改用本轮文本当主题）")
    return str(text or "").strip()[:24]


def _topic_continues(user_id: str, state: dict) -> bool:
    """注意力顶部主题是否仍延续当前专注主题（维持信号的判据）。"""
    topic = str(state.get("topic") or "").strip()
    if not topic:
        return False
    try:
        rows = attention_state.snapshot(user_id)
    except Exception:
        return False
    for item in rows:
        candidate = str((item or {}).get("topic_id") or "").strip()
        if not candidate or candidate == "misc":
            continue
        return candidate == topic
    return False


def _count_cocreate_turn(state: dict, now: datetime) -> None:
    """累计一次「共创推进」：总量 +1，当日量按 day_key 归零后 +1。"""
    today = now.date().isoformat()
    if state.get("day_key") != today:
        state["day_key"] = today
        state["day_turns"] = 0
    state["day_turns"] = int(state.get("day_turns") or 0) + 1
    state["total_cocreate_turns"] = int(state.get("total_cocreate_turns") or 0) + 1


def _maybe_milestone(ctx, user_id: str, state: dict, now: datetime, *, mock: bool = False) -> None:
    """当日共创达阈值时投喂一条关系事件（单日幂等，最多 1 条）。

    幂等有三层：``last_milestone_day`` 拦住本插件的重复调用；``record()`` 的
    唯一索引（user, event_type, source_id=yyyymmdd）拦住并发/重放；即使前两层
    都被绕过，事件层也不会堆出第二条同日记录。

    ``mock`` 轮（无模型的降级回复）不记：那一刻并没有真的协作，写进关系事件库
    等于给关系史造假。状态机照常转移（节奏判断无害），只跳过「沉淀事实」这一步。
    """
    if mock:
        return
    today = now.date().isoformat()
    if int(state.get("day_turns") or 0) < _MILESTONE_DAY_TURNS:
        return
    if state.get("last_milestone_day") == today:
        return
    topic = str(state.get("topic") or "")[:40]
    try:
        relationship_events.record(
            user_id,
            _MILESTONE_EVENT,
            _MILESTONE_SOURCE,
            int(now.strftime("%Y%m%d")),
            subject=topic,
            payload={"topic": topic},
        )
    except Exception:
        # 事件是「沉淀」，不是「这一轮的结果」：写不进去只丢一段记忆，不许影响对话。
        logger.exception("[共创专注] 默契事件写入失败（不影响本轮）")
    state["last_milestone_day"] = today


# --------------------------------------------------------------------------- #
# after_turn 钩子：状态转移
# --------------------------------------------------------------------------- #


def _handle_turn(summary) -> None:
    """一轮提交之后决定「下一轮该是什么节奏」。

    分支顺序即优先级：退出信号 > 共创意图 > 维持信号 > 普通闲聊。
    退出必须排在最前——「先歇会儿，我们把接口收个尾」同时命中两类信号时，
    用户表态的是「停下来」，按协作意图续期会当场违背他的意思。
    """
    ctx = _CTX
    if ctx is None:
        return
    try:
        values = _config(ctx)
        if not bool(values.get("enabled", True)):
            return
        user_id = str(getattr(summary, "user_id", "") or "")
        text = str(getattr(summary, "text", "") or "")
        if not user_id:
            return

        with _STORAGE_LOCK:
            now = _now()
            state = _load_state(ctx, user_id, now)
            before = dict(state)
            enter_streak = _int_config(values, "enter_streak", 2)
            ttl_minutes = _int_config(values, "focus_ttl_minutes", 45)
            mock = bool(getattr(summary, "mock", False))

            # 读时回落：过期即按日常陪伴态处理（这是一次真实变化，会被写回）。
            if state["mode"] == "cocreate" and _expired(state, now):
                state["mode"] = "companion"
                state["streak"] = 0
                state["expires_at"] = ""

            explicit = _match(text, _EXPLICIT_ENTER_CUES)
            if _match(text, _EXIT_CUES):
                state["mode"] = "companion"
                state["streak"] = 0
                state["expires_at"] = ""
            elif explicit or _match(text, _COCREATE_CUES):
                streak = state["streak"] + 1
                if explicit:
                    streak = max(streak, enter_streak)  # 用户自己点了「进入」
                state["streak"] = streak
                if state["mode"] == "cocreate" or streak >= enter_streak:
                    state["mode"] = "cocreate"
                    state["topic"] = _current_topic(user_id, text)
                    state["expires_at"] = (now + timedelta(minutes=ttl_minutes)).isoformat()
                    _count_cocreate_turn(state, now)
                    _maybe_milestone(ctx, user_id, state, now, mock=mock)
            elif state["mode"] == "cocreate" and _topic_continues(user_id, state):
                # 维持信号：没出现协作词，但注意力还在同一个主题上——续期，不清 streak。
                state["expires_at"] = (now + timedelta(minutes=ttl_minutes)).isoformat()
                _count_cocreate_turn(state, now)
                _maybe_milestone(ctx, user_id, state, now, mock=mock)
            elif state["mode"] == "companion":
                state["streak"] = 0

            if state != before:
                state["updated_at"] = now.isoformat()
                ctx.storage.set(user_id, _STATE_KEY, state)
    except Exception:
        logger.exception("[共创专注] 状态转移失败（跳过本轮）")


# --------------------------------------------------------------------------- #
# 语境 provider：只在专注态贡献一段提示
# --------------------------------------------------------------------------- #


class CocreationContextProvider:
    """共创专注态的语境 provider（``provide(user_id, text="") -> str | None``）。

    形状与 ``UnifiedContextAssembler._call_provider`` 的鸭子类型契约对齐：
    优先走关键字调用的 ``provide``，所以这里显式给 ``text`` 默认值——老调用方
    只传 ``user_id`` 也能存活。

    日常陪伴态返回 ``None``（**零额外 token**）是本类最重要的一条契约：专注态
    提示是有代价的上下文预算，不该在 90% 的普通闲聊里白花。
    """

    def __init__(self, ctx) -> None:
        self._ctx = ctx

    def provide(self, user_id: str, text: str = "") -> str | None:
        ctx = self._ctx
        if ctx is None:
            return None
        try:
            values = _config(ctx)
            if not bool(values.get("enabled", True)):
                return None
            now = _now()
            state = _load_state(ctx, user_id, now)
            if state.get("mode") != "cocreate" or _expired(state, now):
                return None
            topic = str(state.get("topic") or "").strip() or "手上的事"
            style = str(values.get("tone_style") or "balanced")
            template = _TONE_HINTS.get(style) or _TONE_HINTS["balanced"]
            return template.format(topic=topic)
        except Exception:
            logger.debug("[共创专注] 语境 provider 失败（本轮不注入）")
            return None


class CocreationFocusService:
    """``cocreation_focus`` 服务的实现：只读查询专注态状态。"""

    def __init__(self, ctx) -> None:
        self._ctx = ctx

    def status(self, user_id: str) -> dict:
        uid = str(user_id or "").strip()
        if not uid or self._ctx is None:
            return {"active": False, "mode": "companion", "topic": ""}
        try:
            values = _config(self._ctx)
            if not bool(values.get("enabled", True)):
                return {"active": False, "mode": "companion", "topic": ""}
            now = _now()
            state = _load_state(self._ctx, uid, now)
            active = state.get("mode") == "cocreate" and not _expired(state, now)
            return {
                "active": active,
                "mode": "cocreate" if active else "companion",
                "topic": str(state.get("topic") or "").strip() if active else "",
            }
        except Exception:
            return {"active": False, "mode": "companion", "topic": ""}

    def is_active(self, user_id: str) -> bool:
        return bool(self.status(user_id).get("active", False))


def _on_user_reset(event) -> None:
    ctx = _CTX
    if ctx is None:
        return
    uid = str(getattr(event, "user_id", "") or "").strip()
    if not uid:
        return
    try:
        with _STORAGE_LOCK:
            ctx.storage.set(uid, _STATE_KEY, _default_state())
    except Exception:
        logger.debug("[共创专注] 用户重置清理失败（跳过）")


# --------------------------------------------------------------------------- #
# 插件入口
# --------------------------------------------------------------------------- #


def register(ctx) -> None:
    """登记能力：服务 + 轮后状态转移钩子 + 语境 provider + 重置事件订阅。

    全部走插件基建的注册面，卸载/重载时 ``cleanup_plugin`` 会一起摘掉。
    """
    global _CTX
    _CTX = ctx
    ctx.provide("cocreation_focus", CocreationFocusService(ctx))
    ctx.on_after_turn(_handle_turn)
    ctx.register_context_provider(CocreationContextProvider(ctx))
    ctx.on_event(UserResetRequested, _on_user_reset)


__all__ = ["CocreationContextProvider", "CocreationFocusService", "register"]
