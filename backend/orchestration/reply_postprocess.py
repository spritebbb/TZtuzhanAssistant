# -*- coding: utf-8 -*-
"""L3 回复后处理：把模型原始输出变成「能直接发给用户的一句话」。

从 ``backend.core.pipeline`` 抽出（Phase 1 Slice 1.5a）。这一段全是**纯函数**：
输入字符串、输出字符串，不碰数据库、不碰事件、不碰网络，因此可以逐个单测。

三个职责都在这里，因为它们必须按固定顺序串起来，拆得更碎反而增加误用面：

1. **剥格式**（``_extract_reply`` / ``strip_actions``）——把「先思考后发言」里的
   思考段、括号旁白、残留标记清掉，只留台词；
2. **礼貌收敛**（``trim_farewell``）——告别场景只留一句道别，避免复读刷屏；
3. **称呼清洗**（``clean_address``）——去掉引号与尾部语气词（``daily_batch`` 也用它）；
4. **复读检测**（``_too_similar`` + ``_DUP_*``）——给生成器的「唯一一次重写预算」
   提供判据。
"""
from __future__ import annotations

import difflib
import re

from ..core.log import logger

# 重复回复检测：与最近几条菟菚回复高度相似时，重写一次（避免复读机）。
_DUP_MIN_LEN = 8      # 短于该长度的回复不判重复（避免"嗯""好"误伤）
_DUP_RATIO = 0.75     # 字符级相似度阈值
_DUP_RECENT_N = 3     # 与最近几条菟菚回复比对

# 非增量出口（例如工具循环）把已定稿正文切成小块推给前端时的粒度
_STREAM_CHUNK = 6

_INTERNAL_EXPLANATION_RE = re.compile(
    r"(?:解释|介绍|分析|展示|举例|示例|代码|正则|文档).{0,16}"
    r"(?:系统提示词|系统指令|开发者指令|tool.?call|reasoning|think标签)|"
    r"(?:系统提示词|系统指令|开发者指令|tool.?call|reasoning|think标签).{0,16}"
    r"(?:是什么|怎么|格式|结构|写法|代码|规则)",
    re.IGNORECASE,
)


def _requested_internal_explanation(text: str) -> bool:
    """用户是否明确要求讨论内部协议术语；只用于避免普通技术解释误伤。"""
    return bool(_INTERNAL_EXPLANATION_RE.search(text or ""))


def _too_similar(a: str, b: str, ratio: float = _DUP_RATIO) -> bool:
    """判断两条文本是否高度相似（去空白后字符级比较）。

    短句（< _DUP_MIN_LEN）一律不判：即使完全相同（"嗯"vs"嗯"）也不算复读，
    避免把自然的简短回应误判成重复。
    """
    a2 = re.sub(r"\s+", "", a or "")
    b2 = re.sub(r"\s+", "", b or "")
    if not a2 or not b2:
        return False
    if len(a2) < _DUP_MIN_LEN or len(b2) < _DUP_MIN_LEN:
        return False  # 太短不判，避免"嗯""好呀"之类误伤
    if a2 == b2:
        return True
    return difflib.SequenceMatcher(None, a2, b2).ratio() >= ratio


def _postprocess_reply(user_text: str, raw: str) -> str:
    """定稿出口：剥思考/旁白 → 告别收敛 → 空回复兜底。"""
    reply = strip_actions(_extract_reply(raw))
    reply = trim_farewell(user_text, reply)
    return reply if reply.strip() else "嗯……我想想怎么回你。"


async def _emit_final_reply(stream_cb, reply: str, *, mock: bool) -> None:
    """以稳定的小块形状发送已定稿正文，供非增量出口复用。"""
    if stream_cb is None or mock or not reply:
        return
    try:
        for i in range(0, len(reply), _STREAM_CHUNK):
            await stream_cb(reply[i:i + _STREAM_CHUNK])
    except Exception:
        logger.debug("[orchestration] 流式回调失败（客户端可能已断开），本轮正文不受影响")


# 称呼意图检测：判断「这句是否在设置称呼」（正则精确匹配，避免无关句误触）
# 注意：只用完整意图短语，不用裸「叫我」「你叫我」「喊我」——它们会误配「叫我去吃饭」等无关句。
ADDRESS_RE = re.compile(
    r"(?:你可以叫我|可以叫我|以后叫我|以后就叫我|以后都叫我|叫我一声|称呼我)[:：]?\s*"
    r"[「『\"'“”《〈]*([^吧呀嘛啊呢哦啦呗哈咯～~。，,、!！?？…\s]{1,8})"
)
# 称呼候选词黑名单：含这些词的不是真正要设置的称呼
_ADDRESS_BLACKLIST = ("帮", "给", "去", "来", "拿", "做", "让", "是", "有", "要", "走", "放", "买", "吃", "喝")
_TRAIL_CHARS = "吧呀嘛啊呢哦啦呗哈咯～~。，,、!！?？…"


def clean_address(name: str) -> str:
    """清理称呼：去掉引号包裹与尾部语气词，如「以实玛利吧」→「以实玛利」。"""
    name = name.strip(" \t「」『』\"'“”《〈》〉")
    return name.rstrip(_TRAIL_CHARS)


