# -*- coding: utf-8 -*-
"""目录插件包：交互认知与节奏（``plugins/persona_cognition/``）。

一句话：**让她既不会一味讨好你，也不会一直用同一种篇幅说话，而且这两件事都摊开给你看。**

三块能力（同一份插件私有 kv 驱动，互不依赖对方是否可用）：

- **反讨好红队**：按信任度（``auto``）或用户显式选择（``always``）开启，注入的是一段
  「先做风险检查再开口」的分寸约束——指出逻辑硬伤与可行性风险，不拿夸赞替代验证；
- **节奏自适应**：统计最近 8 轮的字数/句数与「要求简短 / 要求详述」线索，判定
  ``brief`` / ``balanced`` / ``detailed``，只在 ``brief`` / ``detailed`` 时注入篇幅建议；
- **她眼中的你**：把用户自己说过的习惯 / 偏好 / 边界沉淀成条目（``habit`` /
  ``preference`` / ``boundary``），面板全量可见、可经工具增删改查，注入时按关键词
  交叉最多带 3 条。

五条设计取舍（每条都对应一处「不做就会悄悄错」的地方）
------------------------------------------------------
1. **只借 ``ctx.storage``，不碰核心表**：节奏落 ``cadence`` 键、认知落
   ``impressions`` 键（落地键 ``plugin:persona_cognition:cadence`` /
   ``plugin:persona_cognition:impressions``，按 ``user_id`` 隔离）。不新增核心表，
   插件被禁用后核心库里不该留它的残渣。
2. **信任度只走权威路径**：``backend.core.affection.dimensions_of(user_id)`` 返回的是
   ``(trust, intimacy)`` **二元组**（不是 dict），这里严格按
   ``trust, _ = affection.dimensions_of(user_id)`` 读；读失败 / 用户不存在 / 返回畸形
   一律回退 ``0``——宁可不开红队，也不能因为读不到信任度而把红队判断整条打崩。
3. **沉淀靠确定性规则，不靠模型**：``on_after_turn`` 只做字数/句数统计与线索词匹配，
   零 LLM、零出网、零阻塞。认知条目记的是**用户那句话本身**（截到 160 字），不是模型
   的转述——宁可漏记，不许编造。``mock`` 轮（没有模型的降级回复）一律跳过。
4. **注入必须零成本**：``PersonaCognitionContextProvider.provide`` 在没有任何可注入项
   时返回 ``None``，L3 装配层因此不追加任何 system 消息。默认态（信任度未达阈值、
   节奏为 ``balanced``、无命中认知）下，这个插件对 prompt 的贡献恰好是零 token。
5. **配置实时读**：五项配置每次现读 ``ctx.config``（读坏 / 无 ctx 回落默认值），管理
   面板改完立刻生效、不必重载插件，也不会因为一份坏配置把统计/注入路径整个打崩。

时间统一走 :func:`_now`（而不是各处直接 ``datetime.now()``）：``updated_at`` 与超限
淘汰的排序全挂在同一个时钟上，单测把它换掉就能确定性地断言「谁最旧」。
"""
from __future__ import annotations

import re
import threading
from datetime import datetime
from typing import Any
from uuid import uuid4

from backend.core.current_user import current_user_id
from backend.core.log import logger
from backend.foundation.events import UserResetRequested
from backend.storage.runtime import DatabaseLockedError
from backend.tools.base import ToolRegistry, tool_failure

_STORAGE_LOCK = threading.RLock()

# --------------------------------------------------------------------------- #
# 常量
# --------------------------------------------------------------------------- #

#: 插件私有 kv 里的键名（落地键 = ``plugin:persona_cognition:<key>``）。
_CADENCE_KEY = "cadence"
_IMPRESSIONS_KEY = "impressions"

#: 本插件对外提供的服务名（与 ``manifest.provides`` 必须一致）。
_SERVICE_NAME = "persona_cognition"

#: 面板 id（``PluginPanelView`` 按登记时的 id 渲染）。
_PANEL_ID = "impressions"

#: 三类认知条目（合法取值清单，也是面板/提示里的展示顺序）。
_CATEGORIES: tuple[str, ...] = ("habit", "preference", "boundary")

#: category → 中文标签（面板、注入提示、工具回执共用这一份，避免三处措辞不一致）。
_CATEGORY_LABEL: dict[str, str] = {
    "habit": "习惯",
    "preference": "偏好",
    "boundary": "边界",
}

#: 报错文案里的合法取值提示。
_CATEGORY_HINT = "habit（习惯）/ preference（偏好）/ boundary（边界）"

#: 工具支持的四个动作与提示。
_ACTIONS: tuple[str, ...] = ("list", "add", "update", "remove")
_ACTION_HINT = "list / add / update / remove"

#: 条目来源：轮后自动提炼 / 工具或面板手动写入。
_SOURCES: tuple[str, ...] = ("auto", "manual")
_SOURCE_LABEL: dict[str, str] = {"auto": "自动", "manual": "手动"}

#: 三种节奏画像（``balanced`` 不注入任何篇幅建议）。
_STYLES: tuple[str, ...] = ("brief", "balanced", "detailed")
_STYLE_LABEL: dict[str, str] = {"brief": "简短", "balanced": "均衡", "detailed": "展开"}

#: 三条红队模式（与 manifest 的 options 必须一致）。
_CONTRARIAN_MODES: tuple[str, ...] = ("auto", "always", "off")

#: 单条认知 note 的长度上限（超出截断而不是报错——沉淀是「记住」，不是「校验表单」）。
_NOTE_MAX = 160

#: 节奏滑动窗口保留的轮数（实现清单要求最近 8 轮）。
_WINDOW_TURNS = 8

