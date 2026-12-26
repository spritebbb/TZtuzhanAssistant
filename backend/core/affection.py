"""好感度系统：阶段映射 + 即时规则（每日首次/陪伴、刷屏、辱骂、恋人达成）。

v2 优化：
- 正向互动奖励：用称呼、关心菟菚、回应主动消息、深度聊天、引用记忆
- 惩罚调优：刷屏阈值放宽、单日扣分上限、辱骂分级
- 恋人羁绊等级：眷恋(75-84) / 热恋(85-94) / 白头(95-100)
- 体验感：进度条、好感变动自然融入对话

【P3-38 行为须知】自 P2-01（M9 ADR）起本模块全部即时规则仅 legacy 留痕：
update_affection 只写 affection_log（reason 带 [legacy] 前缀），不再修改
users.affection/trust/intimacy。两维变化只走 apply_relationship_event /
set_affection_absolute。下文所有「加分/扣分」描述均为审计流水语义，
不改变真实数值。
"""
import asyncio as _asyncio
import re
from collections import deque
from datetime import date, datetime, timedelta

from ..storage.db_gateway import gateway
from .config import config
from .deferred import module as _deferred
from .fact_decay import decay_expired_facts_async
from .hooks import (fire_affection_changed, register_affection_dimensions_hook,
                    register_promise_done_hook)
from .log import logger
from .mood import idle_decay_if_due, mood_bonus_multiplier
from .mood import today_weather as _today_weather
from .tasks import schedule
from .userdb import db, kv_get, kv_set

# ---- 分值常量（对应 bot-design.md 规则）----
DAY_FIRST_BONUS = 2         # 每天首次聊天
DAILY_COMPANION = 1         # 当日陪伴
HOBBY_BONUS = 1             # 用户聊自己的爱好（每日总结判定）
RESPECT_BONUS = 1           # 尊重菟菚的喜好（每日总结判定）
DISMISS_PENALTY = -3        # 轻视、不重视（每日总结判定）
SPAM_PENALTY = -2           # 刷屏
ABUSE_PENALTY = -5          # 辱骂（严重）
BAD_ADDRESS_PENALTY = -2    # 要求不合适的称呼（轻扣）
EARLY_CONFESSION_PENALTY = -1  # 过早表白/求婚（初识/熟悉阶段，轻扣）

# ---- v2 新增正向奖励 ----
NICKNAME_BONUS = 1            # 用户用菟菚的称呼交流（每日上限1次）
CARE_BONUS = 1                # 用户关心菟菚（每日上限1次）
DEEP_CHAT_BONUS = 2           # 当天有深度/走心对话（每日总结判定）
MEMORY_REFERENCE_BONUS = 1    # 用户提到过去共同经历/菟菚提过的事（每日上限1次）

# ---- v3 新增互动触发（好感度深化：更多真实感触发事件）----
APOLOGY_BONUS = 2             # 用户真诚道歉（每日上限1次，抵消前扣分）
SHARING_BONUS = 1             # 用户主动分享心事/烦恼/秘密（每日上限1次）
COMPLIMENT_BONUS = 1          # 用户夸菟菚（每日上限1次）

# ---- 惩罚调优 ----
_SPAM_WINDOW_SECONDS = 8      # 放宽到 8 秒（原10秒）
_SPAM_MAX_COUNT = 4           # 放宽到 4 条（原3条）
DAILY_PENALTY_LIMIT = -10     # 单日扣分不超 -10（防止连续扣负）

# ---- 恋人羁绊等级 ----
BOND_LEVELS = (
    (75, "眷恋", "你们已经是恋人，感情深厚，彼此已经是对方生活的一部分。"),
    (85, "热恋", "你们正处于热恋期，一日不见如隔三秋，黏在一起是最幸福的事。"),
    (95, "白头", "你们已经认定彼此，感情像老酒一样越陈越香，默契十足，一个眼神就懂对方在想什么。"),
)

STAGE_THRESHOLDS = ((0, "初识"), (25, "熟悉"), (50, "亲密"), (75, "恋人"))

# 基础辱骂词库（可扩充）
ABUSE_WORDS = [
    "傻逼", "煞笔", "沙比", "废物", "去死", "贱人", "畜生",
    "脑残", "智障", "滚蛋", "cnm", "草泥马",
]

# ---- 辱骂词自动变体生成 ----
# 手工词库永远跟不上谐音/缩写/叠词的翻新速度，这里在运行时把「核心辱骂字」组合展开，
# 自动补上常见的变体写法，让检测覆盖面更广、无需手工逐个维护。
# 设计：维护一组「脏字根」（各自带同音/近音字映射）+ 一组「脏尾缀」，两两拼接生成变体；
# 再叠加固定的拼音缩写 / 谐音映射，全部转小写做词界匹配。

