# -*- coding: utf-8 -*-
"""目录插件包：共同梗、小约定 & 冲突磨合记忆（``plugins/shared_lore/``）。

一句话：**把「只属于你们俩的东西」从对话里沉淀下来，只在真的用得上的那一轮悄悄递回去。**

三类沉淀（``kind``）：

- ``lore``：共同梗 / 专属暗号 / 专属称呼；
- ``agreement``：小约定（说好了以后怎么样）；
- ``repair``：磨合避雷（不喜欢什么、别再怎么样）。

三类共用一份列表、用 ``kind`` 区分——不为每类开一张表，也不给每类写一套增删改。

四条设计取舍（每条都对应一处「不做就会悄悄错」的地方）
------------------------------------------------------
1. **只借 ``ctx.storage``，不碰核心表**：全部条目落在插件私有 kv 的 ``entries``
   键（落地键 ``plugin:shared_lore:entries``，按 ``user_id`` 隔离）。不新增核心表，
   也不写 Memory 2.0 的事实表——共同梗不是「关于对方的一条事实」，它属于关系
   的语气；插件被禁用后核心库里不该留它的残渣。
2. **沉淀靠确定性规则，不靠模型**：``on_after_turn`` 只在**已落库**的轮次摘要上
   跑一组固定线索词（「说好了」/「别再」/「这个梗」…），零 LLM、零出网、零阻塞。
   命中后记的是**用户那句话本身**（截到 120 字），不是模型的转述——宁可漏记，
   不许编造。把「判断这是不是约定」交给模型，一句话能变成三条互相矛盾的记忆。
3. **注入必须零成本**：``SharedLoreContextProvider.provide`` 在**零命中**时返回
   ``None``，L3 装配层因此不追加任何 system 消息。只有当这一轮真的提到了某条
   触发词/标题时，才把那一条递回去，且单轮最多 ``inject_limit`` 条。默认态下
   这个插件对 prompt 的贡献恰好是零。
4. **配置实时读**：``enabled`` / ``auto_extract`` / ``max_entries`` / ``inject_limit``
   每次现读 ``ctx.config``（读坏回落默认值），管理面板改完立刻生效、不必重载
   插件，也不会因为一份坏配置把提取/注入路径整个打崩。

时间统一走 :func:`_now`（而不是各处直接 ``datetime.now()``）：条目的 ``created_at`` /
``updated_at``、同标题去重时的刷新、超限淘汰的排序全挂在同一个时钟上，单测把它
换掉就能确定性地跨日期断言。
"""
from __future__ import annotations

import re
import threading
from datetime import datetime
from typing import Any
from uuid import uuid4

from backend.core.current_user import current_message_id, current_user_id
from backend.core.log import logger
from backend.foundation.events import FactMutated, UserResetRequested
from backend.storage.runtime import DatabaseLockedError
from backend.tools.base import ToolRegistry, tool_failure

_STORAGE_LOCK = threading.RLock()

# --------------------------------------------------------------------------- #
# 常量
# --------------------------------------------------------------------------- #

#: 插件私有 kv 里的键名（落地键 = ``plugin:shared_lore:entries``）。
_ENTRIES_KEY = "entries"

#: 本插件对外提供的服务名（与 ``manifest.provides`` 必须一致）。
_SERVICE_NAME = "shared_lore"

#: 三类沉淀（合法取值清单，也是面板/提示里的展示顺序）。
_KIND_ORDER: tuple[str, ...] = ("lore", "agreement", "repair")

#: 轮后提取的判定顺序：约定 → 避雷 → 梗。
#:
#: 与 :data:`_KIND_ORDER` 分开，是因为这两个顺序解决的不是同一件事：展示要稳定
#: 的枚举序，而提取要「同一句里先记更硬的那一类」——「说好了以后别再提那事」
#: 里，用户真正在意的是那条避雷，不是那个梗。
_DETECT_ORDER: tuple[str, ...] = ("agreement", "repair", "lore")

#: kind → 中文标签（面板、注入提示、工具回执共用这一份，避免三处措辞不一致）。
_KIND_LABEL: dict[str, str] = {
    "lore": "共同梗",
    "agreement": "小约定",
    "repair": "磨合避雷",
}

