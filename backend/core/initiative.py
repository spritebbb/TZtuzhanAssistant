# -*- coding: utf-8 -*-
"""主动性引擎：让菟菚在合适的时候主动发起对话，而不是永远被动等。

设计原则（轻量主动、不骚扰）：
- 只在「用户久未聊天」时考虑主动（默认 6 小时；首次发言后 3 天内为 2 小时）；
- 只对「关系足够近」的用户主动（熟悉及以上，初识阶段不主动找——那会像骚扰）；
- 按状态决定主动内容：情绪好想分享 / 记挂着对方的事（特殊日子、上次话题）/ 单纯关心；
- 严格频率限制：每个用户每天最多主动 1 次，全局有冷却，避免刷屏。

主动消息的投递：本模块只负责「判断 + 生成文本」。会话系统是全局的、不绑定
user_id，因此默认**不主动写会话**，而是提供探测与生成能力，由调用方（前端轮询
端点 / 现有 greeting 通道）在合适时机触发。这样既符合「不骚扰」，也不污染会话。
"""
from __future__ import annotations

import asyncio
import datetime
import json
import re
import time
from collections.abc import Awaitable, Callable
from typing import TypedDict

from . import initiative_delivery as _delivery
# ⚠️ config / db 迁后门面已无生成层直接使用，但实现经 ini.config / ini.db 读取它们——
# 这是兼容接口（保住 patch.object(initiative, "config"/"db") 与整体替换绑定的语义），
# 按「门面未直接使用」删掉会让 prompt 路径抛 AttributeError、图片路径被 except 吞掉静默退化。
from .config import config
from .log import logger
from .llm import chat
from .persona import build_system_prompt
from .state import load_state, stage_of
from .userdb import db, kv_del, kv_get, kv_set

# ---- 阈值（可调）----
_MIN_STAGE = "熟悉"        # 最低关系阶段（初识不主动）
_DAILY_MAX_PER_USER = 1    # 每用户每天最多主动 1 次
_GLOBAL_COOLDOWN_SEC = 900  # 全局冷却 15 分钟（避免集中轰炸）
_CHECK_INTERVAL_SEC = 300  # 后台轮询间隔 5 分钟

_STAGE_ORDER = {"初识": 0, "熟悉": 1, "亲密": 2, "恋人": 3}

# F01：_build_proactive_prompt（线程内同步）选中的变体 id，供 generate_proactive_message
# 在生成成功后登记 7 天冷却。进程内字典，键 user_id；重启即失效（冷却表在库里）。
# ⚠️ 刀 2 后所有权仍在本门面：实现经 ini._PROACTIVE_VARIANT_KEY 现取现写。
# 若在 initiative_generation 里另建一份或导入期缓存引用，测试的 .clear() 与整体重新绑定
# 都会与实现脱节，变体冷却契约静默失效。
_PROACTIVE_VARIANT_KEY: dict[str, str] = {}

# 38项#31 软勿扰：桌面感知探测到「IDE + 输入密集」时不硬静默，只把本轮次级源
# 仲裁的 necessity 阈值抬升（与 cost_guard soft 档 necessity_bump 同型）——
# 她在写代码时少打扰，但不是不打扰。标志由 _tick_once 每轮开头重置、门内置位，
# _arbited_proactive 算阈值时消费；fullscreen 硬静默语义不变。
_SOFT_FOCUS_IDLE_SEC = 60.0  # code 类别下，距上次键鼠输入 < 60s 视为输入密集
_SOFT_FOCUS_BUMP = 0.15      # 软降级幅度：necessity 阈值 +0.15（更挑剔地挑话说）
_soft_focus_active = False   # 本轮 tick 是否处于软勿扰（进程内，随 tick 刷新）


def _soft_focus_bump() -> float:
    """本轮次级源 necessity 阈值的软勿扰抬升（0.0 = 未处于软勿扰）。"""
    return _SOFT_FOCUS_BUMP if _soft_focus_active else 0.0


# ---- 消息模型与编解码（已迁到 initiative_delivery，刀 1）----
# 用**直接别名**而不是包装函数：包装会形成「门面→实现→门面」的无限递归，
# 因为实现内部会经门面查这些名字以保住 patch 语义。
ProactiveMessage = _delivery.ProactiveMessage
_message = _delivery._message
_decode_message = _delivery._decode_message
_encode_message = _delivery._encode_message


def _proactive_done_today(user_id: str) -> bool:
    from .proactive_policy import active_done_today

    return active_done_today(user_id)


def _last_chat_ts(user_id: str) -> float | None:
    ts = db.last_message_ts(user_id)
    if not ts:
        return None
    try:
        return datetime.datetime.fromisoformat(ts).timestamp()
    except ValueError:
        return None


def _first_user_chat_ts(user_id: str) -> float | None:
    """返回用户首次发言时间；无用户消息或旧数据时间损坏时返回 None。"""
    try:
        with db._lock:
            row = db.conn.execute(
                "SELECT ts FROM messages WHERE user_id = ? AND role = 'user' "
                "ORDER BY id ASC LIMIT 1",
                (user_id,),
            ).fetchone()
    except Exception:
        return None
    if not row or not row["ts"]:
        return None
    try:
        return datetime.datetime.fromisoformat(row["ts"]).timestamp()
    except (TypeError, ValueError):
        return None


