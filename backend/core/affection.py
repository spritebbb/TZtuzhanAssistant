# -*- coding: utf-8 -*-
"""关系维度门面：信任 × 亲密二维关系的**唯一权威入口**。

Slice A（状态机重塑）之后的职责边界：
- **派生规则（只读）**：阶段 / 羁绊 / 阶段内小档 / 前端展示负载；
- **二维入账**：``apply_relationship_event`` / ``revert_relationship_event`` 是唯一
  改数值的路径（调试入口 ``set_affection`` 例外）；
- **时间维度**：``on_message`` 只做跨天回滚、每日批处理补跑、恋人确认；
- **反向钩子登记**：两条薄转发，``patch("backend.core.affection.xxx")`` 才跟得上。

历史包袱（文本判定规则、旧分值常量、刷屏内存态、单日扣分累计、心情倍率缩放、逐条
聊天加分）已全部清出本模块：文本判定与 legacy 垫片移入 ``_affection_legacy`` 并在下面
**显式再导出**（``affection.check_abuse(...)`` 与 ``patch("backend.core.affection.
check_abuse")`` 照旧生效），其余直接删除；**本模块不导入 ``mood``**（心情只由 pipeline 的 ``apply_impulse`` 驱动）。
"""
from datetime import date, datetime, timedelta

from ..storage.db_gateway import gateway
from ._affection_legacy import (ABUSE_PENALTY, ABUSE_WORDS, APOLOGY_BONUS, APOLOGY_WORDS,
                                BAD_ADDRESS_PENALTY, BAD_ADDRESS_WORDS, CARE_BONUS, CARE_WORDS,
                                COMPLIMENT_BONUS, COMPLIMENT_WORDS, DEEP_CHAT_BONUS,
                                DISMISS_PENALTY, EARLY_CONFESSION_PENALTY, HOBBY_BONUS,
                                MEMORY_REFERENCE_BONUS, NICKNAME_BONUS, RESPECT_BONUS,
                                SHARING_BONUS, EARLY_CONFESSION_WORDS, SHARING_WORDS,
                                check_abuse, check_apology, check_bad_address, check_care,
                                check_compliment, check_early_confession, check_nickname_used,
                                check_sharing, try_daily_bonus)
from .deferred import module as _deferred
from .fact_decay import decay_expired_facts_async
from .hooks import (fire_affection_changed, register_affection_dimensions_hook,
                    register_promise_done_hook)
from .log import logger
from .tasks import schedule
from .userdb import db

# 本模块自己的公开符号 + legacy 再导出符号。后者一个都不能少：调用方按
# ``affection.<name>`` 取值，测试按 ``patch("backend.core.affection.<name>")`` 打桩，
# 名字消失只会让 patch **静默失效**（测试照绿、实际打真库）。
__all__ = [
    "STAGE_THRESHOLDS", "BOND_LEVELS", "stage_of", "bond_level", "bond_level_name",
    "DIMENSION_RULES", "dimensions_of", "dimensions_stage", "bond_level_dimensions",
    "apply_relationship_event", "revert_relationship_event", "set_affection", "display",
    "describe", "substage_of", "on_message", "apply_abuse_penalty", "try_daily_bonus",
    "check_abuse", "check_bad_address", "check_early_confession", "check_care",
    "check_apology", "check_sharing", "check_compliment", "check_nickname_used",
    "ABUSE_PENALTY", "ABUSE_WORDS", "HOBBY_BONUS", "RESPECT_BONUS", "DISMISS_PENALTY",
    "CARE_BONUS", "DEEP_CHAT_BONUS", "NICKNAME_BONUS", "MEMORY_REFERENCE_BONUS",
    "APOLOGY_BONUS", "SHARING_BONUS", "COMPLIMENT_BONUS", "BAD_ADDRESS_PENALTY",
    "EARLY_CONFESSION_PENALTY", "BAD_ADDRESS_WORDS", "EARLY_CONFESSION_WORDS",
    "CARE_WORDS", "APOLOGY_WORDS", "SHARING_WORDS", "COMPLIMENT_WORDS",
]