#: 报错文案里的合法取值提示。
_KIND_HINT = "lore（共同梗）/ agreement（小约定）/ repair（磨合避雷）"

#: 字段长度上限（超出截断而不是报错——沉淀是「记住」，不是「校验表单」）。
_TITLE_MAX = 40
_CONTENT_MAX = 200
_TRIGGER_MAX = 24
_TRIGGERS_MAX = 6
#: ``on_after_turn`` 里用户句摘要的长度上限（实现清单要求 ≤120）。
_SUMMARY_MAX = 120

#: 配置默认值（``ctx.config`` 不可用 / 读坏时的兜底）。
_DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "auto_extract": True,
    "max_entries": 60,
    "inject_limit": 3,
}

#: 数值型配置的硬边界（与 manifest 的 min/max 对齐，防止磁盘旧值把上限撑爆）。
_MAX_ENTRIES_BOUNDS = (10, 200)
_INJECT_LIMIT_BOUNDS = (1, 8)

#: 三类线索词：确定性规则，顺序即优先级（同一句命中多个 cue 时按声明顺序取）。
_AGREEMENT_CUES: tuple[str, ...] = (
    "以后都", "我们约定", "说好了", "下次记得", "拉钩", "就这么定了",
)
_REPAIR_CUES: tuple[str, ...] = (
    "别再", "下次别", "这样我会难受", "我不喜欢", "以后不这样",
)
_LORE_CUES: tuple[str, ...] = (
    "这个梗", "专属暗号", "就叫你", "我们的暗号",
)

#: kind → 线索词表（``_detect`` 按 :data:`_DETECT_ORDER` 遍历这张表）。
_CUES: dict[str, tuple[str, ...]] = {
    "agreement": _AGREEMENT_CUES,
    "repair": _REPAIR_CUES,
    "lore": _LORE_CUES,
}

#: 关键词提取用的 CJK 连续段（不含 ASCII：英文词交给分隔符切分就够了）。
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")

#: 触发词里要剔除的高频虚词/代词字：含它们的二元组几乎不可能成为「唤起词」，
#: 留着只会让后续匹配大面积误命中（「我们」会命中一切带「我们」的句子）。
_STOP_CHARS = frozenset(
    "的了着过们这那个不是有在和跟把被给让就都也还又才再"
    "我你他她它吧呢啊吗呀哦嗯很太没要会能下上想去来对说做好别刚"
)

#: triggers 字符串的切分符：中英文逗号、顿号、分号、空白。
_TRIGGER_SPLIT_RE = re.compile(r"[,，、;；\s]+")

#: 注入提示的开头一句（只说用法，不出现 kind / id / 分数这类内部字段名）。
_PROVIDER_HEADER = "你们之间有些只属于彼此的小默契，这一轮自然用得上就带上（别生硬复述，也不必解释来源）："

#: 模块级上下文（``register`` 时注入；工具、钩子、provider 共用同一份）。
_CTX = None


# --------------------------------------------------------------------------- #
# 小工具
# --------------------------------------------------------------------------- #


def _now() -> datetime:
    """当前时间（单测替换这一个函数即可控制 ``created_at`` / 淘汰顺序）。"""
    return datetime.now()


def _bounded_int(raw: object, default: int, low: int, high: int) -> int:
    """取整型配置并夹到 ``[low, high]``；写坏/布尔/非数字一律回落默认值。"""
    if isinstance(raw, bool):
        return default
    try:
        value = int(float(raw))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(low, min(high, value))


def _cfg(ctx) -> dict:
    """本插件的配置快照（实时读盘；读坏 / 无 ctx 一律回落默认值）。

    四个键逐个做类型校验而不是整份采信：一份坏配置只该让**那一项**回落默认，
    不该让另外三项跟着一起失效。
    """
    values = dict(_DEFAULTS)
    if ctx is None:
        return values
    try:
        raw = ctx.config.all()
    except Exception:
        logger.debug("[共同梗] 配置读取失败（按默认值继续）")
        return values
    if not isinstance(raw, dict):
        return values
    if isinstance(raw.get("enabled"), bool):
        values["enabled"] = raw["enabled"]
    if isinstance(raw.get("auto_extract"), bool):
        values["auto_extract"] = raw["auto_extract"]
    values["max_entries"] = _bounded_int(
        raw.get("max_entries"), _DEFAULTS["max_entries"], *_MAX_ENTRIES_BOUNDS)
    values["inject_limit"] = _bounded_int(
        raw.get("inject_limit"), _DEFAULTS["inject_limit"], *_INJECT_LIMIT_BOUNDS)
    return values