# 脏字根 → 可替换的同音/近音字（含原字本身）
_ABUSE_ROOTS: dict[str, tuple[str, ...]] = {
    "傻": ("傻", "煞", "沙", "纱", "啥", "s", "sh"),
    "逼": ("逼", "比", "笔", "碧", "币", "b"),
    "贱": ("贱", "鉴", "见", "j"),
    "操": ("操", "草", "曹", "艹", "c"),
    "妈": ("妈", "马", "吗", "m"),
    "鸡": ("鸡", "妓", "j"),
    "死": ("死", "屎", "s"),
    "狗": ("狗", "苟", "g"),
    "滚": ("滚", "g"),
    "脑": ("脑", "n"),
    "废": ("废", "f"),
}

# 脏尾缀（常见辱骂构词尾部）
_ABUSE_SUFFIXES: tuple[str, ...] = (
    "逼", "比", "狗", "货", "蛋", "玩意", "东西", "bi", "b",
)

# 固定谐音/缩写整词（直接匹配，不分字）
_ABUSE_ALIASES: tuple[str, ...] = (
    "sb", "s.b", "傻x", "傻x", "傻叉", "沙雕", "傻屌", "二逼", "2b", "2逼",
    "垃圾", "狗逼", "狗比", "狗东西", "龟儿子", "死妈", "尼玛", "你妈", "他妈",
    "nmsl", "cnm", "草泥马", "卧槽", "我操", "我草", "艹你", "操你",
    # 拼音连写变体（谐音「傻逼」等，避免手工词库漏掉）
    "shabi", "shabi", "shadiao", "sha屌", "jianguo", "jianbi", "erbi",
)

# 拼音连写 → 生成的中文含义（补充 _ABUSE_ALIASES 未覆盖的常见拼音整词）
_PINYIN_ALIASES: tuple[str, ...] = (
    "nima", "nimade", "tamade", "wocao", "woca", "gun", "gunni", "qu死",
    "siquanjia", "quanjiasi", "草", "艹",
)

# 英文辱骂词（词界匹配，避免「asb」「sbxi」等子串误伤）
_ABUSE_EN_WORDS = ("sb", "cnm", "fuck", "shit", "bitch")


def _expand_abuse_words() -> frozenset[str]:
    """运行时展开辱骂词变体集合（缓存，进程内只算一次）。"""
    variants: set[str] = set(ABUSE_WORDS)
    variants.update(_ABUSE_ALIASES)
    variants.update(_ABUSE_EN_WORDS)
    variants.update(_PINYIN_ALIASES)
    # 脏字根两两组合成常见双字辱骂（傻逼/煞笔/沙比…自动覆盖）
    for _root_key, root_alts in _ABUSE_ROOTS.items():
        for suffix in _ABUSE_SUFFIXES:
            for alt in root_alts:
                variants.add(alt + suffix)
    # 同义根之间拼接（如「傻狗」「贱货」「狗东西」等已含在上述组合里）
    # 英文词单独补（词界匹配）
    return frozenset(v.lower() for v in variants if v)


_ABUSE_EXPANDED: frozenset[str] | None = None


def _abuse_set() -> frozenset[str]:
    global _ABUSE_EXPANDED
    if _ABUSE_EXPANDED is None:
        _ABUSE_EXPANDED = _expand_abuse_words()
    return _ABUSE_EXPANDED


# 可能误伤的常用词（如「爬」匹配「爬山」、「垃圾」匹配「垃圾分类」）：命中时需排除
_ABUSE_WORDS_NEED_CONTEXT = {
    "垃圾": ("垃圾分类", "垃圾处理", "垃圾回收", "垃圾袋", "垃圾堆"),
    "恶心": ("吃多了", "有点恶心", "恶心的"),
    "妈的": ("他妈", "你妈"),
}

# 辱骂词指向"别人"时的对象词：当辱骂词和目标对象词同时出现，判断不是在骂菟菚。
# 例子：「傻逼领导」「妈的，那领导...」「sb同事」——骂的是对方，不该扣菟菚好感。
# 注意：不放单字「他/她/它/这/那」（太常见，会误伤「他妈的」这类真粗口/对菟菚的辱骂）。
_ABUSE_OTHER_TARGET = (
    "领导", "老板", "老师", "同事", "同学", "他们", "她们",
    "主任", "经理", "主管", "组长", "班长", "这货", "那货", "这家伙",
    "学校", "公司", "单位", "客户", "甲方", "客服", "boss", "leader", "sb领导", "sb同事",
)


