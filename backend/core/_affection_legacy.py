# -*- coding: utf-8 -*-
"""好感度 legacy 垫片：文本判定规则 + 旧分值常量 + 两条薄转发。

Slice A（状态机重塑）把 ``backend/core/affection.py`` 收窄成纯二维关系门面，
历史包袱全部搬到这里：

- **旧分值常量**：``HOBBY_BONUS`` 等每日总结/互动奖励的老数值，现在只作为
  ``db.update_affection`` 的 legacy 留痕金额（不改变 trust/intimacy），但
  ``tests/test_daily_batch_orchestration.py`` 逐值断言，数值不得改动；
- **文本判定函数**：``check_abuse`` / ``check_bad_address`` / ``check_care`` …
  调用方仍是 ``perception`` / ``turn_effects`` / ``turn_prompt`` /
  ``post_turn_committer`` / ``daily_batch``，签名与语义原样保留；
- **两条薄垫片**：``try_daily_bonus``（kv 每日去重 + legacy 留痕）与
  ``apply_abuse_penalty``（关键词辱骂兜底）。

⚠️ 本模块**不得**导入 ``mood``：心情倍率缩放（``mood_bonus_multiplier`` /
``idle_decay_if_due``）与单日扣分上限一起随 Slice A 下线。

⚠️ 辱骂检测不再做「脏字根 × 尾缀」的运行时笛卡尔积展开（``_ABUSE_ROOTS`` /
``_expand_abuse_words`` / ``_abuse_set`` 那套）：展开表会扫到大量正常口语，且进程启动
即建几千条字符串。现在只留人工维护的高频词 + 英文/拼音缩写短元组，口径与旧实现对齐。
"""
import re
from datetime import date

from .userdb import db, kv_get, kv_set

# ---- 分值常量（legacy 留痕金额；数值被测试逐值断言，勿改）----
HOBBY_BONUS, RESPECT_BONUS = 1, 1      # 聊自己的爱好 / 尊重菟菚的喜好（每日总结判定）
DISMISS_PENALTY = -3                   # 轻视、不重视（每日总结判定）
CARE_BONUS = 1                         # 用户关心菟菚（每日上限 1 次）
DEEP_CHAT_BONUS = 2                    # 当天有深度/走心对话（每日总结判定）
NICKNAME_BONUS, MEMORY_REFERENCE_BONUS = 1, 1   # 用菟菚的称呼 / 提到共同经历
APOLOGY_BONUS, SHARING_BONUS, COMPLIMENT_BONUS = 2, 1, 1   # 道歉 / 分享心事 / 夸菟菚
BAD_ADDRESS_PENALTY, EARLY_CONFESSION_PENALTY = -2, -1     # 不当称呼 / 过早表白
ABUSE_PENALTY = -5                     # 辱骂（严重）

# ---- 辱骂词库（人工维护，不做字根展开）----
ABUSE_WORDS = (
    "傻逼", "煞笔", "沙比", "傻叉", "沙雕", "二逼", "废物", "去死", "贱人", "畜生", "脑残",
    "智障", "滚蛋", "草泥马", "狗东西", "狗逼", "龟儿子", "尼玛", "他妈", "妈的", "垃圾",
)
# 英文/拼音缩写：走词界匹配，避免「asb」「sbxi」这类子串误伤。
_ABUSE_ASCII_WORDS = ("sb", "cnm", "nmsl", "tmd", "fuck", "shit", "bitch", "shabi", "nima",
                      "wocao", "2b")
# 辱骂词指向「别人」时的对象词：与辱骂词同现即视为在骂别人（「傻逼领导」）。
# 不放单字「他/她/它/这/那」——太常见，会误伤「他妈的」这类真粗口。
_ABUSE_OTHER_TARGET = (
    "领导", "老板", "老师", "同事", "同学", "他们", "她们", "主任", "经理", "主管", "组长",
    "班长", "这货", "那货", "这家伙", "学校", "公司", "单位", "客户", "甲方", "客服", "boss",
    "leader", "sb领导", "sb同事",
)
# 易误伤词 → 出现这些上下文时不算辱骂（「垃圾分类」不是骂人）。
_ABUSE_WORDS_NEED_CONTEXT = {
    "垃圾": ("垃圾分类", "垃圾处理", "垃圾回收", "垃圾袋", "垃圾堆"),
    "妈的": ("他妈", "你妈"),
}