def _clip(value: object, limit: int) -> str:
    """转成去首尾空白的字符串并截到 ``limit`` 字符（``None`` → 空串）。"""
    if value is None:
        return ""
    text = value if isinstance(value, str) else str(value)
    text = text.strip()
    return text if len(text) <= limit else text[:limit]


def _norm_triggers(raw: object) -> list[str]:
    """把 triggers 归一成去重、小写、最多 ``_TRIGGERS_MAX`` 个的字符串列表。

    接受两种形态（模型两种都会写）：

    - 字符串：``"草莓, 牛奶、纯牛奶"``（逗号 / 顿号 / 分号 / 空格分隔）；
    - 列表：``["草莓", "牛奶"]``。

    存小写是因为匹配侧一律拿 ``text.lower()`` 做子串比较——存原文会让
    「Trigger 命中但大小写不同」这种最普通的情况悄悄漏掉。
    """
    if isinstance(raw, str):
        candidates: list[str] = _TRIGGER_SPLIT_RE.split(raw)
    elif isinstance(raw, (list, tuple)):
        candidates = [item for item in raw if isinstance(item, str)]
    else:
        return []
    out: list[str] = []
    for item in candidates:
        token = _clip(item, _TRIGGER_MAX).lower()
        if token and token not in out:
            out.append(token)
        if len(out) >= _TRIGGERS_MAX:
            break
    return out


def _keywords(text: str) -> list[str]:
    """从一句话里抽确定性的中文二元组关键词（无 LLM、无词典，纯字窗口）。

    只做一件事：把连续汉字切成相邻两字窗口，丢掉含虚词/代词的窗口，按出现顺序
    去重后取前几个。它显然不是「最好的关键词」，但**可解释、可复现、零依赖**——
    共同梗的触发词本来就该来自用户自己说过的字，而不是模型猜的词。
    """
    out: list[str] = []
    seen: set[str] = set()
    for run in _CJK_RUN_RE.findall(str(text or "")):
        for index in range(len(run) - 1):
            token = run[index:index + 2]
            if token in seen or any(ch in _STOP_CHARS for ch in token):
                continue
            seen.add(token)
            out.append(token)
            if len(out) >= 5:
                return out
    return out


# --------------------------------------------------------------------------- #
# 条目的读写与归一
# --------------------------------------------------------------------------- #


def _normalize_entry(raw: object) -> dict | None:
    """把一条磁盘上的记录归一成标准形状；不合法返回 ``None``（丢弃而不是抛错）。

    存储层是插件私有 kv，历史数据/人工写入都可能出现畸形条目——一条坏数据不该
    让面板、provider、工具三处一起失效，所以这里「读时净化」。
    """
    if not isinstance(raw, dict):
        return None
    kind = str(raw.get("kind") or "").strip().lower()
    if kind not in _KIND_ORDER:
        return None
    title = _clip(raw.get("title"), _TITLE_MAX)
    content = _clip(raw.get("content"), _CONTENT_MAX)
    if not title or not content:
        return None
    entry_id = str(raw.get("id") or "").strip() or uuid4().hex[:8]
    created = str(raw.get("created_at") or "").strip()
    updated = str(raw.get("updated_at") or "").strip() or created
    return {
        "id": entry_id,
        "kind": kind,
        "title": title,
        "content": content,
        "triggers": _norm_triggers(raw.get("triggers")),
        "created_at": created,
        "source_message_id": raw.get("source_message_id"),
        "manual": raw.get("manual") is True,
        "needs_review": raw.get("needs_review") is True,
        "updated_at": updated,
    }


def _load_entries(ctx, user_id: str, *, strict: bool = False) -> list[dict]:
    """读该用户的全部条目（坏条目净化丢弃；strict=True 时读失败抛错防覆盖）。"""
    if ctx is None or not user_id:
        return []
    try:
        raw = ctx.storage.get(user_id, _ENTRIES_KEY, [])
    except DatabaseLockedError:
        raise
    except Exception:
        if strict:
            raise
        logger.debug("[共同梗] 条目读取失败（按空集合继续）")
        return []
    if not isinstance(raw, list):
        return []
    entries: list[dict] = []
    for item in raw:
        entry = _normalize_entry(item)
        if entry is not None:
            entries.append(entry)
    return entries