def check_abuse(text: str) -> bool:
    lowered = text.lower()
    # ① 若辱骂词指向的是"别人"（骂的对象不是菟菚），不判为辱骂菟菚。
    #    规则：整个消息里同时出现了辱骂词 + 其他对象词 → 视为在骂别人，跳过。
    #    注意：不能只看辱骂词后面，因「傻逼领导」「他妈的」顺序可能相反或跨句。
    if any(t in lowered for t in _ABUSE_OTHER_TARGET):
        return False

    for w in _abuse_set():
        # 纯英文/拼音缩写：词界匹配，避免「sb」误配「asb」「sbxi」等子串
        if w.isascii():
            if re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", lowered):
                return True
            continue
        # 中文字词：命中即算，但对易误伤词检查上下文白名单
        if w in lowered and not any(b in lowered for b in _ABUSE_WORDS_NEED_CONTEXT.get(w, ())):
            return True
    return False

# 不合适的称呼（要求菟菚这样称呼会拒绝并扣好感度，可扩充）
BAD_ADDRESS_WORDS = [
    # 辱骂/侮辱类
    "傻逼", "煞笔", "沙比", "骚狗", "母狗", "贱狗", "臭狗", "狗逼", "狗东西", "贱人", "废物", "垃圾",
    # 亲属辈分类（失当）
    "爸爸", "爹", "爹爹", "爷爷", "奶奶", "祖宗",
]

# 过早表白/求婚词（初识/熟悉阶段视为变态行为，拒绝；亲密/恋人阶段不受限）
EARLY_CONFESSION_WORDS = [
    "结婚", "嫁给我", "娶我", "求婚", "当我女朋友", "当我老婆", "当我男朋友", "当我老公",
    "做我女朋友", "做我老婆", "我喜欢你", "我爱你", "永远在一起", "私奔",
]

# 用户关心菟菚的关键词（关心话检测）
CARE_WORDS = [
    "你还好吗", "你没事吧", "累不累", "辛苦了", "你也要休息", "你也要注意",
    "你冷不冷", "你热不热", "你饿不饿", "照顾好自己", "你也要好好的",
    "别太累", "别熬夜", "你也要睡", "别勉强", "你开心吗", "你心情好吗",
    "怎么了", "你没事", "担心你", "想你", "想你了",
]

# 刷屏判定（每用户最近消息时间戳，内存态）
_timestamps: dict[str, deque[float]] = {}
# 刷屏已罚标记：同一突发窗口内只罚一次，避免连续扣分
_spam_triggered: set[str] = set()


def stage_of(affection: int) -> str:
    """好感度 → 阶段名称。"""
    label = STAGE_THRESHOLDS[0][1]
    for threshold, name in STAGE_THRESHOLDS:
        if affection >= threshold:
            label = name
    return label


def bond_level(affection: int) -> tuple[str, str] | None:
    """好感度 → 恋人羁绊等级 (名称, 描述)；非恋人阶段返回 None。"""
    if affection < 75:
        return None
    name, desc = BOND_LEVELS[0][1], BOND_LEVELS[0][2]
    for threshold, n, d in BOND_LEVELS:
        if affection >= threshold:
            name, desc = n, d
    return name, desc


def bond_level_name(affection: int) -> str:
    bl = bond_level(affection)
    return bl[0] if bl else ""


# ---- 阶段内小档（14.10.1，2026-09-07 拍板）：每阶段内按主维划早/中/晚三档 ----
# 只读派生，不落库不写账；切点 = 阶段起点 + 区间宽度 × 1/3 与 × 2/3
# （初识 8/17、熟悉 33/42、亲密 58/67），恋人期沿用羁绊界 75/85/95。
_SUBSTAGE_CUTS = {
    "初识": (8, 17),
    "熟悉": (33, 42),
    "亲密": (58, 67),
    "恋人": (85, 95),
}


def substage_of(trust: int, intimacy: int) -> tuple[str, str]:
    """(trust, intimacy) → (阶段, 小档)。主维 = min(两维)；P2-01 前调用方传同一 affection。"""
    main = min(int(trust), int(intimacy))
    stage = stage_of(main)
    cut1, cut2 = _SUBSTAGE_CUTS[stage]
    if main < cut1:
        return stage, "早"
    if main < cut2:
        return stage, "中"
    return stage, "晚"


# ---- P2-01 信任 × 亲密二维关系（权威路径，ADR: docs/adr/M9-relationship-dimensions.md）----