# ---- 恋人羁绊等级 ----
BOND_LEVELS = (
    (75, "眷恋", "你们已经是恋人，感情深厚，彼此已经是对方生活的一部分。"),
    (85, "热恋", "你们正处于热恋期，一日不见如隔三秋，黏在一起是最幸福的事。"),
    (95, "白头", "你们已经认定彼此，感情像老酒一样越陈越香，默契十足，一个眼神就懂对方在想什么。"),
)

STAGE_THRESHOLDS = ((0, "初识"), (25, "熟悉"), (50, "亲密"), (75, "恋人"))


def stage_of(affection: int) -> str:
    """好感度 → 阶段名称（阈值升序，取不超过该值的最高档；负值归初识）。"""
    return ([name for threshold, name in STAGE_THRESHOLDS if affection >= threshold]
            or [STAGE_THRESHOLDS[0][1]])[-1]


def bond_level(affection: int) -> tuple[str, str] | None:
    """好感度 → 恋人羁绊等级 (名称, 描述)；非恋人阶段返回 None。"""
    if affection < 75:
        return None
    _, name, desc = [lvl for lvl in BOND_LEVELS if affection >= lvl[0]][-1]
    return name, desc


def bond_level_name(affection: int) -> str:
    return (bond_level(affection) or ("",))[0]


# ---- 阶段内小档（14.10.1，2026-09-07 拍板）：每阶段内按主维划早/中/晚三档 ----
# 只读派生，不落库不写账；切点 = 阶段起点 + 区间宽度 × 1/3 与 × 2/3。
_SUBSTAGE_CUTS = {"初识": (8, 17), "熟悉": (33, 42), "亲密": (58, 67), "恋人": (85, 95)}


def substage_of(trust: int, intimacy: int) -> tuple[str, str]:
    """(trust, intimacy) → (阶段, 小档)。主维 = min(两维)。"""
    main = min(int(trust), int(intimacy))
    stage = stage_of(main)
    cut1, cut2 = _SUBSTAGE_CUTS[stage]
    if main < cut1:
        return stage, "早"
    return (stage, "中") if main < cut2 else (stage, "晚")


# ---- P2-01 信任 × 亲密二维关系（权威路径，ADR: docs/adr/M9-relationship-dimensions.md）----

# 事件 → 两维增量（14.10 首版映射；rule_id 封闭集合）
DIMENSION_RULES: dict[str, tuple[int, int]] = {
    "promise_confirmed": (2, 0),            # 明确约定 → trust+2
    "boundary_respected": (1, 0),           # 明确尊重边界 → trust+1
    "user_self_disclosure": (0, 1),         # 用户自愿真实披露 → intimacy+1
    "persona_disclosure_accepted": (0, 2),  # 被明确接纳的角色披露 → intimacy+2
    "confirmed_offense": (-2, 0),           # 已确认冒犯 → trust-2（tension 走旧上限）
    "manual": (0, 0),                       # 调试入口走 set_affection，不入账
}
# 每日聚合上限：正向每维 ≤ +4，负向每维 ≥ -6（超限截断，正负独立核算）
_DAILY_POSITIVE_CAP = 4
_DAILY_NEGATIVE_CAP = -6


def dimensions_of(user_id: str) -> tuple[int, int]:
    """读取两维；NULL（未迁移）按旧 affection 回退（只读，不落库）。"""
    u = db.get_user(user_id)
    if not u:
        return 0, 0
    aff, trust, intimacy = int(u["affection"] or 0), u["trust"], u["intimacy"]
    return (int(trust) if trust is not None else aff,
            int(intimacy) if intimacy is not None else aff)


def dimensions_stage(trust: int, intimacy: int) -> str:
    """双门槛阶段：min(trust, intimacy) 按原 25/50/75 阈值。"""
    return stage_of(min(int(trust), int(intimacy)))