def _save_entries(ctx, user_id: str, entries: list[dict]) -> None:
    """写回整份条目列表（kv 是「一份列表」而不是「一条记录」，故整体覆盖）。"""
    if ctx is None:
        raise RuntimeError("插件上下文未就绪")
    ctx.storage.set(user_id, _ENTRIES_KEY, list(entries))


def _evict(entries: list[dict], limit: int) -> list[dict]:
    """超出 ``limit`` 时按 ``updated_at`` 淘汰最旧条目（保留其余条目的相对顺序）。

    用「逐条弹出最小值」而不是整表排序：排序会把用户的记录顺序也一起打乱，
    而顺序本身是「记录时间线」的一部分，面板与调试都还在用它。
    """
    while len(entries) > limit:
        oldest = min(
            range(len(entries)),
            key=lambda i: (str(entries[i].get("updated_at") or ""), i),
        )
        entries.pop(oldest)
    return entries


def _record_entry(ctx, user_id: str, kind: str, title: str, content: str,
                  triggers: object = None, *, source_message_id: int | None = None,
                  automatic: bool = False) -> tuple[dict | None, str]:
    """新增或更新一条沉淀，返回 ``(entry, "")`` 或 ``(None, 失败原因)``。

    去重键是 ``(kind, 标题小写)``：同一类、同一标题视为**更新**——保留原 ``id``
    与 ``created_at``，只刷新 ``content`` / ``triggers`` / ``updated_at``。这样
    「草莓牛奶」被澄清两次之后，记忆里仍然只有一条，而不是两条互相打架的。
    """
    if ctx is None:
        return None, "插件上下文未就绪（请重载插件或重启后端）"
    user_id = str(user_id or "").strip()
    if not user_id:
        return None, "缺少用户身份，无法记录"
    kind = str(kind or "").strip().lower()
    if kind not in _KIND_ORDER:
        return None, f"kind 不支持: {kind or '(空)'}，可选 {_KIND_HINT}"
    title = _clip(title, _TITLE_MAX)
    content = _clip(content, _CONTENT_MAX)
    if not title:
        return None, "title 不能为空（一句话概括这条梗/约定/避雷点）"
    if not content:
        return None, "content 不能为空（写清具体是什么）"

    with _STORAGE_LOCK, ctx.storage.edit(user_id, source_message_id=source_message_id) as live:
        if not live:
            return None, "消息已撤销"
        entries = _load_entries(ctx, user_id, strict=True)
        now_iso = _now().isoformat(timespec="seconds")
        fresh_triggers = _norm_triggers(triggers)
        machine_title = title.lower()

        target: dict | None = None
        for entry in entries:
            if entry["kind"] == kind and str(entry.get("title") or "").strip().lower() == machine_title:
                target = entry
                break

        if target is not None:
            if automatic and (target.get("manual") or target.get("needs_review")):
                return None, "保留已有的手写或待确认条目"
            target["content"] = content
            if fresh_triggers:  # 没给新触发词就保留旧的：更新内容不该顺手清空唤起条件
                target["triggers"] = fresh_triggers
            target["updated_at"] = now_iso
            entry = target
        else:
            entry = {
                "id": uuid4().hex[:8],
                "kind": kind,
                "title": title,
                "content": content,
                "triggers": fresh_triggers,
                "created_at": now_iso,
                "updated_at": now_iso,
            }
            entries.append(entry)

        entry["source_message_id"] = source_message_id
        entry["manual"] = not automatic
        entry["needs_review"] = False
        _evict(entries, _cfg(ctx)["max_entries"])
        _save_entries(ctx, user_id, entries)
        return entry, ""