def _extract_reply(text: str) -> str:
    """从「先思考后发言」的输出里提取回复正文；无标记则裁剪掉思考段。

    LLM 输出可能用不同的括号/标注来分隔思考与实际发言：
      【思考】…【回复】…      〔思考〕…〔回复〕…      思考:…回复:…
    规则：
    - 显式括号回复标记（【回复】/〔回复〕/[回复]）：取**最后一个**标记后的内容
      （兼容多段【回复】输出，前面的回复块不重复保留）
    - 裸「回复：」只认**行首**（避免命中正文里的「回复：」字样）
    - 找不到回复段则把「思考」段裁掉，只留最终要发的部分；
      裸「思考：」同样只认行首，正文中间的「思考：」不处理。
    """
    # ① 显式括号回复标记：取最后一个标记后的全部内容
    for pat in (r"【回复】", r"〔回复〕", r"\[回复\]"):
        ends = [m.end() for m in re.finditer(pat, text)]
        if ends:
            return text[ends[-1]:].strip()
    # ② 裸「回复：/回复:」锚定行首：取最后一个匹配行之后的内容（正文可能跨行）
    lines = text.splitlines()
    for i in range(len(lines) - 1, -1, -1):
        m = re.match(r"^\s*(?:回复|reply)[：:]\s*(.*)$", lines[i], re.I)
        if m:
            body = m.group(1).strip()
            rest = "\n".join(lines[i + 1:]).strip()
            return (body + "\n" + rest).strip() if rest else body
    # ③ 思考段：括号标记任意位置；裸「思考：」仅行首，取其后正文
    thought_pat = re.compile(
        r"(?:【思考】|〔思考〕|^[ \t]*思考[：:])\s*[^\n]*(?:\n(?P<body>[\s\S]*))?",
        re.M,
    )
    m = thought_pat.search(text)
    if m:
        body = (m.group("body") or "").strip()
        if body:
            return body
        # 思考段后无正文（整句都是思考）→ 保守返回空，由调用方兜底
        return ""
    # 无思考标注 → 整段当回复
    return text.strip()


# 只匹配「整行都是括号旁白」的行（行内仅含圆括号/空白），正文内的合法括号保留。
# 避免误删正文中正常出现的（），例如「我昨天去了（公园）」不应变成「我昨天去了」。
_PARA_LINE_RE = re.compile(r"^\s*(?:（[^）]*）|\([^)]*\))\s*$", re.M)


def strip_actions(text: str) -> str:
    """移除模型输出里的括号旁白（动作/语气/屏幕提示），只留台词。

    覆盖全角（）/半角()/六角〔〕；全角方头【】作为残留思考标记也一并清理。
    圆括号旁白只删「独立成行」的（整行仅括号），正文中的合法（）保留。
    裸「思考：/回复：」只认行首，正文中间的措辞不受影响。
    """
    # ① 有显式回复标记（括号或行首「回复：」）：丢弃思考，保留最后一段回复
    for pat in (r"【回复】", r"〔回复〕", r"\[回复\]"):
        ends = [m.end() for m in re.finditer(pat, text)]
        if ends:
            text = text[ends[-1]:]
            break
    else:
        lines = text.splitlines()
        for i in range(len(lines) - 1, -1, -1):
            m = re.match(r"^\s*(?:回复|reply)[：:]\s*(.*)$", lines[i], re.I)
            if m:
                body = m.group(1).strip()
                rest = "\n".join(lines[i + 1:]).strip()
                text = body + ("\n" + rest if rest else "")
                break
    # ② 剥思考段：括号标记任意位置；裸「思考：」仅行首
    text = re.sub(r"(?m)^[ \t]*(?:【思考】|〔思考〕|思考[：:])[^\n]*\n?", "", text)
    text = re.sub(r"【[^】]*】", "", text)     # 全角方头（思考/标注残留）
    text = re.sub(r"〔[^〕]*〕", "", text)     # 六角旁白/思考残留
    # 圆括号旁白：只删独立成行的，正文内的合法括号保留
    text = _PARA_LINE_RE.sub("", text)
    return text.strip()


# 告别场景：用户说了这些，菟菚只需一句简短道别，不复读、不刷屏
# 注意：不用裸「睡了」（会误伤「睡不着/睡了吗/还没睡」），只用明确的道别短语
_FAREWELL_RE = re.compile(r"(晚安|再见|拜拜|明天见|睡啦|先睡了|我睡了|我去睡了|睡了睡了|睡觉了|该睡了|告辞|886)")
_FAREWELL_REPLY = {
    "晚安": "晚安🌙",
    "再见": "再见呀",
    "拜拜": "拜拜",
    "明天见": "明天见",
}


def trim_farewell(user_text: str, reply: str) -> str:
    """告别语境兜底：若用户消息是道别词，把回复精简成一句道别，避免刷屏/复读。"""
    m = _FAREWELL_RE.search(user_text)
    if not m:
        return reply
    word = m.group(1)
    # 若回复已经是一句简明道别（不长、无追问），保留
    lines = [l for l in reply.splitlines() if l.strip() and not l.startswith("【")]
    compact = " ".join(lines).strip()
    # 道别答复：来自词表，或回复很短含道别词
    if compact in _FAREWELL_REPLY.values():
        return compact
    if compact and len(compact) <= 8 and any(k in compact for k in ("晚安", "再见", "拜拜", "明天见", "睡")):
        # 已经是简短道别，保留原样
        return compact
    # 否则收敛成一句道别（避免复读对方的词 + 多条刷屏）
    return _FAREWELL_REPLY.get(word, f"{word}")


__all__ = [
    "_DUP_MIN_LEN",
    "_DUP_RATIO",
    "_DUP_RECENT_N",
    "_STREAM_CHUNK",
    "ADDRESS_RE",
    "_ADDRESS_BLACKLIST",
    "clean_address",
    "_extract_reply",
    "strip_actions",
    "trim_farewell",
    "_too_similar",
    "_postprocess_reply",
    "_emit_final_reply",
    "_requested_internal_explanation",
]