# 事件 → 两维增量（14.10 首版映射；rule_id 封闭集合）
DIMENSION_RULES: dict[str, tuple[int, int]] = {
    "promise_confirmed": (2, 0),          # 明确约定 → trust+2
    "boundary_respected": (1, 0),         # 明确尊重边界 → trust+1
    "user_self_disclosure": (0, 1),       # 用户自愿真实披露 → intimacy+1
    "persona_disclosure_accepted": (0, 2),  # 被明确接纳的角色披露 → intimacy+2
    "confirmed_offense": (-2, 0),         # 已确认冒犯 → trust-2（tension 走旧上限）
    "manual": (0, 0),                     # 调试入口走 set_affection_absolute，不入账
}
# 每日聚合上限：正向每维 ≤ +4，负向每维 ≥ -6（超限截断）
_DAILY_POSITIVE_CAP = 4
_DAILY_NEGATIVE_CAP = -6


def dimensions_of(user_id: str) -> tuple[int, int]:
    """读取两维；NULL（未迁移）按旧 affection 回退（只读，不落库）。"""
    u = db.get_user(user_id)
    if not u:
        return 0, 0
    aff = int(u["affection"] or 0)
    trust = u["trust"]
    intimacy = u["intimacy"]
    return (int(trust) if trust is not None else aff,
            int(intimacy) if intimacy is not None else aff)


def dimensions_stage(trust: int, intimacy: int) -> str:
    """双门槛阶段：min(trust, intimacy) 按原 25/50/75 阈值。"""
    return stage_of(min(int(trust), int(intimacy)))


def bond_level_dimensions(trust: int, intimacy: int) -> tuple[str, str] | None:
    """双门槛羁绊：min(trust, intimacy) 按原 75/85/95 阈值。"""
    return bond_level(min(int(trust), int(intimacy)))


def _daily_dimension_totals(user_id: str) -> tuple[tuple[int, int], tuple[int, int]]:
    """当天有效（未撤销）ledger 的两维（正合计, 负合计），正负独立核算。"""
    today = date.today().isoformat()
    with gateway.read() as conn:
        rows = conn.execute(
            "SELECT trust_delta, intimacy_delta FROM relationship_dimension_ledger "
            "WHERE user_id = ? AND occurred_at LIKE ? AND reverted_at IS NULL",
            (user_id, f"{today}%"),
        ).fetchall()
    t = [int(r["trust_delta"]) for r in rows]
    i = [int(r["intimacy_delta"]) for r in rows]
    return ((sum(v for v in t if v > 0), sum(v for v in t if v < 0)),
            (sum(v for v in i if v > 0), sum(v for v in i if v < 0)))


def _clamp_daily(user_id: str, trust_delta: int, intimacy_delta: int) -> tuple[int, int]:
    """把本笔增量截断到当日聚合上限内（正向 ≤ +4、负向 ≥ -6，正负独立）。"""
    (t_pos, t_neg), (i_pos, i_neg) = _daily_dimension_totals(user_id)
    out_t, out_i = trust_delta, intimacy_delta
    if trust_delta > 0:
        out_t = min(trust_delta, max(0, _DAILY_POSITIVE_CAP - t_pos))
    elif trust_delta < 0:
        out_t = max(trust_delta, _DAILY_NEGATIVE_CAP - t_neg)
    if intimacy_delta > 0:
        out_i = min(intimacy_delta, max(0, _DAILY_POSITIVE_CAP - i_pos))
    elif intimacy_delta < 0:
        out_i = max(intimacy_delta, _DAILY_NEGATIVE_CAP - i_neg)
    return out_t, out_i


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
            (user_id, int(event_id), rule_id,
             datetime.now().isoformat(timespec="seconds")),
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
        conn.execute(
            "UPDATE users SET trust=?, intimacy=?, affection=? WHERE user_id=?",
            (trust, intimacy, min(trust, intimacy), user_id),
        )
    # 以下钩子必须在上面的网关事务提交之后运行（钩子内部有自己的事务，不能
    # 在外层事务未提交时运行，否则会把半截事务提前落库）。
    # L05：同一事件由唯一 reducer 同时算领域增量（禁止双入口叠加）。
    # Slice 1.5b-1：实现方 domain_trust 在导入期经 register_affection_changed_hook
    # 反向登记，本模块因此零 import domain_trust（core 内不许有导入环）。
    try:
        fire_affection_changed(user_id, int(event_id), rule_id)
    except Exception:
        logger.warning("[领域信任] 领域入账失败（不影响全局维度）：event={}", event_id)
    # 恋人达成检测（与旧 set_affection_absolute 同口径）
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
        conn.execute(
            "UPDATE users SET trust=?, intimacy=?, affection=? WHERE user_id=?",
            (trust, intimacy, min(trust, intimacy), user_id),
        )
    return dimensions_of(user_id)