def _forget_entry(ctx, user_id: str, entry_id: str = "",
                  title: str = "") -> tuple[dict | None, str]:
    """按 ``id`` 或精确标题删除一条，返回 ``(被删条目, "")`` 或 ``(None, 原因)``。

    先按 id、再按精确标题：模型手里常常只有标题（它记不住 8 位 id），而用户
    嘴里说的是标题——两条路都留着，任何一条空着都不算错。
    """
    if ctx is None:
        return None, "插件上下文未就绪（请重载插件或重启后端）"
    user_id = str(user_id or "").strip()
    if not user_id:
        return None, "缺少用户身份，无法删除"
    entry_id = str(entry_id or "").strip()
    title = str(title or "").strip()
    if not entry_id and not title:
        return None, "请至少给出 entry_id 或 title"
    with _STORAGE_LOCK, ctx.storage.edit(user_id):
        entries = _load_entries(ctx, user_id, strict=True)
        if not entries:
            return None, "还没有任何沉淀条目"

        index: int | None = None
        if entry_id:
            for position, entry in enumerate(entries):
                if entry["id"] == entry_id:
                    index = position
                    break
        if index is None and title:
            needle = title.lower()
            for position, entry in enumerate(entries):
                if str(entry.get("title") or "").strip().lower() == needle:
                    index = position
                    break
        if index is None:
            return None, "没有找到匹配的条目（可用 entry_id 或完整标题）"
        removed = entries.pop(index)
        _save_entries(ctx, user_id, entries)
        return removed, ""


def _match_entries(entries: list[dict], text: str, limit: int) -> list[dict]:
    """按「命中数 → 最近更新时间」排序取出前 ``limit`` 条（零命中返回空列表）。

    命中定义（实现清单原文）：``text.lower()`` 里出现该条目的任一 trigger 或
    title 子串。一条条目命中几个 trigger 就算几分，分数相同时最近更新的优先——
    同一句话里「她刚澄清过的那条」比三个月前的更该被想起来。
    """
    needle = str(text or "").strip().lower()
    if not needle or not entries:
        return []
    scored: list[tuple[int, dict]] = []
    for entry in entries:
        if entry.get("needs_review"):
            continue
        score = 0
        for trigger in entry.get("triggers") or []:
            if trigger and trigger in needle:
                score += 1
        title = str(entry.get("title") or "").strip().lower()
        if title and title in needle:
            score += 1
        if score > 0:
            scored.append((score, entry))
    if not scored:
        return []
    # 两趟稳定排序：先按更新时间倒序，再按分数倒序（同分保留时间序）。
    scored.sort(key=lambda pair: str(pair[1].get("updated_at") or ""), reverse=True)
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [entry for _score, entry in scored[:max(1, int(limit))]]


# --------------------------------------------------------------------------- #
# 确定性规则提取（on_after_turn 用；零 LLM、零出网）
# --------------------------------------------------------------------------- #


def _summary_text(text: str) -> str:
    """把用户那句话压成单行摘要（≤ :data:`_SUMMARY_MAX` 字）。"""
    clean = " ".join(str(text or "").split())
    return clean[:_SUMMARY_MAX]


_SELF_APOLOGY_CUES: tuple[str, ...] = ("是我不好", "对不起", "抱歉", "我的错")
_STRONG_REPAIR_CUES: tuple[str, ...] = ("别再", "下次别", "这样我会难受", "我不喜欢")


def _detect(text: str) -> list[tuple[str, list[str]]]:
    """识别这句话里命中的沉淀类型，返回 ``[(kind, 命中的线索词…), …]``。

    按 :data:`_DETECT_ORDER` 固定顺序遍历，**同一句可以命中多类**（「说好了以后都
    叫我阿菟」既是约定也是称呼梗），每类各记一条比强行二选一更不容易丢信息。
    一类都没命中返回空列表——这是绝大多数轮次的路径，必须足够便宜。
    """
    haystack = str(text or "")
    hits: list[tuple[str, list[str]]] = []
    for kind in _DETECT_ORDER:
        cues = [cue for cue in _CUES.get(kind, ()) if cue and cue in haystack]
        if kind == "repair" and cues:
            # 自责/道歉句若没有明确指向性边界线索，不当作对方踩雷禁忌沉淀。
            if any(apology in haystack for apology in _SELF_APOLOGY_CUES) and not any(
                strong in haystack for strong in _STRONG_REPAIR_CUES
            ):
                continue
        if cues:
            hits.append((kind, cues))
    return hits