def _idle_hours_for_user(user_id: str, *, now_ts: float | None = None) -> int:
    """按首次发言时间选择主动候选阈值，且不放宽全局配置。"""
    default_hours = config.proactive_idle_hours
    first_chat = _first_user_chat_ts(user_id)
    if first_chat is None:
        return default_hours
    age_seconds = (time.time() if now_ts is None else now_ts) - first_chat
    if 0 <= age_seconds < config.proactive_new_user_days * 86400:
        return min(default_hours, config.proactive_new_user_idle_hours)
    return default_hours


def _eligible_users() -> list[dict]:
    """找出「值得主动找」的用户：久未聊 + 关系够近 + 今天还没主动过。"""
    eligible = []
    from .persona_profiles import active_user_id

    active_uid = active_user_id()
    try:
        with db._lock:
            rows = db.conn.execute(
                "SELECT user_id FROM users WHERE user_id=?", (active_uid,)
            ).fetchall()
    except Exception:
        return eligible
    now = time.time()
    for r in rows:
        uid = r["user_id"]
        user = db.get_user(uid)
        if not user:
            continue
        # 关系够近才主动
        if _STAGE_ORDER.get(stage_of(user["affection"] or 0), 0) < _STAGE_ORDER[_MIN_STAGE]:
            continue
        # 今天已经主动过 → 跳过
        if _proactive_done_today(uid):
            continue
        # 专注陪伴进行中 → 静默（M3.2：安静模式不主动打扰）
        try:
            from .focus import focus_in_progress

            if focus_in_progress(uid):
                continue
        except Exception:
            pass
        # 没聊过或最近在聊 → 跳过（不骚扰正在聊天的人）
        last = _last_chat_ts(uid)
        idle_hours = _idle_hours_for_user(uid, now_ts=now)
        if last is not None and now - last < idle_hours * 3600:
            continue
        eligible.append({"user_id": uid, "last_chat_ts": last})
    # 按「越久没聊越优先」排序，最多取 3 个（一次别主动找太多人）
    eligible.sort(key=lambda x: x["last_chat_ts"] or 0)
    return eligible[:3]


# ---- 通用生成层（已迁到 initiative_generation，刀 2）----
# 导入放在**原五函数所在位置**并紧接着接别名：门面此时已完成 config/log/llm/persona/state/userdb
# 与 _PROACTIVE_VARIANT_KEY、_message、_last_chat_ts 的定义，实现运行时经 _facade() 读到的都是
# 已就绪的名字（GPT 审查建议的落点，比塞进文件头更不容易踩循环导入）。
from . import initiative_generation as _generation

# 用**直接别名**而不是包装函数：本层签名互不相同（_build_proactive_prompt 带仅关键字参数
# has_image），多一层包装就重新打开「实现按 N 参调、门面按 M 参接」的失配面，而刀 1 正是栽在
# 这个坑里（实现按 3 参调 _notify_subscribers、门面包装是 2 参）。实现内部一律经 ini.xxx 调用
# 本层函数，因此别名同样让 patch.object(initiative, "x") 生效。
_build_proactive_prompt = _generation._build_proactive_prompt
_mark_proactive_variant_used = _generation._mark_proactive_variant_used
generate_proactive_message = _generation.generate_proactive_message
_generate_proactive_image = _generation._generate_proactive_image
generate_proactive_content = _generation.generate_proactive_content


_last_global_run = 0.0