#: 判定阈值：平均字数 ≤ 24 视为「要短」，≥ 120 视为「在展开」。
_BRIEF_AVG_CHARS = 24
_DETAILED_AVG_CHARS = 120

#: 「显式要求」线索只看最近几轮（一句话要求简短后，不该被更早的展开习惯立刻顶回去）。
_EXPLICIT_LOOKBACK = 3

#: 配置默认值（``ctx.config`` 不可用 / 读坏时的兜底）。
_DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "contrarian_mode": "auto",
    "contrarian_trust_threshold": 50,
    "adaptive_cadence": True,
    "max_impressions": 30,
}

#: 数值型配置的硬边界（与 manifest 的 min/max 对齐，防止磁盘旧值把上限撑爆）。
_THRESHOLD_BOUNDS = (0, 100)
_MAX_IMPRESSIONS_BOUNDS = (5, 100)

#: 要求「说短点」的显式线索（命中即 ``direct=True``）。
_BRIEF_CUES: tuple[str, ...] = (
    "直接给结论", "结论先行", "说重点", "短一点", "简短", "别废话", "别铺垫",
    "一句话", "懒得看", "太长不看", "简单说",
)

#: 要求「展开说」的显式线索（命中即 ``detailed=True``）。
_DETAILED_CUES: tuple[str, ...] = (
    "展开细说", "展开说", "详细说说", "写详细", "细说", "多讲点", "多说点",
    "具体一点", "具体些", "讲清楚",
)

#: 认知提炼线索：category → 线索词（确定性规则，声明顺序即优先级）。
_IMPRESSION_CUES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("habit", ("我习惯", "平时喜欢")),
    ("preference", ("直接给结论", "喜欢简短", "展开细说")),
    ("boundary", ("最讨厌", "别再这样", "不要问我")),
)

#: 用户「在问她眼里的我」的问法线索：命中就轻量带出最近的认知条目。
_QUESTION_CUES: tuple[str, ...] = (
    "我喜欢什么", "我的偏好", "我的习惯", "我的口味", "你记得我", "记得我什么",
    "了解我什么", "对我的印象", "你眼中的我", "你怎么看我", "你了解我吗",
)

#: 句读切分（统计句数用）。
_SENTENCE_SPLIT_RE = re.compile(r"[。！？!?…；;.~\n]+")

#: 空白（note 归一与字数统计共用）。
_WS_RE = re.compile(r"\s+")

#: 关键词提取用的 CJK 连续段（不含 ASCII：英文词交给分隔符切分就够了）。
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")

#: 关键词里要剔除的高频虚词/代词字：含它们的二元组几乎不可能成为「唤起词」，
#: 留着只会让认知注入大面积误命中（「我们」会命中一切带「我们」的句子）。
_STOP_CHARS = frozenset(
    "的了着过们这那个不是有在和跟把被给让就都也还又才再"
    "我你他她它吧呢啊吗呀哦嗯很太没要会能下上想去来对说做好"
)

#: 单句最多抽出多少个关键词（认知注入只需要「够不够交叉」，不需要全量）。
_KEYWORDS_MAX = 8

#: 单轮最多注入的认知条数（实现清单要求 ≤3）。
_INJECT_IMPRESSIONS = 3

#: 反讨好红队注入的分寸约束。
_CONTRARIAN_HINT = (
    "【反讨好红队】这一轮先做一次风险检查再开口：他的方案或判断若有逻辑硬伤、"
    "可行性风险，直接指出是哪一点、代价是什么，再谈可取之处；不为了让他舒服而附和，"
    "也不用夸赞代替验证。指完问题给一个更可行的替代做法。"
)

#: 节奏画像 → 篇幅建议（``balanced`` 故意缺席：均衡档不注入任何东西）。
_CADENCE_HINTS: dict[str, str] = {
    "brief": (
        "【节奏】他最近几轮都说得短，回复也压短：先给结论，1–3 句说完，"
        "不分点不铺垫；真要展开就先问一句再展开。"
    ),
    "detailed": (
        "【节奏】他最近几轮都在展开说，回复可以写得详细些：先给结论，"
        "再分 2–4 点讲理由与做法，别压成一句话。"
    ),
}

#: 「她眼中的你」注入的开头一句（只说用法，不出现 id / source 这类内部字段名）。
_IMPRESSIONS_HEADER = (
    "【她眼中的你】下面是你对他的既有认知，这一轮真的相关就自然用上："
    "别逐条复述、别解释来源，也别拿它当标签去定义他。"
)

#: 反讨好红队只在讨论方案/决策/问题时提醒；闲聊问候/疲惫安抚不注入红队，避免破坏陪伴感。
_CASUAL_COMFORT_CUES: tuple[str, ...] = (
    "晚安", "早安", "午安", "你好", "在吗", "哈喽", "抱抱", "摸摸",
    "难过", "委屈", "好累", "累了", "想哭", "不开心", "失眠", "安慰", "睡了",
)
_PROPOSAL_CUES: tuple[str, ...] = (
    "方案", "架构", "设计", "计划", "决定", "拍板", "可行", "思路", "逻辑",
    "评估", "评审", "对比", "选择", "要不要", "行不行", "有没有问题",
)
_PUNCT_WS_RE = re.compile(r"[\s，。！？,.!?~～…、；;:：'\"“”‘’()（）]+")


def _is_casual_or_comfort(text: str) -> bool:
    """判断用户输入是否为短问候或纯情绪安抚诉求（排除明确的方案/决策讨论）。"""
    needle = str(text or "").strip()
    if not needle:
        return True
    if any(cue in needle for cue in _PROPOSAL_CUES):
        return False
    if any(cue in needle for cue in _CASUAL_COMFORT_CUES):
        return True
    stripped = _PUNCT_WS_RE.sub("", needle)
    return len(stripped) <= 6