def _handle_turn(summary) -> None:
    """一轮**提交完成之后**做确定性提取（不调 LLM、不出网、不阻塞主回复）。

    四道闸门按代价从低到高排：配置关 → mock 轮 → 无 user_id → 无线索命中。
    ``mock`` 轮（没有模型的降级回复）一律跳过：那一刻用户并没有真的在和她约定
    什么，把它写进关系记忆等于给记忆造假。

    任何异常都在这里吞掉并记日志——钩子是旁路，绝不允许因为「记不住」而影响
    已经发生的这一轮对话。
    """
    ctx = _CTX
    if ctx is None:
        return
    try:
        values = _cfg(ctx)
        if not values["enabled"] or not values["auto_extract"]:
            return
        if bool(getattr(summary, "mock", False)):
            return
        user_id = str(getattr(summary, "user_id", "") or "")
        if not user_id:
            return
        detected = _detect(str(getattr(summary, "text", "") or ""))
        if not detected:
            return
        summary_text = _summary_text(str(getattr(summary, "text", "") or ""))
        if not summary_text:
            return
        turn_id = str(getattr(summary, "turn_id", ""))
        mid = int(turn_id) if turn_id.isdecimal() else None
        for kind, cues in detected:
            entry, error = _record_entry(
                ctx, user_id, kind, summary_text[:_TITLE_MAX], summary_text,
                list(cues) + _keywords(summary_text), source_message_id=mid, automatic=True,
            )
            if entry is None:
                logger.debug("[共同梗] 自动沉淀跳过（{}）：{}", kind, error)
                continue
            logger.debug("[共同梗] 自动沉淀一条[{}]：{} {}", _KIND_LABEL[kind],
                         entry["id"], entry["title"])
    except Exception:
        logger.exception("[共同梗] 轮后提取失败（跳过本轮）")


# --------------------------------------------------------------------------- #
# 语境 provider：只在真的命中时贡献一段提示
# --------------------------------------------------------------------------- #


class SharedLoreContextProvider:
    """共同梗/约定/避雷的语境 provider（``provide(user_id, text="") -> str | None``）。

    形状与 ``UnifiedContextAssembler._call_provider`` 的鸭子类型契约对齐：优先走
    关键字调用 ``provide``，所以这里给 ``text`` 默认值——老调用方只传 ``user_id``
    也能存活。

    **零命中返回 ``None``** 是本类最重要的契约：这条提示占的是上下文预算，不该在
    九成的普通闲聊里白花。命中不上的那一轮，本插件对 prompt 的贡献恰好是零 token。
    """

    def __init__(self, ctx) -> None:
        self._ctx = ctx

    def provide(self, user_id: str, text: str = "") -> str | None:
        ctx = self._ctx
        if ctx is None:
            return None
        try:
            values = _cfg(ctx)
            if not values["enabled"]:
                return None
            needle = str(text or "").strip()
            if not needle:
                return None
            hits = _match_entries(_load_entries(ctx, str(user_id or "")),
                                 needle, values["inject_limit"])
            if not hits:
                return None
            lines = [_PROVIDER_HEADER]
            for entry in hits:
                label = _KIND_LABEL.get(entry["kind"], entry["kind"])
                lines.append(f"- [{label}] {entry['title']}：{entry['content']}")
            return "\n".join(lines)
        except Exception:
            logger.debug("[共同梗] 语境 provider 失败（本轮不注入）")
            return None


# --------------------------------------------------------------------------- #
# 服务实现（供其它插件经 ctx.service("shared_lore") 消费）
# --------------------------------------------------------------------------- #