def set_affection(user_id: str, value: int) -> None:
    """手动设置好感度（0-100），用于调试/调节。"""
    db.set_affection_absolute(user_id, value)


def display(user_id: str) -> dict:
    """关系前端展示负载（P2-01 二维版）。

    trust/intimacy: 0-100 两维；value/fill: 兼容字段，取 min（双门槛派生）
    stage/bond/substage: 双门槛阶段、羁绊与阶段内小档（14.10/14.10.1）
    next/next_at: 主维视角的下一阶段
    """
    trust, intimacy = dimensions_of(user_id)
    main = min(trust, intimacy)
    stage = stage_of(main)
    bl = bond_level(main)
    bond = bl[0] if bl else ""
    _, substage = substage_of(trust, intimacy)
    nt_name, nt_at = "", None
    for t, s in STAGE_THRESHOLDS:
        if t > main:
            nt_name, nt_at = s, t
            break
    if nt_at is None:
        nt_name, nt_at = "圆满", 100
    if main >= 100:
        nt_name, nt_at = "", None
    return {
        "value": main,
        "trust": trust,
        "intimacy": intimacy,
        "stage": stage,
        "substage": substage,
        "bond": bond,
        "next": nt_name,
        "next_at": nt_at,
        "fill": main,
    }


def describe(user_id: str) -> str:
    """返回该用户好感度与阶段的描述文本（含进度条）。"""
    u = db.get_user(user_id)
    if not u:
        return "尚未有记录"
    aff = u["affection"]
    stage = stage_of(aff)
    # 进度条（10 格）
    bar_amt = aff // 10
    bar = "█" * bar_amt + "░" * (10 - bar_amt)
    # 找下一阶段
    next_threshold = None
    for t, s in STAGE_THRESHOLDS:
        if t > aff:
            next_threshold = t
            break
    line = f"好感度 {aff} · 阶段「{stage}」\n{bar}"
    if next_threshold:
        line += f"\n距离下一阶段还需 {next_threshold - aff} 点"
    bl = bond_level(aff)
    if bl:
        line += f"\n羁绊 · {bl[0]}"
    return line


def check_bad_address(name: str) -> bool:
    """判断是否为不合适的称呼（侮辱类 / 失当亲属称谓）。"""
    return any(w in name for w in BAD_ADDRESS_WORDS)


def check_early_confession(text: str) -> bool:
    """判断是否为过早的表白/求婚（初识/熟悉阶段触发拒绝）。

    排除否定式误判：「我不喜欢你」「别喜欢我」等不应算表白。
    """
    if not any(w in text for w in EARLY_CONFESSION_WORDS):
        return False
    # 命中词前有否定词 → 不是表白（「不/别/没/不想」）
    for w in EARLY_CONFESSION_WORDS:
        idx = text.find(w)
        if idx < 0:
            continue
        before = text[max(0, idx - 4):idx]
        if any(neg in before for neg in ("不", "别", "没", "不想", "别想", "才不")):
            continue
        return True
    return False


def check_care(text: str) -> bool:
    """判断用户是否在关心菟菚。"""
    lowered = text.lower()
    return any(w in lowered for w in CARE_WORDS)


# 用户道歉/求原谅（修复关系，抵消前扣分）
APOLOGY_WORDS = [
    "对不起", "抱歉", "是我的错", "我错了", "原谅我", "别生气", "我不好",
    "是我不好", "向你道歉", "对不起啦", "别不理我", "我知道错了", "我再也不了",
    "我反省", "我不该", "下次不会了", "别生我的气",
]

# 用户主动分享心事/烦恼/秘密（走心互动）
SHARING_WORDS = [
    "跟你说个事", "告诉你一个秘密", "告诉你个秘密", "跟你讲讲", "我最近有点烦",
    "我心里难受", "悄悄告诉你", "想跟你说说", "跟你倾诉", "跟你说心里话",
    "跟你讲个事", "跟你说说心里话", "跟你说点心里话", "跟你说件", "跟你聊聊最近",
]

# 用户夸菟菚
COMPLIMENT_WORDS = [
    "你好可爱", "你好温柔", "你真棒", "你好漂亮", "你真贴心", "喜欢你这样",
    "你真好", "你最好了", "你好懂我", "你太会了", "被你暖到", "你治愈",
    "你好乖", "你好香", "你好会说话",
]


def check_apology(text: str) -> bool:
    """判断用户是否在道歉/求原谅。"""
    lowered = text.lower()
    return any(w in lowered for w in APOLOGY_WORDS)