#: 模块级上下文（``register`` 时注入；工具、钩子、provider、面板共用同一份）。
_CTX = None


# --------------------------------------------------------------------------- #
# 小工具
# --------------------------------------------------------------------------- #


def _now() -> datetime:
    """当前时间（单测替换这一个函数即可控制 ``updated_at`` / 淘汰顺序）。"""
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

    五项逐个做类型校验而不是整份采信：一份坏配置只该让**那一项**回落默认，
    不该让另外四项跟着一起失效。
    """
    values = dict(_DEFAULTS)
    if ctx is None:
        return values
    try:
        raw = ctx.config.all()
    except Exception:
        logger.debug("[交互认知] 配置读取失败（按默认值继续）")
        return values
    if not isinstance(raw, dict):
        return values
    if isinstance(raw.get("enabled"), bool):
        values["enabled"] = raw["enabled"]
    mode = raw.get("contrarian_mode")
    if isinstance(mode, str) and mode.strip().lower() in _CONTRARIAN_MODES:
        values["contrarian_mode"] = mode.strip().lower()
    values["contrarian_trust_threshold"] = _bounded_int(
        raw.get("contrarian_trust_threshold"), _DEFAULTS["contrarian_trust_threshold"],
        *_THRESHOLD_BOUNDS)
    if isinstance(raw.get("adaptive_cadence"), bool):
        values["adaptive_cadence"] = raw["adaptive_cadence"]
    values["max_impressions"] = _bounded_int(
        raw.get("max_impressions"), _DEFAULTS["max_impressions"], *_MAX_IMPRESSIONS_BOUNDS)
    return values


def _clip(value: object, limit: int) -> str:
    """转成去首尾空白的字符串并截到 ``limit`` 字符（``None`` → 空串）。"""
    if value is None:
        return ""
    text = value if isinstance(value, str) else str(value)
    text = text.strip()
    return text if len(text) <= limit else text[:limit]


def _norm_note(value: object) -> str:
    """把一句话压成单行 note（连续空白折成一个空格，≤ :data:`_NOTE_MAX` 字）。"""
    text = _WS_RE.sub(" ", str(value or "")).strip()
    return text[:_NOTE_MAX]


def _dedupe_key(note: object) -> str:
    """note 的归一化去重键：去全部空白 + 小写（「我习惯 睡前」与「我习惯睡前」算同一条）。"""
    return _WS_RE.sub("", str(note or "")).lower()


def _keywords(text: object) -> list[str]:
    """从一句话里抽确定性的中文二元组关键词（无 LLM、无词典，纯字窗口）。

    它显然不是「最好的关键词」，但**可解释、可复现、零依赖**——认知注入要判断的是
    「这一轮有没有聊到她自己说过的那个东西」，相邻两字窗口已经够用。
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
            if len(out) >= _KEYWORDS_MAX:
                return out
    return out


def _trust_of(user_id: object) -> int:
    """读该用户的信任度（0–100）；任何异常一律回退 ``0``。

    ``backend.core.affection.dimensions_of`` 返回的是 ``(trust, intimacy)`` **二元组**
    （不是 dict），所以这里严格按 ``trust, _ = ...`` 解包。红线：这条路径失败只该让
    「红队不开」，绝不该让 provider/面板整条抛异常。
    """
    uid = str(user_id or "").strip()
    if not uid:
        return 0
    try:
        from backend.core import affection

        trust, _intimacy = affection.dimensions_of(uid)
    except Exception:
        logger.debug("[交互认知] 信任度读取失败（按 0 处理，不开启红队）")
        return 0
    if isinstance(trust, bool):
        return 0
    try:
        return max(0, min(100, int(trust)))
    except (TypeError, ValueError):
        return 0


# --------------------------------------------------------------------------- #
# 节奏画像：滑动窗口读写与判定
# --------------------------------------------------------------------------- #


def _norm_turn_stat(raw: object) -> dict | None:
    """把窗口里的一条统计归一成标准形状；不合法返回 ``None``（丢弃而不是抛错）。"""
    if not isinstance(raw, dict):
        return None
    return {
        "chars": _bounded_int(raw.get("chars"), 0, 0, 100_000),
        "sentences": _bounded_int(raw.get("sentences"), 0, 0, 10_000),
        "direct": bool(raw.get("direct")),
        "detailed": bool(raw.get("detailed")),
    }


def _default_cadence() -> dict:
    """空画像：没有窗口，判定为 ``balanced``（既不短也不长，不注入任何建议）。"""
    return {"window": [], "style": "balanced", "updated_at": ""}


def _normalize_cadence(raw: object) -> dict:
    """把磁盘上的节奏画像归一；畸形数据按空画像处理（一条坏数据不该让面板 500）。"""
    if not isinstance(raw, dict):
        return _default_cadence()
    window: list[dict] = []
    items = raw.get("window")
    if isinstance(items, (list, tuple)):
        for item in list(items)[-_WINDOW_TURNS:]:
            stat = _norm_turn_stat(item)
            if stat is not None:
                window.append(stat)
    style = str(raw.get("style") or "").strip().lower()
    return {
        "window": window,
        "style": style if style in _STYLES else "balanced",
        "updated_at": str(raw.get("updated_at") or "").strip(),
    }