class SharedLoreService:
    """``shared_lore`` 服务的实现：其它插件读写共同梗的唯一入口。

    与工具的区别只在**受众**：工具给模型用（字符串回执），服务给插件用（结构化
    数据）。两者的读写都落到同一份 :func:`_record_entry` / :func:`_forget_entry`，
    所以「模型记下的」和「插件读到的」永远是同一份条目，不存在旁路存储。

    返回值一律是**拷贝**：调用方改手里的 dict 不该悄悄改掉磁盘上的记忆。
    """

    def __init__(self, ctx=None) -> None:
        self._ctx = ctx

    def list_entries(self, user_id: str, kind: str = "") -> list[dict]:
        """列出该用户的全部条目（可只取某一类）。"""
        entries = _load_entries(self._ctx, str(user_id or ""))
        wanted = str(kind or "").strip().lower()
        if wanted:
            entries = [entry for entry in entries if entry["kind"] == wanted]
        return [dict(entry) for entry in entries if not entry.get("needs_review")]

    def record_entry(self, user_id: str, kind: str, title: str, content: str,
                     triggers: object = None) -> dict:
        """新增/更新一条；不合法抛 ``ValueError``（服务调用方需要知道失败了）。"""
        entry, error = _record_entry(self._ctx, user_id, kind, title, content, triggers)
        if entry is None:
            raise ValueError(error)
        return dict(entry)

    def forget_entry(self, user_id: str, entry_id: str = "", title: str = "") -> bool:
        """按 id 或精确标题删除；没找到返回 ``False``（不抛错，删除是幂等的）。"""
        entry, _error = _forget_entry(self._ctx, user_id, entry_id, title)
        return entry is not None

    def match_entries(self, user_id: str, text: str, limit: int = 3) -> list[dict]:
        """按命中数与更新时间取最相关的若干条（零命中返回空列表）。"""
        if isinstance(limit, bool):
            limit = 3
        try:
            wanted = int(limit)
        except (TypeError, ValueError):
            wanted = 3
        wanted = max(1, min(wanted, 20))
        entries = _load_entries(self._ctx, str(user_id or ""))
        return [dict(entry) for entry in _match_entries(entries, text, wanted)]


# --------------------------------------------------------------------------- #
# 工具：lore_record / lore_forget
# --------------------------------------------------------------------------- #


async def lore_record(kind: str, title: str, content: str, triggers="") -> str:
    """记下一条共同梗 / 小约定 / 磨合避雷（同 kind + 同标题是更新）。"""
    mid = current_message_id.get()
    entry, error = _record_entry(
        _CTX, current_user_id.get(), kind, title, content, triggers,
        source_message_id=mid, automatic=mid is not None,
    )
    if entry is None:
        return tool_failure(f"（{error}）")
    label = _KIND_LABEL.get(entry["kind"], entry["kind"])
    trigger_hint = "、".join(entry["triggers"]) if entry["triggers"] else "（无，之后只能靠标题命中）"
    return (f"✅ 已记下[{label}] {entry['title']}\n"
            f"内容：{entry['content']}\n触发词：{trigger_hint}")


async def lore_forget(entry_id: str = "", title: str = "") -> str:
    """忘掉一条已沉淀的共同梗 / 约定 / 避雷（按 id 或精确标题）。"""
    entry, error = _forget_entry(_CTX, current_user_id.get(), entry_id, title)
    if entry is None:
        return tool_failure(f"（{error}）")
    label = _KIND_LABEL.get(entry["kind"], entry["kind"])
    return f"✅ 已忘掉[{label}] {entry['title']}（{entry['id']}）"


# --------------------------------------------------------------------------- #
# 管理面板：已沉淀条目快照（只读）
# --------------------------------------------------------------------------- #


def _panel_provider() -> list[dict]:
    """面板数据源：当前用户的全部条目，按 ``updated_at`` 倒序映射成 ``list`` 面板。

    走 ``current_user_id`` 而不是把 user_id 记在 provider 签名上：面板 provider 的
    契约是「无参可调用」，用户身份由请求上下文提供（``render_panel`` 会带上
    contextvars 快照）。
    """
    try:
        user_id = str(current_user_id.get() or "")
    except Exception:
        user_id = ""
    entries = _load_entries(_CTX, user_id)
    entries.sort(key=lambda entry: str(entry.get("updated_at") or ""), reverse=True)
    return [
        {
            "title": f"[{_KIND_LABEL.get(entry['kind'], entry['kind'])}] {entry['title']}",
            "subtitle": entry["content"],
            "meta": ("待确认 · 已暂停召回" if entry.get("needs_review")
                     else str(entry.get("updated_at") or "")[:10]),
        }
        for entry in entries
    ]