async def _tick_once() -> int:
    """执行一轮主动检查，返回实际主动的消息条数。"""
    global _last_global_run, _soft_focus_active
    _soft_focus_active = False  # 38项#31：软勿扰标志随每轮 tick 刷新，不跨 tick 残留
    now = time.time()
    if now - _last_global_run < config.proactive_global_cooldown_sec:
        return 0
    _last_global_run = now

    # D10 成本闸：hard/extreme 档自主主动整体暂停（次级源在 _arbited_proactive
    # 另有一道；此处拦主循环与通用主动，叙事面走行为帧 cost_line）
    try:
        from .cost_guard import check as _cost_ok

        if not _cost_ok("initiative"):
            return 0
    except Exception:
        logger.exception("[主动性] 成本闸异常，按放行处理")

    # NP-14 桌面感知：用户前台全屏（游戏/视频/演示）时本轮主动整体静默——
    # 分寸感是人格的一部分；开关默认关闭，关闭时不探测（隐私默认）。
    # 38项#31 软勿扰：前台是 IDE 且输入密集（< 60s）时不硬静默，改软降级——
    # 置 _soft_focus_active，_arbited_proactive 的 necessity 阈值 +0.15；
    # 开着 IDE 但没动（idle 高）/ browse / other 不降级。
    try:
        if config.desktop_awareness:
            from .desktop_probe import probe_foreground

            probe = probe_foreground()
            if probe.get("category") == "fullscreen":
                return 0
            if (probe.get("category") == "code"
                    and float(probe.get("idle_seconds") or 0.0) < _SOFT_FOCUS_IDLE_SEC):
                _soft_focus_active = True
                logger.info("[主动性] 检测到写代码且输入密集，本轮软勿扰：次级源阈值抬升 {:.2f}",
                            _SOFT_FOCUS_BUMP)
    except Exception:
        logger.exception("[主动性] 桌面感知门异常，按放行处理")

    # 归档建议、约定跟进与心事：统一仲裁点出牌，一轮至多一条；
    # 与通用主动共享每日额度（额度用尽时下方 _eligible_users 自然全跳过）。
    try:
        from .persona_profiles import active_user_id

        uid = active_user_id()
        from .focus import focus_in_progress

        if db.get_user(uid) and not focus_in_progress(uid):
            await _arbitrate_secondary(uid)
    except Exception as e:
        logger.warning("[主动性] 次级主动源仲裁失败: {}", e)

    users = _eligible_users()
    if not users:
        return 0

    count = 0
    for u in users:
        uid = u["user_id"]
        from .proactive_policy import finish_active_claim, try_claim_active

        claim_token = try_claim_active(uid, "initiative-loop", now=now)
        if not claim_token:
            continue
        from .reset import reset_epoch
        epoch = reset_epoch()
        message = await generate_proactive_content(uid)
        if not message:
            finish_active_claim(uid, claim_token, success=False, source="initiative-loop")
            continue
        text, image = message["text"], message["image"]
        from .reset import epoch_is_current
        if not epoch_is_current(epoch):
            finish_active_claim(uid, claim_token, success=False, source="initiative-loop")
            continue
        # 投递：优先走 delivery hook（若注册，实时推给前端）；否则入队，
        # 等前端轮询 /api/initiative 时取走（离线也不丢失）。
        delivered = False
        try:
            delivered = await _deliver(uid, message)
        except Exception as e:
            logger.warning("[主动性] 投递失败: {}", e)
        if not delivered:
            if not await enqueue_proactive(uid, text, image=image, epoch=epoch):
                finish_active_claim(uid, claim_token, success=False, source="initiative-loop")
                continue
        else:
            # 实时投递成功（不经 enqueue），仍需落库，避免刷新后丢失
            if not await _persist_proactive(uid, text, image=image, epoch=epoch):
                # 已实时送到用户，虽然落库失败也必须消耗额度，避免下一轮再发一遍。
                finish_active_claim(uid, claim_token, success=True, source="initiative-loop")
                count += 1
                continue
        if not epoch_is_current(epoch):
            finish_active_claim(uid, claim_token, success=False, source="initiative-loop")
            continue
        finish_active_claim(uid, claim_token, success=True, source="initiative-loop")
        logger.info("[主动性] 已主动联系 {}（{}）: {}", uid, "实时投递" if delivered else "入队待取", text[:40])
        count += 1
        if count >= 3:
            break
    return count


# ---- 投递通道（可注入）----
_deliver_hook = None  # async (user_id, message) -> bool


def set_deliver_hook(hook) -> None:
    """注册主动消息投递回调。hook 签名：async (user_id, message) -> bool。"""
    global _deliver_hook
    _deliver_hook = hook


async def _deliver(user_id: str, message: ProactiveMessage) -> bool:
    if _deliver_hook is None:
        return False
    try:
        safe = _safe_proactive_message(message)
        if safe is None:
            return False
        # 调用方随后会把同一个对象落库；原地替换保证实时展示与持久化一致。
        message.clear()
        message.update(safe)
        return bool(await _deliver_hook(user_id, safe))
    except Exception:
        return False


# ---- 待投递队列与会话落库（已迁到 initiative_delivery，刀 1）----
_PENDING_KEY = _delivery._PENDING_KEY
_safe_proactive_message = _delivery._safe_proactive_message
_persist_proactive = _delivery._persist_proactive
enqueue_proactive = _delivery.enqueue_proactive
dequeue_proactive = _delivery.dequeue_proactive
dequeue_proactive_message = _delivery.dequeue_proactive_message


# ---- SSE 发布订阅（实现已迁到 initiative_delivery，刀 1）----
# ⚠️ 订阅表本体**留在门面**：它是可变对象，测试与外部代码直接读它。若迁到新模块，
# 会分裂成两张表——enqueue 推进一张、SSE 等另一张，实时消息永远送不到。
# 新模块的订阅函数每次接收本对象操作，不另建副本。
_SUBSCRIBERS: dict[str, set[asyncio.Queue]] = {}


def subscribe(user_id: str) -> asyncio.Queue:
    """SSE 连接订阅某 user 的主动消息，返回一个队列（连接据此等待推送）。"""
    return _delivery.subscribe(user_id, _SUBSCRIBERS)


def unsubscribe(user_id: str, q: asyncio.Queue) -> None:
    """SSE 连接断开时取消订阅。"""
    _delivery.unsubscribe(user_id, q, _SUBSCRIBERS)