def _load_cadence(ctx, user_id: str, *, strict: bool = False) -> dict:
    """读该用户的节奏画像（无记录 → 空画像；strict=True 时读失败抛错防覆盖）。"""
    user_id = str(user_id or "").strip()
    if ctx is None or not user_id:
        return _default_cadence()
    try:
        raw = ctx.storage.get(user_id, _CADENCE_KEY, None)
    except DatabaseLockedError:
        raise
    except Exception:
        if strict:
            raise
        logger.debug("[交互认知] 节奏画像读取失败（按空画像继续）")
        return _default_cadence()
    return _normalize_cadence(raw)


def _save_cadence(ctx, user_id: str, cadence: dict) -> None:
    """写回整份节奏画像（kv 是「一份状态」而不是「一行记录」，故整体覆盖）。"""
    if ctx is None:
        raise RuntimeError("插件上下文未就绪")
    ctx.storage.set(user_id, _CADENCE_KEY, dict(cadence))


def _measure(text: str) -> dict:
    """统计一轮用户输入：字数（去空白）、句数、是否要求简短 / 要求详述。"""
    raw = str(text or "")
    chars = len(_WS_RE.sub("", raw))
    if not chars:
        return {"chars": 0, "sentences": 0, "direct": False, "detailed": False}
    sentences = len([seg for seg in _SENTENCE_SPLIT_RE.split(raw) if seg.strip()])
    return {
        "chars": chars,
        "sentences": max(1, sentences),
        "direct": any(cue in raw for cue in _BRIEF_CUES),
        "detailed": any(cue in raw for cue in _DETAILED_CUES),
    }


def _style_of(window: list[dict]) -> str:
    """按窗口判定节奏画像：显式诉求优先，其次平均字数。

    优先级是刻意的：一句「直接给结论」比「最近平均 200 字」更能说明他这一刻想读什么，
    所以显式线索（只看最近 :data:`_EXPLICIT_LOOKBACK` 轮）压过平均值；两种诉求同时
    出现（既说短又说详细）时退回平均值，不猜。
    """
    if not window:
        return "balanced"
    avg = sum(int(item.get("chars") or 0) for item in window) / len(window)
    recent = window[-_EXPLICIT_LOOKBACK:]
    explicit_brief = any(item.get("direct") for item in recent)
    explicit_detailed = any(item.get("detailed") for item in recent)
    if explicit_brief and not explicit_detailed:
        return "brief"
    if explicit_detailed and not explicit_brief:
        return "detailed"
    if avg <= _BRIEF_AVG_CHARS:
        return "brief"
    if avg >= _DETAILED_AVG_CHARS:
        return "detailed"
    return "balanced"


def _update_cadence(ctx, user_id: str, text: str) -> dict:
    """把这一轮的统计推进滑动窗口（只留最近 :data:`_WINDOW_TURNS` 轮）并刷新判定。"""
    with _STORAGE_LOCK:
        cadence = _load_cadence(ctx, user_id, strict=True)
        window = cadence["window"] + [_measure(text)]
        window = window[-_WINDOW_TURNS:]
        updated = {
            "window": window,
            "style": _style_of(window),
            "updated_at": _now().isoformat(timespec="seconds"),
        }
        _save_cadence(ctx, user_id, updated)
        return updated


def _cadence_summary(cadence: dict) -> dict:
    """把节奏画像折成一份只读摘要（服务/面板共用，避免两处各算一遍）。"""
    window = cadence["window"]
    avg = round(sum(int(item.get("chars") or 0) for item in window) / len(window), 1) \
        if window else 0.0
    avg_sentences = round(
        sum(int(item.get("sentences") or 0) for item in window) / len(window), 1) \
        if window else 0.0
    return {
        "style": cadence["style"],
        "turns": len(window),
        "avg_chars": avg,
        "avg_sentences": avg_sentences,
        "updated_at": cadence["updated_at"],
        "window": [dict(item) for item in window],
    }


# --------------------------------------------------------------------------- #
# 「她眼中的你」：认知条目读写
# --------------------------------------------------------------------------- #


def _normalize_impression(raw: object) -> dict | None:
    """把一条磁盘上的认知记录归一成标准形状；不合法返回 ``None``（丢弃而不是抛错）。"""
    if not isinstance(raw, dict):
        return None
    category = str(raw.get("category") or "").strip().lower()
    if category not in _CATEGORIES:
        return None
    note = _norm_note(raw.get("note"))
    if not note:
        return None
    source = str(raw.get("source") or "").strip().lower()
    return {
        "id": str(raw.get("id") or "").strip() or uuid4().hex[:8],
        "category": category,
        "note": note,
        "source": source if source in _SOURCES else "auto",
        "updated_at": str(raw.get("updated_at") or "").strip(),
    }


def _load_impressions(ctx, user_id: str, *, strict: bool = False) -> list[dict]:
    """读该用户的全部认知条目（坏条目净化丢弃；strict=True 时读失败抛错防覆盖）。"""
    user_id = str(user_id or "").strip()
    if ctx is None or not user_id:
        return []
    try:
        raw = ctx.storage.get(user_id, _IMPRESSIONS_KEY, [])
    except DatabaseLockedError:
        raise
    except Exception:
        if strict:
            raise
        logger.debug("[交互认知] 认知条目读取失败（按空集合继续）")
        return []
    if not isinstance(raw, list):
        return []
    entries: list[dict] = []
    for item in raw:
        entry = _normalize_impression(item)
        if entry is not None:
            entries.append(entry)
    return entries


def _save_impressions(ctx, user_id: str, entries: list[dict]) -> None:
    """写回整份认知清单（kv 是「一份列表」而不是「一条记录」，故整体覆盖）。"""
    if ctx is None:
        raise RuntimeError("插件上下文未就绪")
    ctx.storage.set(user_id, _IMPRESSIONS_KEY, list(entries))