def _on_fact_mutated(event) -> None:
    ctx = _CTX
    if ctx is None or getattr(event, "action", "") != "delete":
        return
    uid = str(getattr(event, "user_id", "") or "").strip()
    deleted_text = str(getattr(event, "content", "") or "").strip()
    if not uid or not deleted_text:
        return
    norm_deleted = re.sub(r"\s+", "", deleted_text).lower()
    try:
        with _STORAGE_LOCK, ctx.storage.edit(uid):
            entries = _load_entries(ctx, uid, strict=True)
            # 新条目由来源行精确撤销。旧条目只有正文一致才能归因，关键词不能证明归属。
            kept = []
            for entry in entries:
                mid = entry.get("source_message_id")
                if not entry.get("manual") and not (type(mid) is int and mid > 0):
                    if re.sub(r"\s+", "", entry["content"]).lower() == norm_deleted:
                        continue
                    entry = dict(entry, needs_review=True)
                kept.append(entry)
            if kept != entries:
                _save_entries(ctx, uid, kept)
    except Exception:
        logger.debug("[共同梗] 同步事实删除失败（跳过）")


def _on_user_reset(event) -> None:
    ctx = _CTX
    if ctx is None:
        return
    uid = str(getattr(event, "user_id", "") or "").strip()
    if not uid:
        return
    try:
        with _STORAGE_LOCK:
            _save_entries(ctx, uid, [])
    except Exception:
        logger.debug("[共同梗] 用户重置清理失败（跳过）")


# --------------------------------------------------------------------------- #
# 插件入口
# --------------------------------------------------------------------------- #


def register(ctx=None) -> None:
    """登记全部能力：2 个工具 + 1 个服务 + 轮后钩子 + 语境 provider + 1 块面板。

    全部走插件基建的注册面（``ToolRegistry`` / ``ctx.provide`` / ``ctx.on_after_turn``
    / ``ctx.register_context_provider`` / ``ctx.register_panel``），所以卸载或重载时
    ``cleanup_plugin`` 会一起摘掉——插件自己不需要写任何 teardown。

    ``ctx is None``（无参 register / 单文件脚本场景）时只注册工具：工具是「本插件
    的产出」，而服务、钩子、面板都依附于插件运行期，缺上下文就该干脆不登记。
    """
    global _CTX
    _CTX = ctx

    ToolRegistry.register_func(
        name="lore_record",
        description=(
            "记下一条只属于你和对方的记忆：kind=lore（共同梗/专属暗号/专属称呼）、"
            "agreement（小约定）、repair（磨合避雷：不喜欢什么、别再怎么样）。"
            "title 用一句话概括（≤40 字），content 写清具体内容（≤200 字），"
            "triggers 是以后能唤起它的关键词（逗号/顿号/空格分隔，最多 6 个）。"
            "同 kind + 同标题视为更新而不是新增"
        ),
        func=lore_record,
        owner=_SERVICE_NAME,
        input_schema={
            "type": "object",
            "properties": {
                "kind": {"type": "string",
                         "description": "lore（共同梗）/ agreement（小约定）/ repair（磨合避雷）"},
                "title": {"type": "string", "description": "一句话概括（≤40 字）"},
                "content": {"type": "string", "description": "具体内容（≤200 字）"},
                "triggers": {"type": "string",
                             "description": "唤起关键词，逗号/顿号/空格分隔（最多 6 个）"},
            },
            "required": ["kind", "title", "content"],
        },
        category="write",
        danger_level="normal",
        needs_confirm=False,
    )

    ToolRegistry.register_func(
        name="lore_forget",
        description=(
            "忘掉一条已沉淀的共同梗/约定/避雷（按 entry_id 或完整 title，二选一即可）"
        ),
        func=lore_forget,
        owner=_SERVICE_NAME,
        input_schema={
            "type": "object",
            "properties": {
                "entry_id": {"type": "string", "description": "条目 id（8 位）"},
                "title": {"type": "string", "description": "条目标题（完整匹配）"},
            },
        },
        category="write",
        danger_level="normal",
        needs_confirm=False,
    )

    if ctx is None:
        return

    ctx.provide(_SERVICE_NAME, SharedLoreService(ctx))
    ctx.on_after_turn(_handle_turn)
    ctx.register_context_provider(SharedLoreContextProvider(ctx))
    ctx.register_panel(
        "entries", "共同梗与约定", _panel_provider, kind="list",
        description="已沉淀的共同梗、小约定与磨合避雷",
    )
    ctx.on_event(FactMutated, _on_fact_mutated)
    ctx.on_event(UserResetRequested, _on_user_reset)


__all__ = [
    "SharedLoreContextProvider",
    "SharedLoreService",
    "lore_forget",
    "lore_record",
    "register",
]