def _notify_subscribers(user_id: str, message: ProactiveMessage) -> None:
    """入队时广播：唤醒所有订阅该 user 的 SSE 连接。"""
    _delivery._notify_subscribers(user_id, message, _SUBSCRIBERS)


async def initiative_loop() -> None:
    """后台主动性循环：每 _CHECK_INTERVAL_SEC 检查一轮。

    异常全捕获，绝不因主动引擎故障拖垮服务。
    """
    logger.info("[主动性] 引擎启动，轮询间隔 {}s", config.proactive_check_interval_sec)
    while True:
        try:
            from ..storage import runtime as _rt

            if not _rt.migration_gate_engaged():
                n = await _tick_once()
                if n:
                    logger.info("[主动性] 本轮主动联系 {} 人", n)
        except Exception as e:
            logger.warning("[主动性] 循环异常: {}", e)
        await asyncio.sleep(config.proactive_check_interval_sec)


async def poll_message_for(user_id: str) -> ProactiveMessage | None:
    """供前端轮询：检查该用户是否「值得被主动联系」，是则生成并返回一条消息。

    与后台 loop 的区别：这是「拉」模式，由前端在打开窗口/定时轮询时调用，
    适合 Electron 桌面端这种有明确前台窗口的场景。返回消息文本或 None。
    """
    from .reset import reset_epoch, reset_in_progress
    if reset_in_progress():
        return None
    # D10 成本闸：拉模式主动同样受熔断（用户聊天不经过本函数）
    try:
        from .cost_guard import check as _cost_ok

        if not _cost_ok("initiative"):
            return None
    except Exception:
        pass
    epoch = reset_epoch()
    user = db.get_user(user_id)
    if not user:
        return None
    # 关系够近才主动
    if _STAGE_ORDER.get(stage_of(user["affection"] or 0), 0) < _STAGE_ORDER[_MIN_STAGE]:
        return None
    # 今天已主动过
    if _proactive_done_today(user_id):
        return None
    # 专注陪伴进行中 → 静默（M3.2）
    try:
        from .focus import focus_in_progress

        if focus_in_progress(user_id):
            return None
    except Exception:
        pass
    # 最近在聊则不打扰。P3-37：与 push 通道同口径使用 _idle_hours_for_user——
    # 拉模式此前恒用 config 默认 6h，新用户前 3 天的 2h 档在桌面端主路径不生效
    last = _last_chat_ts(user_id)
    if last is not None and time.time() - last < _idle_hours_for_user(user_id) * 3600:
        return None
    from .proactive_policy import finish_active_claim, try_claim_active

    claim_token = try_claim_active(user_id, "initiative-poll")
    if not claim_token:
        return None
    message = await generate_proactive_content(user_id)
    from .reset import epoch_is_current
    if not epoch_is_current(epoch):
        finish_active_claim(user_id, claim_token, success=False, source="initiative-poll")
        return None
    if message:
        if not await _persist_proactive(
            user_id, message["text"], image=message["image"], epoch=epoch
        ):
            finish_active_claim(user_id, claim_token, success=False, source="initiative-poll")
            return None
        if not epoch_is_current(epoch):
            finish_active_claim(user_id, claim_token, success=False, source="initiative-poll")
            return None
        finish_active_claim(user_id, claim_token, success=True, source="initiative-poll")
    else:
        finish_active_claim(user_id, claim_token, success=False, source="initiative-poll")
    return message


async def poll_for(user_id: str) -> str | None:
    """兼容旧调用：执行轮询主动，但只返回文字。"""
    message = await poll_message_for(user_id)
    return message["text"] if message else None


# ---- 统一主动仲裁器（路线图原则 3，短名单债务 #2）----
# 背景：归档建议/约定跟进/心事表达过去各自维护去重键、绕过原子占位与每日
# 额度，同一轮 _tick_once 里可能连发多条。现在所有次级源出牌都必须经过
# _arbited_proactive：勿扰（空闲）→ 安静模式（专注静默）→ 源内去重 →
# 原子占位（与问候/通用主动共享每日额度 + 失败冷却）→ 生成 → 统一队列投递。
# 语义变化：次级源现在也消耗每日主动额度（此前绕过）；专注收尾复盘仍按
# M3.2 拍板不占额度、不经此闸门。


# ---- 统一仲裁层（已迁到 initiative_arbiter，刀 3）----
# 导入放在原仲裁区位置：门面此时已完成上半部分定义；实现运行时经 _facade() 读门面，
# 加载期不反向依赖。
from . import initiative_arbiter as _arbiter

# 直接别名：`_arbited_proactive` 有 8 个业务入参（1 位置 + 7 仅关键字），包一层就重新打开
# 「实现按 N 参调、门面按 M 参接」的失配面（刀 1 踩过）。
_arbited_proactive = _arbiter._arbited_proactive