def bond_level_dimensions(trust: int, intimacy: int) -> tuple[str, str] | None:
    """双门槛羁绊：min(trust, intimacy) 按原 75/85/95 阈值。"""
    return bond_level(min(int(trust), int(intimacy)))


def _clamp_daily(user_id: str, trust_delta: int, intimacy_delta: int) -> tuple[int, int]:
    """把本笔增量截断到当日聚合上限内（正向 ≤ +4、负向 ≥ -6，正负独立核算）。"""
    t_pos, t_neg, i_pos, i_neg = db.dimension_totals_for_day(
        user_id, date.today().isoformat())
    out = [trust_delta, intimacy_delta]
    for k, (pos, neg) in enumerate(((t_pos, t_neg), (i_pos, i_neg))):
        if out[k] > 0:
            out[k] = min(out[k], max(0, _DAILY_POSITIVE_CAP - pos))
        elif out[k] < 0:
            out[k] = max(out[k], _DAILY_NEGATIVE_CAP - neg)
    return out[0], out[1]


def apply_relationship_event(user_id: str, event_id: int, rule_id: str) -> tuple[int, int]:
    """事件入账：唯一 (user, event, rule) 幂等，clamp 后更新两维并同步 affection=min。

    返回更新后的 (trust, intimacy)；重复入账直接返回当前值，不二次加分。
    """
    if rule_id not in DIMENSION_RULES:
        raise ValueError(f"未登记的关系事件规则: {rule_id}")
    raw_t, raw_i = DIMENSION_RULES[rule_id]
    with gateway.transaction() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO relationship_dimension_ledger "
            "(user_id, event_id, rule_id, trust_delta, intimacy_delta, occurred_at) "
            "VALUES (?, ?, ?, 0, 0, ?)",
            (user_id, int(event_id), rule_id, datetime.now().isoformat(timespec="seconds")),
        )
        if cur.rowcount == 0:
            return dimensions_of(user_id)  # 幂等：已入账过
        delta_t, delta_i = _clamp_daily(user_id, raw_t, raw_i)
        # 把实际增量（可能被日限截断）写回本行；rule_id 保留原始规则可追溯
        conn.execute(
            "UPDATE relationship_dimension_ledger SET trust_delta=?, intimacy_delta=? "
            "WHERE user_id=? AND event_id=? AND rule_id=? AND reverted_at IS NULL",
            (delta_t, delta_i, user_id, int(event_id), rule_id),
        )
        trust, intimacy = dimensions_of(user_id)
        trust = max(0, min(100, trust + delta_t))
        intimacy = max(0, min(100, intimacy + delta_i))
        conn.execute("UPDATE users SET trust=?, intimacy=?, affection=? WHERE user_id=?",
                     (trust, intimacy, min(trust, intimacy), user_id))
    # 钩子必须在网关事务提交之后跑（钩子内部有自己的事务，提前跑会把半截事务落库）。
    # L05：同一事件由唯一 reducer 算领域增量（禁止双入口叠加）。Slice 1.5b-1：
    # 实现方 domain_trust 在导入期反向登记本钩子，本模块因此零 import domain_trust。
    try:
        fire_affection_changed(user_id, int(event_id), rule_id)
    except Exception:
        logger.warning("[领域信任] 领域入账失败（不影响全局维度）：event={}", event_id)
    u = db.get_user(user_id)
    if u and int(u["affection"] or 0) >= 75 and not u["lover_confirm"]:
        db.set_lover_confirm(user_id)
    return dimensions_of(user_id)