def _evict_impressions(entries: list[dict], limit: int) -> list[dict]:
    """超出 ``limit`` 时按 ``updated_at`` 淘汰最旧条目（保留其余条目的相对顺序）。

    用「逐条弹出最小值」而不是整表排序：排序会把用户的记录顺序也一起打乱，而顺序
    本身是「认知形成的时间线」的一部分，面板还在用它。
    """
    while len(entries) > limit:
        oldest = min(
            range(len(entries)),
            key=lambda i: (str(entries[i].get("updated_at") or ""), i),
        )
        entries.pop(oldest)
    return entries


def _upsert_impression(ctx, user_id: str, category: str, note: str, *, source: str = "auto",
                       max_impressions: int | None = None) -> tuple[dict | None, str]:
    """新增或更新一条认知，返回 ``(entry, "")`` 或 ``(None, 失败原因)``。

    去重键是**归一化后的 note 本身**（见 :func:`_dedupe_key`）：同一句话被说两遍视为
    **更新**——保留原 ``id``，只刷新 ``category`` / ``source`` / ``updated_at``。这样
    「我习惯睡前喝热牛奶」被说两次之后记忆里仍只有一条，而不是两条互相打架的。

    一句话同时命中多类线索时，后一类会覆盖前一类（去重键只有 note）——宁可只留一条
    准确的，也不要让记忆里出现两条同义条目。
    """
    if ctx is None:
        return None, "插件上下文未就绪（请重载插件或重启后端）"
    user_id = str(user_id or "").strip()
    if not user_id:
        return None, "缺少用户身份，无法记录认知"
    category = str(category or "").strip().lower()
    if category not in _CATEGORIES:
        return None, f"category 不支持: {category or '(空)'}，可选 {_CATEGORY_HINT}"
    clean = _norm_note(note)
    if not clean:
        return None, "note 不能为空（一句话写清她该记住的认知）"
    source = source if source in _SOURCES else "auto"
    limit = _cfg(ctx)["max_impressions"] if max_impressions is None else _bounded_int(
        max_impressions, _DEFAULTS["max_impressions"], *_MAX_IMPRESSIONS_BOUNDS)

    with _STORAGE_LOCK:
        entries = _load_impressions(ctx, user_id, strict=True)
        now_iso = _now().isoformat(timespec="seconds")
        key = _dedupe_key(clean)
        for entry in entries:
            if _dedupe_key(entry["note"]) == key:
                entry["category"] = category
                entry["note"] = clean
                entry["source"] = source
                entry["updated_at"] = now_iso
                _evict_impressions(entries, limit)
                _save_impressions(ctx, user_id, entries)
                return entry, ""

        entry = {
            "id": uuid4().hex[:8],
            "category": category,
            "note": clean,
            "source": source,
            "updated_at": now_iso,
        }
        entries.append(entry)
        _evict_impressions(entries, limit)
        _save_impressions(ctx, user_id, entries)
        return entry, ""


def _update_impression(ctx, user_id: str, entry_id: str, category: str,
                       note: str) -> tuple[dict | None, str]:
    """按 ``entry_id`` 改一条认知的类别与内容，返回 ``(entry, "")`` 或 ``(None, 原因)``。"""
    if ctx is None:
        return None, "插件上下文未就绪（请重载插件或重启后端）"
    user_id = str(user_id or "").strip()
    if not user_id:
        return None, "缺少用户身份，无法更新认知"
    entry_id = str(entry_id or "").strip()
    if not entry_id:
        return None, "请给出 entry_id（先用 action=list 看现有条目的 id）"
    category = str(category or "").strip().lower()
    if category not in _CATEGORIES:
        return None, f"category 不支持: {category or '(空)'}，可选 {_CATEGORY_HINT}"
    clean = _norm_note(note)
    if not clean:
        return None, "note 不能为空（update 需要写清改成什么）"

    with _STORAGE_LOCK:
        entries = _load_impressions(ctx, user_id, strict=True)
        target: dict | None = None
        for entry in entries:
            if entry["id"] == entry_id:
                target = entry
                break
        if target is None:
            return None, f"没有找到匹配的认知条目（entry_id={entry_id}）"
        key = _dedupe_key(clean)
        for other in entries:
            if other is not target and _dedupe_key(other["note"]) == key:
                return None, f"这条认知已经存在：{other['note']}（{other['id']}）"

        target["category"] = category
        target["note"] = clean
        target["source"] = "manual"
        target["updated_at"] = _now().isoformat(timespec="seconds")
        _save_impressions(ctx, user_id, entries)
        return target, ""


def _remove_impression(ctx, user_id: str, entry_id: str) -> tuple[dict | None, str]:
    """按 ``entry_id`` 删一条认知，返回 ``(被删条目, "")`` 或 ``(None, 原因)``。"""
    if ctx is None:
        return None, "插件上下文未就绪（请重载插件或重启后端）"
    user_id = str(user_id or "").strip()
    if not user_id:
        return None, "缺少用户身份，无法删除认知"
    entry_id = str(entry_id or "").strip()
    if not entry_id:
        return None, "请给出 entry_id（先用 action=list 看现有条目的 id）"
    with _STORAGE_LOCK:
        entries = _load_impressions(ctx, user_id, strict=True)
        if not entries:
            return None, "还没有任何认知条目"
        for index, entry in enumerate(entries):
            if entry["id"] == entry_id:
                removed = entries.pop(index)
                _save_impressions(ctx, user_id, entries)
                return removed, ""
        return None, f"没有找到匹配的认知条目（entry_id={entry_id}）"