# 原 _arbitrate_secondary 内部的 6 个闭包，已提升为新模块的模块级函数，这里同名导出，
# 使它们可被单独替换/审查。
_maybe_interest_share = _arbiter._maybe_interest_share
_maybe_activity_invite = _arbiter._maybe_activity_invite
_maybe_surprise = _arbiter._maybe_surprise
_maybe_outing_note = _arbiter._maybe_outing_note
_maybe_companion_request = _arbiter._maybe_companion_request
_maybe_watch_change = _arbiter._maybe_watch_change


async def _arbitrate_secondary(user_id: str) -> bool:
    """次级源按优先级出牌；同一轮至多发一条，先到先得。

    优先级：约定跟进（她记着你的事）> 未完成心事（Narrative Planner 择优）
    > 归档建议（工具性提醒）> 惊喜编排（低频、只基于真实共同产物）。
    通用闲聊式主动仍走 _eligible_users 兜底，
    与次级源共享同一份每日额度——额度用尽后自然全部静默。

    ⚠️ 组链必须发生在**调用时**：`patch.object(initiative, "_maybe_rhythm_followup", ...)`
    只改门面属性，若在导入期构造常量元组，元组会继续持有原函数、补丁静默失效。
    真实顺序以本表为准（不是上面那段简化优先级，也不是某行注释的暗示）：
    interest_share 第 9、activity_invite 第 10、surprise 第 11。
    """
    proposers = (
        _maybe_rhythm_followup,
        maybe_prepare_then_remind,
        maybe_follow_up_promise,
        maybe_express_pending_thoughts,
        maybe_suggest_archive,
        _maybe_outing_note,
        _maybe_watch_change,
        _maybe_companion_request,
        _maybe_interest_share,
        _maybe_activity_invite,
        _maybe_surprise,
    )
    return await _arbiter._arbitrate_secondary(user_id, proposers=proposers)



# ---- 主动 Agent：需要「先做事」的约定，先备料再汇报 ----

_PREPARE_CUE_RE = re.compile(r"查|准备|整理|调研|资料|方案|清单|对比|汇总|跟进")
_PREPARE_TIMEOUT = 45        # 备料阶段的硬时限（秒），超时降级为普通提醒
_prepare_attempted_today: set[str] = set()   # 每用户每天至多一次（进程内即可，够用）


async def _prepare_material(user_id: str, promise: dict) -> str:
    """派一个有界的工具轮次先把材料备好（查证/整理），失败返回空串。

    这是「主动 Agent」与「主动说话」的分界：她不是干提醒，而是先把该做的
    功课做掉，再带着结果来找你。所有工具调用仍走确认钩子与审计。
    """
    content = str(promise.get("content") or "")
    prompt = (
        f"[任务] 用户之前说过：「{content}」。今天到了该跟进的日子。\n"
        "请先用工具把这件事需要的材料准备好（能查的查一下、该整理的整理一下），"
        "然后用 2~3 句话给出你准备好的要点；查不到就如实说，不要编。"
    )
    try:
        from ..tools.service import run_tool_round
        from .llm import chat as _chat, chat_native as _chat_native
        from .persona_profiles import persona_name_for_user_id

        messages = [
            {"role": "system", "content": (
                f"你是{persona_name_for_user_id(user_id)}，正在为一次主动跟进做准备。"
                "只输出要点，不要寒暄。"
            )},
            {"role": "user", "content": prompt},
        ]
        result = await asyncio.wait_for(
            run_tool_round(
                messages,
                chat=lambda ms: _chat(ms),
                chat_native=lambda ms, tools: _chat_native(ms, tools),
                max_loops=2,
            ),
            timeout=_PREPARE_TIMEOUT,
        )
        return str(result or "").strip()[:600]
    except Exception:
        logger.info("[主动仲裁] 备料失败，降级为普通提醒")
        return ""


async def maybe_prepare_then_remind(user_id: str) -> str | None:
    """到点且「需要准备」的约定：先派工具备料，再带着结果主动开口。

    只有内容命中准备线索（查/整理/调研…）才走这条路，其余交给普通约定跟进；
    每日至多一次，避免把主动额度耗在反复备料上。
    """
    from datetime import date as _date

    today = _date.today().isoformat()
    key = f"{user_id}:{today}"
    if key in _prepare_attempted_today or _promise_followed_today(user_id):
        return None
    from .userdb import get_due_promises, mark_promise_done

    due = get_due_promises(user_id, _date.today())
    if not due:
        return None
    promise = next((p for p in due if _PREPARE_CUE_RE.search(str(p.get("content") or ""))), None)
    if promise is None:
        return None
    # P3-33：进入仲裁前即登记当日 attempt——attempt 键此前只在投递成功时
    # 写入，LLM 持续故障的日子里每个失败冷却周期都会重跑一次 45s 工具轮，
    # 一天最多约 90 次，违背「每日至多一次」的既定意图。
    _prepare_attempted_today.add(key)

    async def produce() -> str | None:
        material = await _prepare_material(user_id, promise)
        if not material:
            return await _generate_promise_followup(user_id, promise)
        return f"你之前说「{str(promise.get('content'))[:40]}」。我先替你把功课做了：\n{material}"

    def on_delivered() -> None:
        mark_promise_done(promise["id"])
        _mark_promise_followed(user_id)
        _prepare_attempted_today.add(key)

    return await _arbited_proactive(
        user_id,
        source="initiative:prepare_remind",
        idle_minutes=_PROMISE_IDLE_MIN,
        done_today=lambda: _promise_followed_today(user_id),
        produce=produce,
        on_delivered=on_delivered,
    )