def check_sharing(text: str) -> bool:
    """判断用户是否在主动分享心事/秘密。"""
    lowered = text.lower()
    return any(w in lowered for w in SHARING_WORDS)


def check_compliment(text: str) -> bool:
    """判断用户是否在夸菟菚。"""
    lowered = text.lower()
    return any(w in lowered for w in COMPLIMENT_WORDS)


def check_nickname_used(text: str, pref: str | None) -> bool:
    """判断用户是否在当前消息里用了菟菚的称呼（pref）。"""
    if not pref or pref == "你":
        return False
    return pref in text


def _spam_hit(user_id: str) -> bool:
    now = datetime.now().timestamp()
    q = _timestamps.setdefault(user_id, deque())
    while q and now - q[0] > _SPAM_WINDOW_SECONDS:
        q.popleft()
    q.append(now)
    if len(q) >= _SPAM_MAX_COUNT:
        if user_id in _spam_triggered:
            return False  # 同一突发窗口内已罚过，不再重复扣
        _spam_triggered.add(user_id)
        return True
    # 窗口已清 → 清除标记，下次突发可重新触发
    _spam_triggered.discard(user_id)
    return False


def _cleanup_timestamps() -> None:
    """定期清理不活跃用户的刷屏时间戳（避免内存无界增长）。"""
    now = datetime.now().timestamp()
    stale = [uid for uid, q in list(_timestamps.items()) if not q or now - q[-1] > 3600]
    for uid in stale:
        _timestamps.pop(uid, None)
        _spam_triggered.discard(uid)


# ---- 每日奖励去重（用 user_meta 表）----


def _daily_bonus_done(user_id: str, bonus_key: str) -> bool:
    """检查当天该奖励是否已触发过。"""
    today = date.today().isoformat()
    return kv_get(user_id, f"bonus:{today}:{bonus_key}") is not None


def _mark_daily_bonus(user_id: str, bonus_key: str) -> None:
    today = date.today().isoformat()
    kv_set(user_id, f"bonus:{today}:{bonus_key}", "1")


def try_daily_bonus(user_id: str, bonus_key: str, delta: int, reason: str) -> bool:
    """尝试给一次每日上限奖励；当天已给过则跳过。返回是否执行。"""
    if _daily_bonus_done(user_id, bonus_key):
        return False
    db.update_affection(user_id, delta, reason)
    _mark_daily_bonus(user_id, bonus_key)
    return True


# ---- 单日扣分累计 ----

def _daily_penalty_total(user_id: str) -> int:
    """当天已累计扣分总和（负值）。"""
    today = date.today().isoformat()
    with gateway.read() as conn:
        rows = conn.execute(
            "SELECT delta FROM affection_log WHERE user_id=? AND ts LIKE ? AND delta < 0",
            (user_id, f"{today}%"),
        ).fetchall()
    return sum(r["delta"] for r in rows)


def _penalty_ok(user_id: str, delta: int) -> bool:
    """检查这一笔扣分是否会导致当天扣分超限。"""
    if delta >= 0:
        return True
    total = _daily_penalty_total(user_id) + delta
    return total >= DAILY_PENALTY_LIMIT