def _matched_impressions(impressions: list[dict], text: str,
                         limit: int = _INJECT_IMPRESSIONS) -> list[dict]:
    """挑出这一轮真的用得上的认知条目（零命中返回空列表）。

    两条路：

    - **关键词交叉**：note 里抽出的中文二元组出现在这一轮的输入里（说到了牛奶，
      就想得起她只喝草莓味）；
    - **用户在问「你怎么看我」**：按最近更新的顺序带最近几条——他直接问了，就不该装傻。

    命中数相同时最近更新的优先：同一句话里「她刚澄清过的那条」比三个月前的更该被想起。
    """
    needle = str(text or "").strip().lower()
    if not impressions or not needle:
        return []
    scored: list[tuple[int, dict]] = []
    for entry in impressions:
        score = sum(1 for token in _keywords(entry.get("note")) if token and token in needle)
        if score > 0:
            scored.append((score, entry))
    if scored:
        scored.sort(key=lambda pair: str(pair[1].get("updated_at") or ""), reverse=True)
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [entry for _score, entry in scored[:max(1, int(limit))]]
    if any(cue in needle for cue in _QUESTION_CUES):
        ordered = sorted(impressions,
                         key=lambda entry: str(entry.get("updated_at") or ""), reverse=True)
        return ordered[:max(1, int(limit))]
    return []


# --------------------------------------------------------------------------- #
# 反讨好红队：开关状态
# --------------------------------------------------------------------------- #


def _contrarian_state(ctx, user_id: object, values: dict | None = None) -> dict:
    """红队开关状态快照：``{mode, active, trust, threshold, reason}``。

    - ``always``：只要拿到用户身份就开启（用户显式选择，不必再看信任度）；
    - ``auto``：信任度（``affection.dimensions_of`` 的第一个返回值）≥ 阈值才开启；
    - ``off``：永不开启。
    """
    values = _cfg(ctx) if values is None else values
    mode = values["contrarian_mode"]
    threshold = int(values["contrarian_trust_threshold"])
    uid = str(user_id or "").strip()
    trust = _trust_of(uid)
    if not uid:
        return {"mode": mode, "active": False, "trust": trust,
                "threshold": threshold, "reason": "缺少用户身份"}
    if mode == "always":
        return {"mode": mode, "active": True, "trust": trust,
                "threshold": threshold, "reason": "始终开启"}
    if mode == "auto":
        active = trust >= threshold
        reason = f"信任度 {trust} {'≥' if active else '<'} 阈值 {threshold}"
        return {"mode": mode, "active": active, "trust": trust,
                "threshold": threshold, "reason": reason}
    return {"mode": mode, "active": False, "trust": trust,
            "threshold": threshold, "reason": "已关闭"}


# --------------------------------------------------------------------------- #
# 轮后钩子：确定性统计与提炼（零 LLM、零出网、不阻塞）
# --------------------------------------------------------------------------- #


def _extract_impressions(ctx, user_id: str, text: str,
                         max_impressions: int | None = None) -> list[dict]:
    """按确定性线索把这句话沉淀成认知条目（一句话可命中多类，各写一条）。"""
    note = _norm_note(text)
    if not note:
        return []
    written: list[dict] = []
    for category, cues in _IMPRESSION_CUES:
        if not any(cue in text for cue in cues):
            continue
        entry, error = _upsert_impression(ctx, user_id, category, note,
                                          source="auto", max_impressions=max_impressions)
        if entry is None:
            logger.debug("[交互认知] 自动提炼跳过（{}）：{}", category, error)
            continue
        written.append(entry)
        logger.debug("[交互认知] 自动提炼一条[{}]：{} {}",
                     _CATEGORY_LABEL[category], entry["id"], entry["note"])
    return written


def _handle_turn(summary) -> None:
    """一轮**提交完成之后**做确定性统计与提炼（不调 LLM、不出网、不阻塞主回复）。

    反馈回路只有一条且是单向的：**用户怎么说话 → 她怎么回**。这里的统计只读取已经
    提交的用户文本，不参与生成，所以最坏情况也只是「下一轮篇幅建议不准」。

    四道闸门按代价从低到高排：配置关 → ``mock`` 轮 → 无 ``user_id`` → 空文本。
    ``mock`` 轮（没有模型的降级回复）一律跳过：那一刻并没有真实的交互节奏可学。

    任何异常都在这里吞掉并记日志——钩子是旁路，绝不允许因为「记不住」而影响已经
    发生的这一轮对话。
    """
    ctx = _CTX
    if ctx is None:
        return
    try:
        values = _cfg(ctx)
        if not values["enabled"]:
            return
        if bool(getattr(summary, "mock", False)):
            return
        user_id = str(getattr(summary, "user_id", "") or "").strip()
        if not user_id:
            return
        text = str(getattr(summary, "text", "") or "")
        if not text.strip():
            return
        if values["adaptive_cadence"]:
            cadence = _update_cadence(ctx, user_id, text)
            logger.debug("[交互认知] 节奏画像 → {}（窗口 {} 轮）",
                         cadence["style"], len(cadence["window"]))
        _extract_impressions(ctx, user_id, text, values["max_impressions"])
    except Exception:
        logger.exception("[交互认知] 轮后统计失败（跳过本轮）")


# --------------------------------------------------------------------------- #
# 语境 provider：只在这一轮真的用得上时贡献一段提示
# --------------------------------------------------------------------------- #