async def _maybe_rhythm_followup(user_id: str) -> str | None:
    """P2-05A 有期限追发：上一轮被打断的「待补一句」，20 分钟后可发、2 小时过期。

    复用 _arbited_proactive 的空闲/额度/勿扰仲裁；无追发时零开销返回。
    """
    from .conversation_rhythm import mark_sent, ready_followups

    ready = ready_followups(user_id)
    if not ready:
        return None
    item = ready[0]
    hint = item.get("hint", "")

    async def produce() -> str | None:
        user = db.get_user(user_id)
        if not user:
            return None
        affection_val = user["affection"] or 0
        sys_prompt = build_system_prompt(
            stage=stage_of(affection_val),
            address=user["nickname_pref"] or "",
            lover_confirm=bool(user["lover_confirm"]),
            first_chat=False,
            affection=affection_val,
            user_id=user_id,
        )
        return await chat(
            [
                {"role": "system", "content": sys_prompt},
                {
                    "role": "user",
                    "content": (
                        f"刚才聊到一半有句话没说完：{hint}。"
                        "现在自然地把这半句补上——像想起什么随口接着说，"
                        "一句就够，别解释「我刚才想说什么」，别加括号动作。"
                    ),
                },
            ],
            max_tokens=60,
            temperature=0.85,
            thinking=False,  # 小预算：思考会吃光预算
        )

    text = await _arbited_proactive(
        user_id,
        source="initiative:rhythm_followup",
        idle_minutes=5,
        done_today=lambda: False,
        produce=produce,
        on_delivered=lambda: mark_sent(user_id, item["origin_turn_id"]),
    )
    if text is None:
        # 没发出去（额度/勿扰）：保留实例等下个窗口，过期自然作废
        return None
    return text


# ---- 主动归档建议（会话过长时，菟菚主动提醒归档，而非擅自清空）----

_ARCHIVE_THRESHOLD = 40      # 当前会话消息数达到该值时提醒归档
_ARCHIVE_IDLE_MIN = 15       # 距最后一条真实聊天 ≥ 该分钟数才提醒归档（避免正聊天时插话）
_ARCHIVE_SUGGEST_KEY = "initiative:archive_suggest"  # kv 去重键


def _archive_suggested_today(user_id: str) -> bool:
    today = datetime.date.today().isoformat()
    return kv_get(user_id, f"{_ARCHIVE_SUGGEST_KEY}:{today}") is not None


def _mark_archive_suggested(user_id: str) -> None:
    today = datetime.date.today().isoformat()
    kv_set(user_id, f"{_ARCHIVE_SUGGEST_KEY}:{today}", "1")


def _build_archive_suggest_prompt(user_id: str) -> list[dict] | None:
    """拼一条「建议归档」的菟菚风格消息。"""
    user = db.get_user(user_id)
    if not user:
        return None
    affection_val = user["affection"] or 0
    sys_prompt = build_system_prompt(
        stage=stage_of(affection_val),
        address=user["nickname_pref"] or "",
        lover_confirm=bool(user["lover_confirm"]),
        first_chat=False,
        affection=affection_val,
        user_id=user_id,
    )
    return [
        {"role": "system", "content": sys_prompt},
        {
            "role": "user",
            "content": (
                "你们已经聊了很长一段了，这段对话攒了不少内容。"
                "你发现再聊下去前面的话会越来越难翻找，想提醒对方："
                "可以把这段对话归档存档，然后开一段新的。"
                "自然地说一句，别命令式、别啰嗦，一句到两句就够，"
                "符合当前人格卡的性格与说话方式，别加括号动作。"
            ),
        },
    ]


async def _generate_archive_suggest(user_id: str) -> str | None:
    msgs = _build_archive_suggest_prompt(user_id)
    if not msgs:
        return None
    try:
        text = await chat(msgs, max_tokens=100, temperature=0.85,
                          thinking=False)  # 小预算：思考会吃光预算
        return text.strip()[:200] or None
    except Exception as e:
        logger.warning("[主动性] 归档建议生成失败: {}", e)
        return None


