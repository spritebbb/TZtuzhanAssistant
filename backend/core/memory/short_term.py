"""短期上下文：最近的对话，按 **token 预算** 裁剪（不再按固定条数）。

原实现是「固定取最近 30 条」。30 条可以全是「嗯」「在吗」这种一句一字的问候，
也可以是 30 段长倾诉——前者浪费窗口，后者直接把预算撑爆。
所以改成：先取一批候选，再从最新往回累加，超预算就停。

接口不变（返回 [{"role", "content"}]，按时间升序），调用方无需改动。
"""
from ..userdb import db

# 预算：与 tzmemory 的 short_term_max_tokens 取同一个量级。
# 故意留得比典型上下文预算小——这里只是「最近几轮」，长程靠压缩摘要与召回。
_SHORT_TERM_MAX_TOKENS = 3000
# 硬上限：防止「嗯」「好」这类极短消息把条数顶到几百条。
_SHORT_TERM_MAX_MESSAGES = 80
# 每条消息的角色标记与分隔符开销（粗估）
_PER_MESSAGE_OVERHEAD = 8


def _estimate_tokens(text: str) -> int:
    """与 context_registry._estimate_tokens 同口径：按字符数估。

    中文里 1 字≈1 token 是够用的近似；这里只要能比较长短，不需要精确值。
    """
    return len(text)


def short_term_messages(user_id: str) -> list[dict]:
    """最近若干轮对话，按 token 预算从最新往回取。"""
    rows = db.recent_messages(user_id, _SHORT_TERM_MAX_MESSAGES)
    kept: list[dict] = []
    used = 0
    for r in reversed(rows):  # recent_messages 是升序，倒着走 = 从最新往回
        cost = _estimate_tokens(r["content"]) + _PER_MESSAGE_OVERHEAD
        # `kept and` 保证至少留一条：单条就超预算时也不能返回空
        if kept and used + cost > _SHORT_TERM_MAX_TOKENS:
            break
        kept.append({"role": r["role"], "content": r["content"]})
        used += cost
    kept.reverse()  # 恢复成时间升序
    return kept