def revert_relationship_event(user_id: str, event_id: int, rule_id: str) -> tuple[int, int]:
    """撤销一笔入账：标记 reverted_at 并按该笔 delta 反向扣除（clamp）。"""
    with gateway.transaction() as conn:
        row = conn.execute(
            "SELECT trust_delta, intimacy_delta FROM relationship_dimension_ledger "
            "WHERE user_id=? AND event_id=? AND rule_id=? AND reverted_at IS NULL",
            (user_id, int(event_id), rule_id),
        ).fetchone()
        if row is None:
            return dimensions_of(user_id)
        conn.execute(
            "UPDATE relationship_dimension_ledger SET reverted_at=? "
            "WHERE user_id=? AND event_id=? AND rule_id=?",
            (datetime.now().isoformat(timespec="seconds"), user_id, int(event_id), rule_id),
        )
        trust, intimacy = dimensions_of(user_id)
        trust = max(0, min(100, trust - int(row["trust_delta"])))
        intimacy = max(0, min(100, intimacy - int(row["intimacy_delta"])))
        conn.execute("UPDATE users SET trust=?, intimacy=?, affection=? WHERE user_id=?",
                     (trust, intimacy, min(trust, intimacy), user_id))
    return dimensions_of(user_id)


def set_affection(user_id: str, value: int) -> None:
    """手动设置好感度（0-100），用于调试/调节：两维同值。"""
    db.set_affection_absolute(user_id, value)


def display(user_id: str) -> dict:
    """关系前端展示负载（P2-01 二维版）：value/fill 是兼容字段（取 min），
    next/next_at 是主维视角的下一阶段。"""
    trust, intimacy = dimensions_of(user_id)
    main = min(trust, intimacy)
    _, substage = substage_of(trust, intimacy)
    bl = bond_level(main)
    nt_name, nt_at = next(((s, t) for t, s in STAGE_THRESHOLDS if t > main), ("圆满", 100))
    if main >= 100:
        nt_name, nt_at = "", None
    return {"value": main, "trust": trust, "intimacy": intimacy, "stage": stage_of(main),
            "substage": substage, "bond": bl[0] if bl else "", "next": nt_name,
            "next_at": nt_at, "fill": main}


def describe(user_id: str) -> str:
    """关系描述文本（含进度条）；主维与 ``display`` 同源：min(trust, intimacy)。"""
    if not db.get_user(user_id):
        return "尚未有记录"
    main = min(dimensions_of(user_id))
    line = (f"好感度 {main} · 阶段「{stage_of(main)}」\n"
            f"{'█' * (main // 10)}{'░' * (10 - main // 10)}")  # 进度条（10 格）
    nxt = next((t for t, _ in STAGE_THRESHOLDS if t > main), None)
    if nxt:
        line += f"\n距离下一阶段还需 {nxt - main} 点"
    bl = bond_level(main)
    return line + (f"\n羁绊 · {bl[0]}" if bl else "")


def _catch_up_daily_batches(user_id: str, user: dict, today: date) -> None:
    """补跑 (last_batch_date, 昨天] 之间有消息的日子，单次最多回溯 30 天。

    边界语义（2026-09-06 修复 off-by-one）：``last_batch_date`` 是「最后已处理日」，
    缺省时从最早消息日起算；循环用 ``<=`` 包含昨天——连续每天聊天时 anchor 恰好等于
    昨天，严格 ``<`` 会把唯一要处理的一天排除；30 天上限同时约束两个分支（P2-16）。
    """
    # daily 门面反向依赖本模块（常量 + 入账函数），静态 import 会成环（Slice 1.5b-1）；
    # deferred 在调用那一刻按名取模块对象，与函数内 import 运行期等价。
    run_daily_batch = _deferred("daily").run_daily_batch
    yesterday = today - timedelta(days=1)
    floor_day = yesterday - timedelta(days=29)  # 补跑窗口上限 30 天
    if user["last_batch_date"]:
        cur = max(date.fromisoformat(user["last_batch_date"]) + timedelta(days=1), floor_day)
    else:
        earliest = db.earliest_message_day(user_id)
        cur = max(date.fromisoformat(earliest), floor_day) if earliest else yesterday
    while cur <= yesterday:
        if db.messages_between(user_id, cur, cur):
            schedule(f"daily:{user_id}:{cur}",
                     lambda uid=user_id, d=cur: run_daily_batch(uid, d))
        else:
            db.set_batch_date(user_id, cur.isoformat())  # 空日推进标记，避免重复扫描
        cur += timedelta(days=1)