async def on_message(user_id: str, text: str) -> None:
    """每次收到用户消息时调用：处理好感度时间维度规则与日期回滚。

    职责边界（拟人核心层改造后的约定）：
    - 冷落衰减（久没聊 → 心情先降）、心情倍率读取；
    - 基础聊天奖励（每次 +1，日上限 10）、每日首次/陪伴奖励、跨天回滚；
    - 刷屏扣分（纯频率维度，语义感知不覆盖）；
    - 恋人达成触发第二次称呼确认。
    注意：不在此处做「辱骂」关键词扣分——那由 pipeline 在语义感知降级/失败时
    走 apply_abuse_penalty 兜底，避免与语义 affection_delta 双重计分。
    """
    user = db.ensure_user(user_id)
    today = date.today()

    # 定期清理不活跃用户的时间戳（每 50 条消息检查一次）
    if len(_timestamps) > 1000:
        _cleanup_timestamps()

    # ---- 心情读取（只读，不再独立算互动增减）----
    # 拟人核心层改造：这句话对「心情」的影响统一由 pipeline 的 apply_impulse
    # （语义感知）驱动，这里的心情相关只做两件事：
    #   1. 应用「冷落衰减」（久没聊 → 心情先降），这是纯时间维度、语义感知不覆盖；
    #   2. 读取当前心情值，用于下面好感度增减的倍率缩放（心情好加分多、扣分少）。
    # 不再调用 mood.on_user_message（它会做关键词互动检测，与语义感知重复计心情）。
    # 此外本函数还负责「好感度时间维度规则」：基础聊天奖励、每日首次/陪伴奖励、
    # 跨天回滚、刷屏扣分、恋人确认（见函数 docstring），这些与语义感知不重叠。
    _mood_city = config.mood_city
    try:
        if _mood_city:
            await _asyncio.to_thread(_today_weather, _mood_city)  # 预热天气（日缓存，通常已命中）
    except Exception:
        pass

    mood = idle_decay_if_due(user_id, city=_mood_city)
    # 心情 → 好感度变动倍率（心情好加分多、扣分少；心情差反之）
    mult = mood_bonus_multiplier(mood)

    def _scale_delta(delta: int) -> int:
        """按心情倍率缩放一个变动值（不落库，供检查/落库复用）。"""
        if delta >= 0:
            return round(delta * mult)
        # 心情差时扣分更狠：低落(0.6) → 扣分×1.4；雀跃(1.5) → 扣分×0.5
        # 负向变动至少保底 delta 本身：避免雀跃时 round(-0.5)=0 把轻微扣分吞掉
        scaled = round(delta * (2.0 - mult))
        return min(delta, scaled)

    def _scaled(delta: int, reason: str) -> int:
        """按心情倍率缩放好感度变动并落库，返回实际 delta（0 表示不变动）。"""
        scaled = _scale_delta(delta)
        if scaled != 0:
            db.update_affection(user_id, scaled, reason)
        return scaled

    # ---- 基础聊天奖励：每次消息 +1，每日上限 10 次 ----
    # 让日常聊天就能涨好感度，不依赖特定关键词或后台任务
    chat_count_key = f"bonus:{today.isoformat()}:chat_count"
    chat_count = int(kv_get(user_id, chat_count_key) or "0")
    if chat_count < 10:
        _scaled(1, "日常聊天")
        kv_set(user_id, chat_count_key, str(chat_count + 1))

    # ---- 跨天回滚：昨日每日总结 + 新一天首次聊天/陪伴 ----
    last_day = user["last_chat_date"]
    if last_day != today.isoformat():
        # 即使离线期间全是空日、没有任何 daily batch 会被调度，回来的第一句也要
        # 触发一次事实衰减。与 run_daily_batch 的接入互为兜底，函数本身幂等。
        try:
            schedule(
                f"fact-decay:{user_id}:{today.isoformat()}",
                lambda uid=user_id: decay_expired_facts_async(uid),
            )
        except Exception:
            logger.exception("[好感度] 过期事实清理调度失败")
        if last_day:
            # 补跑：处理 (last_batch_date, 昨天] 之间所有有消息的日子。
            # 边界语义（2026-09-06 修复 off-by-one）：last_batch_date 是「最后已
            # 处理日」，缺省时从最早的消息日开始（老库可能一天批处理都没跑
            # 过）；循环条件用 <= 包含昨天——连续每天聊天时 anchor 恰好等于
            # 昨天，旧的严格 < 会把唯一要处理的一天排除在外，导致 daily
            # batch（昨日好感判定/日记/约定/共同语言）永远不执行。
            try:
                # daily 门面反向依赖本模块（常量 + 入账函数），静态 import 会成环
                # （Slice 1.5b-1）。deferred 在调用那一刻按名取模块对象，与原来的
                # 函数内 import 运行期等价，只是静态依赖图里不多一条边。
                run_daily_batch = _deferred("daily").run_daily_batch

                yesterday = today - timedelta(days=1)
                if user["last_batch_date"]:
                    cur = date.fromisoformat(user["last_batch_date"]) + timedelta(days=1)
                    # P2-16：last_batch_date 分支同样受 30 天补跑上限约束——
                    # 批处理标记长期滞后（成本闸 hard/extreme 档连续 skip 不推进、
                    # 长期停摆）时，回来第一条消息不能一次性 fan-out 数月的
                    # 每日批次（每批含 LLM），且同步 while 会阻塞事件循环。
                    cur = max(cur, yesterday - timedelta(days=29))
                else:
                    with gateway.read() as conn:
                        row = conn.execute(
                            "SELECT MIN(substr(ts, 1, 10)) AS day FROM messages WHERE user_id = ?",
                            (user_id,),
                        ).fetchone()
                    earliest = row["day"] if row and row["day"] else None
                    # 补跑窗口上限 30 天：更早的历史直接放弃，避免长期离线
                    # 用户回来时后台 LLM 调用突发失控。
                    cur = (
                        max(date.fromisoformat(earliest), yesterday - timedelta(days=29))
                        if earliest else yesterday
                    )
                while cur <= yesterday:
                    if db.messages_between(user_id, cur, cur):
                        schedule(
                            f"daily:{user_id}:{cur}",
                            lambda uid=user_id, d=cur: run_daily_batch(uid, d),
                        )
                    else:
                        # 空日直接推进 batch 标记，避免下次重复扫描
                        db.set_batch_date(user_id, cur.isoformat())
                    cur += timedelta(days=1)
            except Exception:
                logger.exception("[好感度] 跨天补跑调度失败，回退只补昨天")
                try:
                    yesterday = today - timedelta(days=1)
                    if user["last_batch_date"] != yesterday.isoformat():
                        run_daily_batch = _deferred("daily").run_daily_batch

                        schedule(
                            f"daily:{user_id}:{yesterday}",
                            lambda uid=user_id, d=yesterday: run_daily_batch(uid, d),
                        )
                except Exception:
                    pass
            db.set_chat_date(user_id, today.isoformat())  # 只设 last_chat_date，batch 标记由 run_daily_batch 执行后完成
        else:
            db.set_chat_date(user_id, today.isoformat())

        # 每日首次和陪伴奖励：用 kv_store 防重复
        if not _daily_bonus_done(user_id, "first_chat"):
            _scaled(DAY_FIRST_BONUS, "每日首次聊天")
            _scaled(DAILY_COMPANION, "当日陪伴")
            _mark_daily_bonus(user_id, "first_chat")

    # ---- 即时扣分：仅「刷屏」（含每日上限检查）----
    # 刷屏是纯频率维度、语义感知不覆盖，保留在此。
    # 「辱骂」扣分已移至 pipeline 的语义兜底路径（apply_abuse_penalty），
    # 因为语义感知成功时辱骂影响已由 apply_impulse 的 affection_delta 精确表达，
    # 这里再扣一次会造成「关键词 -5 + 语义 delta」双重计分。
    if _spam_hit(user_id):
        actual = _scale_delta(SPAM_PENALTY)
        if _penalty_ok(user_id, actual):
            _scaled(SPAM_PENALTY, "刷屏")

    # ---- 恋人达成（首次）→ 触发第二次称呼确认 ----
    user = db.get_user(user_id)
    if user["affection"] >= 75 and not user["lover_confirm"]:
        db.set_lover_confirm(user_id)