async def maybe_suggest_archive(user_id: str) -> str | None:
    """判断当前会话是否过长需要提醒归档，是则生成并投递一条建议消息。

    返回投递的消息文本（None = 无需提醒或投递失败）。采用「建议式」而非
    自动归档：擅自清空当前对话可能让用户丢失上下文，提醒更稳妥。

    「别打扰正在聊的人」：即使会话已 ≥ 阈值，若用户最近还在聊天
    （距最后一条真实消息 < _ARCHIVE_IDLE_MIN 分钟），也不提醒——
    归档建议是「你歇下来时」的轻提醒，不该在对方正聊得热络时硬插。
    空闲、源内去重、原子占位与每日额度统一由 _arbited_proactive 仲裁。
    """
    try:
        from ..session import store as _store

        count = await _store.message_count(_store.CURRENT_SESSION_ID)
    except Exception:
        return None
    if count < _ARCHIVE_THRESHOLD:
        return None

    async def produce() -> str | None:
        return await _generate_archive_suggest(user_id)

    return await _arbited_proactive(
        user_id,
        source="initiative:archive_suggest",
        idle_minutes=_ARCHIVE_IDLE_MIN,
        done_today=lambda: _archive_suggested_today(user_id),
        produce=produce,
        on_delivered=lambda: _mark_archive_suggested(user_id),
    )


# ---- 未完成心事（M5）：Narrative Planner 择优，经既有主动队列表达 ----
_PLANNER_KEY = "initiative:planner_expressed"  # kv 去重键（每日最多一条）
_PLANNER_IDLE_MIN = 120
_COMPANION_IDLE_MIN = 120


async def _produce_companion_request(user_id: str) -> str | None:
    """G04：她的求助经统一仲裁投递，投递成功才置 offered（24h 倒计时）。

    候选不绕过 initiative——额度、勿扰、冷却、失败退避全部复用仲裁闸门；
    门槛不达标或没有生活源时零开销返回。
    """
    from .companion_requests import mark_offered, maybe_create_candidate, offer_prompt, pending_candidate

    candidate = await asyncio.to_thread(pending_candidate, user_id)
    if candidate is None:
        created = await asyncio.to_thread(maybe_create_candidate, user_id)
        if not created:
            return None
        candidate = await asyncio.to_thread(pending_candidate, user_id)
    if candidate is None:
        return None

    user = db.get_user(user_id)
    if not user:
        return None

    async def produce() -> str | None:
        sys_prompt = build_system_prompt(
            stage=stage_of(user["affection"] or 0),
            address=user["nickname_pref"] or "",
            lover_confirm=bool(user["lover_confirm"]),
            first_chat=False,
            affection=user["affection"] or 0,
            user_id=user_id,
        )
        msgs = [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": offer_prompt(user_id, candidate)},
        ]
        return (await chat(msgs, max_tokens=80, temperature=0.85,
                           thinking=False)).strip()[:200]  # 小预算：思考会吃光预算

    text = await _arbited_proactive(
        user_id,
        source="initiative:companion_request",
        idle_minutes=_COMPANION_IDLE_MIN,
        done_today=lambda: False,  # 同一候选投递成功即转 offered，不会重复出牌
        produce=produce,
        on_delivered=lambda: mark_offered(user_id, int(candidate["id"])),
    )
    if text:
        logger.info("[求助] 已发出请求 #{}", candidate["id"])
    return text


async def maybe_express_pending_thoughts(user_id: str) -> str | None:
    """把到点的未完成心事用她自己的话主动提一句（每日最多一条，只在空闲时）。

    复用统一仲裁闸门（原子占位/共享每日额度/失败冷却）与既有投递队列；
    不新增任何绕过仲裁的发送路径。
    """
    today = datetime.date.today().isoformat()
    if kv_get(user_id, f"{_PLANNER_KEY}:{today}") is not None:
        return None
    from .narrative_planner import build_express_prompt, plan_next
    from .pending_thoughts import mark_expressed, record_attempt

    user = db.get_user(user_id)
    if not user:
        return None
    thought = await asyncio.to_thread(plan_next, user_id, stage_of(user["affection"] or 0))
    if thought is None:
        return None

    async def produce() -> str | None:
        sys_prompt = build_system_prompt(
            stage=stage_of(user["affection"] or 0),
            address=user["nickname_pref"] or "",
            lover_confirm=bool(user["lover_confirm"]),
            first_chat=False,
            affection=user["affection"] or 0,
            user_id=user_id,
        )
        msgs = [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": build_express_prompt(thought)},
        ]
        return (await chat(msgs, max_tokens=80, temperature=0.85,
                           thinking=False)).strip()[:200]  # 小预算：思考会吃光预算

    text = await _arbited_proactive(
        user_id,
        source="initiative:pending_thought",
        idle_minutes=_PLANNER_IDLE_MIN,
        done_today=lambda: kv_get(user_id, f"{_PLANNER_KEY}:{today}") is not None,
        produce=produce,
        on_delivered=lambda: mark_expressed(thought["id"]),
        on_failed=lambda: record_attempt(thought["id"]),
    )
    if text:
        kv_set(user_id, f"{_PLANNER_KEY}:{today}", "1")
        logger.info("[心事] 已表达未完成心事 #{}：{}", thought["id"], text[:40])
    return text


# ---- 约定跟进（C6）：到点的约定，她主动问起 ----
_PROMISE_FOLLOWUP_KEY = "initiative:promise_followup"  # kv 去重键（每日最多一次）
_PROMISE_IDLE_MIN = 120  # 距最后一条真实聊天 ≥ 该分钟数才跟进（别打断正聊的人）