class PersonaCognitionContextProvider:
    """交互认知的语境 provider（``provide(user_id, text="") -> str | None``）。

    形状与 ``UnifiedContextAssembler._call_provider`` 的鸭子类型契约对齐：优先走关键字
    调用 ``provide``，所以这里给 ``text`` 默认值——老调用方只传 ``user_id`` 也能存活。

    **没有任何可注入项时返回 ``None``** 是本类最重要的契约：这段提示占的是上下文预算，
    不该在九成的普通闲聊里白花。空文本（这一轮没有真实输入）与空用户身份同样返回
    ``None``——没有「他」的时候谈不上「她眼中的你」。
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
            uid = str(user_id or "").strip()
            if not uid:
                return None
            needle = str(text or "").strip()
            if not needle:
                return None

            parts: list[str] = []
            if _contrarian_state(ctx, uid, values)["active"] and not _is_casual_or_comfort(needle):
                parts.append(_CONTRARIAN_HINT)
            if values["adaptive_cadence"]:
                in_focus = False
                try:
                    focus_svc = ctx.service("cocreation_focus", None)
                    if focus_svc is not None and callable(getattr(focus_svc, "is_active", None)):
                        in_focus = bool(focus_svc.is_active(uid))
                except Exception:
                    in_focus = False
                if not in_focus:
                    hint = _CADENCE_HINTS.get(_load_cadence(ctx, uid)["style"])
                    if hint:
                        parts.append(hint)
            hits = _matched_impressions(_load_impressions(ctx, uid), needle)
            if hits:
                lines = [_IMPRESSIONS_HEADER]
                for entry in hits:
                    label = _CATEGORY_LABEL.get(entry["category"], entry["category"])
                    lines.append(f"- {label}：{entry['note']}")
                parts.append("\n".join(lines))
            if not parts:
                return None
            return "\n".join(parts)
        except Exception:
            logger.debug("[交互认知] 语境 provider 失败（本轮不注入）")
            return None


# --------------------------------------------------------------------------- #
# 服务实现（供其它插件经 ctx.service("persona_cognition") 只读消费）
# --------------------------------------------------------------------------- #


class PersonaCognitionService:
    """``persona_cognition`` 服务的实现：**只读**查询面。

    刻意不提供写方法：认知的写入口只有工具（模型用）与轮后钩子（确定性规则），节奏
    只有钩子能改。服务是给别的插件「看一眼现在是什么状态」用的，多开一条写路径就多
    一处规则分叉。

    返回值一律是**拷贝**：调用方改手里的 dict 不该悄悄改掉磁盘上的认知。
    """

    def __init__(self, ctx=None) -> None:
        self._ctx = ctx

    def get_cadence(self, user_id: str) -> dict:
        """当前节奏画像：``{style, turns, avg_chars, avg_sentences, updated_at, window}``。"""
        return _cadence_summary(_load_cadence(self._ctx, str(user_id or "")))

    def list_impressions(self, user_id: str) -> list[dict]:
        """该用户的全部认知条目（写入顺序；含 id / category / note / source / updated_at）。"""
        return [dict(entry) for entry in _load_impressions(self._ctx, str(user_id or ""))]

    def is_contrarian_active(self, user_id: str) -> bool:
        """此刻红队对这个人是否开启（``off`` / 未达阈值 / 无身份一律 ``False``）。"""
        return bool(_contrarian_state(self._ctx, str(user_id or ""))["active"])


# --------------------------------------------------------------------------- #
# 工具：impression_manage
# --------------------------------------------------------------------------- #


async def impression_manage(action: str, entry_id: str = "",
                           category: str = "preference", note: str = "") -> str:
    """「她眼中的你」认知条目的唯一写入口：list / add / update / remove。"""
    ctx = _CTX
    if ctx is None:
        return tool_failure("（插件上下文未就绪，请重载插件或重启后端）")
    act = str(action or "").strip().lower()
    if act not in _ACTIONS:
        return tool_failure(
            f"（action 不支持: {act or '(空)'}，可选 {_ACTION_HINT}）")
    cat = str(category or "").strip().lower()
    if cat not in _CATEGORIES:
        return tool_failure(
            f"（category 不支持: {cat or '(空)'}，可选 {_CATEGORY_HINT}）")
    user_id = str(current_user_id.get() or "").strip()
    if not user_id:
        return tool_failure("（缺少用户身份，无法管理认知条目）")
    entry_id = str(entry_id or "").strip()

    if act == "list":
        entries = _load_impressions(ctx, user_id)
        if not entries:
            return "「她眼中的你」还是空白（用 action=add 手动记一条，或等她自然说出口）"
        lines = [f"📝 她眼中的你（共 {len(entries)} 条）"]
        for entry in entries:
            label = _CATEGORY_LABEL.get(entry["category"], entry["category"])
            source = _SOURCE_LABEL.get(entry["source"], entry["source"])
            lines.append(f"- [{label}] {entry['note']}（{entry['id']}·{source}）")
        return "\n".join(lines)

    if act == "add":
        entry, error = _upsert_impression(ctx, user_id, cat, note, source="manual")
        if entry is None:
            return tool_failure(f"（{error}）")
        label = _CATEGORY_LABEL.get(entry["category"], entry["category"])
        return f"✅ 已记下[{label}] {entry['note']}（{entry['id']}）"

    if act == "update":
        entry, error = _update_impression(ctx, user_id, entry_id, cat, note)
        if entry is None:
            return tool_failure(f"（{error}）")
        label = _CATEGORY_LABEL.get(entry["category"], entry["category"])
        return f"✅ 已更新[{label}] {entry['note']}（{entry['id']}）"

    removed, error = _remove_impression(ctx, user_id, entry_id)
    if removed is None:
        return tool_failure(f"（{error}）")
    label = _CATEGORY_LABEL.get(removed["category"], removed["category"])
    return f"✅ 已删掉[{label}] {removed['note']}（{removed['id']}）"


# --------------------------------------------------------------------------- #
# 管理面板：节奏画像 + 红队状态 + 认知清单（只读）
# --------------------------------------------------------------------------- #


def _panel_provider() -> list[dict]:
    """面板数据源：当前节奏画像 / 红队开关状态 / 全部认知条目（新→旧）。

    走 ``current_user_id`` 而不是把 user_id 记在 provider 签名上：面板 provider 的契约
    是「无参可调用」，用户身份由请求上下文提供（``render_panel`` 会带上 contextvars
    快照）。
    """
    try:
        user_id = str(current_user_id.get() or "").strip()
    except Exception:
        user_id = ""
    values = _cfg(_CTX)
    summary = _cadence_summary(_load_cadence(_CTX, user_id))
    contrarian = _contrarian_state(_CTX, user_id, values)

    style = summary["style"]
    items: list[dict] = [{
        "title": f"节奏画像：{_STYLE_LABEL.get(style, style)}（{style}）",
        "subtitle": (
            f"最近 {summary['turns']} 轮平均 {summary['avg_chars']} 字 / "
            f"{summary['avg_sentences']} 句（判定阈值：≤{_BRIEF_AVG_CHARS} 字偏短，"
            f"≥{_DETAILED_AVG_CHARS} 字偏长）"
        ),
        "meta": str(summary["updated_at"] or "")[:10],
    }, {
        "title": f"反讨好红队：{'已开启' if contrarian['active'] else '未开启'}"
                 f"（{'始终' if contrarian['mode'] == 'always' else '自动' if contrarian['mode'] == 'auto' else '关闭'}）",
        "subtitle": f"{contrarian['reason']}；信任度 {contrarian['trust']} / 阈值 {contrarian['threshold']}",
        "meta": "",
    }]

    entries = _load_impressions(_CTX, user_id)
    entries.sort(key=lambda entry: str(entry.get("updated_at") or ""), reverse=True)
    if not entries:
        items.append({
            "title": "她眼中的你：还没有任何认知条目",
            "subtitle": "她自然说出口的习惯 / 偏好 / 边界会在这里逐条出现",
            "meta": "",
        })
        return items
    for entry in entries:
        label = _CATEGORY_LABEL.get(entry["category"], entry["category"])
        source = _SOURCE_LABEL.get(entry["source"], entry["source"])
        items.append({
            "title": f"认知·{label}：{entry['note']}",
            "subtitle": f"{source}记录（{entry['id']}）",
            "meta": str(entry.get("updated_at") or "")[:10],
        })
    return items


def _on_user_reset(event) -> None:
    ctx = _CTX
    if ctx is None:
        return
    uid = str(getattr(event, "user_id", "") or "").strip()
    if not uid:
        return
    try:
        with _STORAGE_LOCK:
            ctx.storage.set(uid, _CADENCE_KEY, _default_cadence())
            ctx.storage.set(uid, _IMPRESSIONS_KEY, [])
    except Exception:
        logger.debug("[交互认知] 用户重置清理失败（跳过）")


# --------------------------------------------------------------------------- #
# 插件入口
# --------------------------------------------------------------------------- #


def register(ctx=None) -> None:
    """登记全部能力：1 个工具 + 1 个服务 + 轮后钩子 + 语境 provider + 1 块面板。

    全部走插件基建的注册面（``ToolRegistry`` / ``ctx.provide`` / ``ctx.on_after_turn``
    / ``ctx.register_context_provider`` / ``ctx.register_panel``），所以卸载或重载时
    ``cleanup_plugin`` 会一起摘掉——插件自己不需要写任何 teardown。

    ``ctx is None``（无参 register / 单文件脚本场景）时只注册工具：工具是「本插件的
    产出」，而服务、钩子、provider、面板都依附于插件运行期，缺上下文就该干脆不登记。
    """
    global _CTX
    _CTX = ctx

    ToolRegistry.register_func(
        name="impression_manage",
        description=(
            "「她眼中的你」认知条目的唯一写入口：action=list（看现有条目与 id）/ "
            "add（需要 category + note：把一条新的认知记下来）/ "
            "update（需要 entry_id + note，category 一并生效，不改就填原来的类别）/ "
            "remove（需要 entry_id）。category 三选一：habit（习惯）/ preference（偏好）/ "
            "boundary（边界）。去重键是 note 本身——同一句话只会更新，不会堆第二条"
        ),
        func=impression_manage,
        owner=_SERVICE_NAME,
        input_schema={
            "type": "object",
            "properties": {
                "action": {"type": "string", "description": "list / add / update / remove"},
                "entry_id": {"type": "string",
                             "description": "条目 id（8 位）；update / remove 必填"},
                "category": {"type": "string",
                             "description": "habit（习惯）/ preference（偏好）/ boundary（边界）"},
                "note": {"type": "string",
                         "description": "一句话说清这条认知（≤160 字）；add / update 必填"},
            },
            "required": ["action"],
        },
        category="write",
        danger_level="normal",
        needs_confirm=False,
    )

    if ctx is None:
        return

    ctx.provide(_SERVICE_NAME, PersonaCognitionService(ctx))
    ctx.on_after_turn(_handle_turn)
    ctx.register_context_provider(PersonaCognitionContextProvider(ctx))
    ctx.register_panel(
        _PANEL_ID, "她眼中的你", _panel_provider, kind="list",
        description="当前节奏画像、红队开关状态与她对你的认知清单",
    )
    ctx.on_event(UserResetRequested, _on_user_reset)


__all__ = [
    "PersonaCognitionContextProvider",
    "PersonaCognitionService",
    "impression_manage",
    "register",
]