async def on_message(user_id: str, text: str = "") -> None:
    """用户消息入口：只剩时间维度规则（跨天回滚 / 批处理补跑 / 恋人确认）。

    逐条消息的加分/扣分/刷屏/心情倍率已随 Slice A 下线：数值只经
    ``apply_relationship_event`` 变更；``text`` 仅为兼容既有调用点保留，本函数不读它。
    """
    user = db.ensure_user(user_id)
    if user is None:
        return
    today = date.today()
    if user["last_chat_date"] != today.isoformat():
        # 回来的第一句也要触发一次事实衰减：离线期间全是空日时不会有 daily batch 被
        # 调度。与 run_daily_batch 的接入互为兜底，函数本身幂等。
        try:
            schedule(f"fact-decay:{user_id}:{today.isoformat()}",
                     lambda uid=user_id: decay_expired_facts_async(uid))
        except Exception:
            logger.exception("[好感度] 过期事实清理调度失败")
        if user["last_chat_date"]:
            try:
                _catch_up_daily_batches(user_id, user, today)
            except Exception:
                logger.exception("[好感度] 跨天补跑调度失败，回退只补昨天")
                try:
                    yesterday = today - timedelta(days=1)
                    if user["last_batch_date"] != yesterday.isoformat():
                        run_daily_batch = _deferred("daily").run_daily_batch
                        schedule(f"daily:{user_id}:{yesterday}",
                                 lambda uid=user_id, d=yesterday: run_daily_batch(uid, d))
                except Exception:
                    pass
        db.set_chat_date(user_id, today.isoformat())  # batch 标记由批处理执行后完成
    # 恋人达成（首次）→ 触发第二次称呼确认（双门槛：min(trust, intimacy)）
    if min(dimensions_of(user_id)) >= 75:
        fresh = db.get_user(user_id)
        if fresh and not fresh["lover_confirm"]:
            db.set_lover_confirm(user_id)


def apply_abuse_penalty(user_id: str, text: str) -> bool:
    """关键词辱骂兜底（供 pipeline 在语义感知降级/失败时调用）。

    与 ``_affection_legacy.apply_abuse_penalty`` 同口径，但**刻意在本模块重写**：它读
    本模块的 ``check_abuse`` / ``ABUSE_PENALTY``，``patch("...affection.check_abuse")``
    才真正生效——转发 legacy 的话 patch 只改到本模块属性，legacy 内部自己的引用不变。
    """
    if not check_abuse(text):
        return False
    db.update_affection(user_id, ABUSE_PENALTY, "辱骂")
    return True


# ---- Slice 1.5b-1：把「入账 / 读数」实现反向注入给下层调用方 ----
# 这两条是 L2 判定能力，userdb（L1 门面）与 domain_trust（L05）都需要，但它们被本模块
# 依赖，直接 import 就是导入环。改成导入期登记进 ``hooks``：下层只 fire，不知道实现是谁。
# ⚠️ 登记的是薄转发函数而不是 apply_relationship_event / dimensions_of 本身：后者会在
# 登记那一刻把引用钉死，patch("backend.core.affection.xxx") 就不再跟随。

def _promise_done_entry(user_id: str, promise_id: int) -> None:
    """userdb.mark_promise_done 的入账钩子（按 promise id 幂等）。"""
    apply_relationship_event(user_id, int(promise_id), "promise_confirmed")


def _affection_dimensions_entry(user_id: str) -> tuple[int, int]:
    """domain_trust 播种领域快照时读的当前二维读数。"""
    return dimensions_of(user_id)


register_promise_done_hook(_promise_done_entry)
register_affection_dimensions_hook(_affection_dimensions_entry)