def _promise_followed_today(user_id: str) -> bool:
    today = datetime.date.today().isoformat()
    return kv_get(user_id, f"{_PROMISE_FOLLOWUP_KEY}:{today}") is not None


def _mark_promise_followed(user_id: str) -> None:
    today = datetime.date.today().isoformat()
    kv_set(user_id, f"{_PROMISE_FOLLOWUP_KEY}:{today}", "1")


def _build_promise_followup_prompt(user_id: str, promise: dict) -> list[dict] | None:
    """拼一条「跟进约定」的菟菚风格消息。"""
    user = db.get_user(user_id)
    if not user:
        return None
    affection_val = user["affection"] or 0
    sys_prompt = build_system_prompt(
        stage=stage_of(affection_val),
        address=user["nickname_pref"] or "",
        lover_confirm=bool(user["lover_confirm"]),
        first_chat=False,
        affection=affection_val,
        user_id=user_id,
    )
    if promise.get("owner") == "assistant":
        # P2-03 对称约定：她自己许下的事到点了——坦白进展或已完成，
        # 不找借口不装没事人；用户不需要为此做任何事，也不许扣用户分。
        ask = (
            f"你之前亲口答应过一件事：{promise['content']}。"
            "现在到了你说好的时候。主动向对方交代这件事——做完了就自然地说结果，"
            "没做完就坦白进度和下一步补救，别找借口、别装作忘了、更别反过来催对方；"
            "一句到两句就够，符合当前人格卡的性格与说话方式，别加括号动作。"
        )
    else:
        ask = (
            f"你一直记着一件事：{promise['content']}。"
            "现在到了该问问的时候了。主动开口自然地提起这件事——"
            "像朋友随口问起，不像催债、不像提醒事项、别一板一眼；"
            "一句到两句就够，符合当前人格卡的性格与说话方式，别加括号动作。"
        )
    return [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": ask},
    ]


async def maybe_follow_up_promise(user_id: str) -> str | None:
    """到点的约定，菟菚主动问起（每日最多一次，只在用户空闲时）。

    返回投递的消息文本（None = 无需跟进或投递失败）。
    「在乎」从话术变成行为：她记得你说过的事，并且真的会来问。
    空闲、原子占位、共享每日额度与失败冷却统一由 _arbited_proactive 仲裁。
    """
    if _promise_followed_today(user_id):
        return None
    from .userdb import get_due_promises, mark_promise_done

    due = get_due_promises(user_id, datetime.date.today())
    if not due:
        return None
    promise = due[0]

    async def produce() -> str | None:
        return await _generate_promise_followup(user_id, promise)

    def on_delivered() -> None:
        mark_promise_done(promise["id"])
        try:
            from .relationship_events import record_promise_completed

            record_promise_completed(user_id, promise)
        except Exception:
            logger.exception("[主动性] 约定完成事件记录失败（不影响跟进）")
        try:
            # P2-04 链式反应：约定跟进完成 → 建「正向回望」链实例（一次，幂等）
            from .event_chains import on_promise_completed

            on_promise_completed(user_id, promise["id"])
        except Exception:
            logger.exception("[主动性] 链式回望建链失败（不影响跟进）")
        _mark_promise_followed(user_id)

    text = await _arbited_proactive(
        user_id,
        source="initiative:promise_followup",
        idle_minutes=_PROMISE_IDLE_MIN,
        done_today=lambda: _promise_followed_today(user_id),
        produce=produce,
        on_delivered=on_delivered,
    )
    if text:
        logger.info("[主动性] 已跟进约定：{}", promise["content"][:40])
    return text


async def _generate_promise_followup(user_id: str, promise: dict) -> str | None:
    msgs = _build_promise_followup_prompt(user_id, promise)
    if not msgs:
        return None
    try:
        text = await chat(msgs, max_tokens=100, temperature=0.85,
                          thinking=False)  # 小预算：思考会吃光预算
        return text.strip()[:200] or None
    except Exception as e:
        logger.warning("[主动性] 约定跟进生成失败: {}", e)
        return None


# ---- SSE 长连接（实现已迁到 initiative_delivery，刀 1）----
_SSE_HEARTBEAT_SEC = _delivery._SSE_HEARTBEAT_SEC
_SSE_QUEUE_POLL_SEC = _delivery._SSE_QUEUE_POLL_SEC


async def sse_event_stream(user_id: str):
    """SSE 事件流：订阅主动消息推送 + 心跳保活（实现见 initiative_delivery）。

    ⚠️ 必须保持**异步生成器**：调用方 async for / StreamingResponse 直接依赖这个形状。
    ⚠️ 不能写成裸转发（`async for x in inner: yield x`）。实测外层 aclose() 之后，
    裸转发不会立即关闭内层生成器，退订要再等两轮事件循环——这违背「关闭后订阅表
    立即清空」的既有契约（见 tests/test_initiative_sse_contract.py 的 aclose 用例）。
    所以这里显式在 finally 里关闭内层。
    """
    inner = _delivery.sse_event_stream(user_id)
    try:
        async for frame in inner:
            yield frame
    finally:
        await inner.aclose()