def check_abuse(text: str) -> bool:
    """判断文本是否为对菟菚的辱骂（含「骂别人」排除）。"""
    lowered = text.lower()
    if any(t in lowered for t in _ABUSE_OTHER_TARGET):
        return False
    for w in ABUSE_WORDS:
        if w in lowered and not any(b in lowered for b in _ABUSE_WORDS_NEED_CONTEXT.get(w, ())):
            return True
    for w in _ABUSE_ASCII_WORDS:
        if re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", lowered):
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
    "你还好吗", "你没事吧", "累不累", "辛苦了", "你也要休息", "你也要注意", "你冷不冷",
    "你热不热", "你饿不饿", "照顾好自己", "你也要好好的", "别太累", "别熬夜", "你也要睡",
    "别勉强", "你开心吗", "你心情好吗", "怎么了", "你没事", "担心你", "想你", "想你了",
]

# 用户道歉/求原谅（修复关系）
APOLOGY_WORDS = [
    "对不起", "抱歉", "是我的错", "我错了", "原谅我", "别生气", "我不好", "是我不好",
    "向你道歉", "对不起啦", "别不理我", "我知道错了", "我再也不了", "我反省", "我不该",
    "下次不会了", "别生我的气",
]

# 用户主动分享心事/烦恼/秘密（走心互动）
SHARING_WORDS = [
    "跟你说个事", "告诉你一个秘密", "告诉你个秘密", "跟你讲讲", "我最近有点烦", "我心里难受",
    "悄悄告诉你", "想跟你说说", "跟你倾诉", "跟你说心里话", "跟你讲个事", "跟你说说心里话",
    "跟你说点心里话", "跟你说件", "跟你聊聊最近",
]

# 用户夸菟菚
COMPLIMENT_WORDS = [
    "你好可爱", "你好温柔", "你真棒", "你好漂亮", "你真贴心", "喜欢你这样", "你真好",
    "你最好了", "你好懂我", "你太会了", "被你暖到", "你治愈", "你好乖", "你好香", "你好会说话",
]


def check_bad_address(name: str) -> bool:
    """判断是否为不合适的称呼（侮辱类 / 失当亲属称谓）。"""
    return any(w in name for w in BAD_ADDRESS_WORDS)


def check_early_confession(text: str) -> bool:
    """判断是否为过早的表白/求婚；排除「我不喜欢你」这类否定式。"""
    if not any(w in text for w in EARLY_CONFESSION_WORDS):
        return False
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


# ---- 薄垫片：legacy 留痕（只写 affection_log，不改 trust/intimacy）----

def try_daily_bonus(user_id: str, bonus_key: str, delta: int, reason: str) -> bool:
    """尝试给一次每日上限奖励（kv 当日去重）；当天已给过则跳过，返回是否执行。"""
    key = f"bonus:{date.today().isoformat()}:{bonus_key}"
    if kv_get(user_id, key) is not None:
        return False
    db.update_affection(user_id, delta, reason)
    kv_set(user_id, key, "1")
    return True


def apply_abuse_penalty(user_id: str, text: str) -> bool:
    """关键词辱骂兜底：命中即写一条 legacy 留痕并返回 True。

    供 pipeline 在语义感知降级/失败时调用（语义成功时辱骂影响已由 ``apply_impulse``
    的 affection_delta 表达，再扣就是双计分）。心情倍率与单日扣分上限已随 Slice A
    下线，不再读 mood。
    """
    if not check_abuse(text):
        return False
    db.update_affection(user_id, ABUSE_PENALTY, "辱骂")
    return True