def apply_abuse_penalty(user_id: str, text: str) -> bool:
    """关键词辱骂兜底扣分（供 pipeline 在语义感知降级/失败时调用）。

    拟人核心层的唯一计分约定：语义感知成功时，辱骂的好感影响已由
    apply_impulse 的 affection_delta 精确表达，pipeline 不得再调本函数；
    仅当感知降级（degraded）或完全失败（perc=None）时，才用本函数做
    关键词辱骂扣分，避免「关键词 -5 + 语义 delta」双重计分。

    返回是否实际执行了扣分。
    """
    if not check_abuse(text):
        return False

    try:
        mood = idle_decay_if_due(user_id, city=config.mood_city)
        mult = mood_bonus_multiplier(mood)
    except Exception:
        mult = 1.0

    def _scale(delta: int) -> int:
        if delta >= 0:
            return round(delta * mult)
        scaled = round(delta * (2.0 - mult))
        return min(delta, scaled)

    actual = _scale(ABUSE_PENALTY)
    if not _penalty_ok(user_id, actual):
        return False
    if actual != 0:
        db.update_affection(user_id, actual, "辱骂")
    return actual != 0


# ---- Slice 1.5b-1：把「入账 / 读数」实现反向注入给下层调用方 ----
# 这两条是本模块对外提供的 L2 判定能力，userdb（L1 门面）与 domain_trust（L05）
# 都需要它，但它们被本模块依赖，直接 import 就是导入环。改成导入期登记进
# ``hooks``：下层只 fire，不知道实现是谁，静态依赖图里也就没有那条边。
# ⚠️ 登记的是薄转发函数而不是 apply_relationship_event / dimensions_of 本身：
# 后者会在登记那一刻把引用钉死，patch("backend.core.affection.xxx") 就不再跟随。

def _promise_done_entry(user_id: str, promise_id: int) -> None:
    """userdb.mark_promise_done 的入账钩子（按 promise id 幂等）。"""
    apply_relationship_event(user_id, int(promise_id), "promise_confirmed")


def _affection_dimensions_entry(user_id: str) -> tuple[int, int]:
    """domain_trust 播种领域快照时读的当前二维读数。"""
    return dimensions_of(user_id)


register_promise_done_hook(_promise_done_entry)
register_affection_dimensions_hook(_affection_dimensions_entry)
