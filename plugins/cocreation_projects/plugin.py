# -*- coding: utf-8 -*-
"""目录插件包：共创项目档案 & 概念词典 & 防跑偏守护（``plugins/cocreation_projects/``）。

一句话：**把「这个项目我们要做成什么、哪些设定已经拍板、哪些说法是我们自己定过的」
记成一份档案，只在真的用得上的那一轮悄悄递回去——顺手拦住「写着写着就跑偏」和
「同一个词前后两个意思」。**

四块能力：
1. 项目档案：目标 / 关键词 / 已拍板 / 已否决 / 待定 / 私人概念词典；
2. 私人概念词典（吃书防线）：命中即注入**当初定下的那个意思**，不让同一术语漂移；
3. 防跑偏守护：连续偏离达阈值时轻量提醒回正（只提醒，不替用户拍板改向）；
4. 只读查询服务：其它插件经 ``ctx.service("cocreation_projects")`` 消费。

五条设计取舍（每条都对应一处「不做就会悄悄错」的地方）
------------------------------------------------------
1. **只借 ``ctx.storage``，不碰核心表**：全部档案落在插件私有 kv 的 ``state`` 键
   （落地键 ``plugin:cocreation_projects:state``，按 ``user_id`` 隔离）。不新增核心
   表——共创项目不是核心关系状态，插件被禁用后核心库里不该留它的残渣。
2. **不声明 ``requires``**：本插件不硬耦合 ``cocreation_focus``。两个插件服务不同的
   事（一个管「此刻该收敛还是放松」，一个管「项目档案与术语一致性」），写死依赖会
   让「禁用专注态」顺手把档案一起级联下线，那是用户没要求过的副作用。
3. **沉淀靠确定性规则，不靠模型**：``on_after_turn`` 只在**已落库**的轮次摘要上跑
   一组固定线索词（「就这么定了」/「先不管原来的」…），零 LLM、零出网、零阻塞。
   把「这句话算不算拍板」交给模型，一句话能变成三条互相矛盾的档案。
4. **注入必须零成本**：``CocreationProjectsContextProvider.provide`` 在**无活跃项目
   / 零命中且未达跑偏阈值**时返回 ``None``，L3 装配层因此不追加任何 system 消息。
   默认态下这个插件对 prompt 的贡献恰好是零 token。
5. **配置实时读**：五个配置项每次现读 ``ctx.config``（读坏/无 ctx 回落默认值），
   管理面板改完立刻生效、不必重载插件，一份坏配置也不会把提取/注入路径整个打崩。

时间统一走 :func:`_now`（而不是各处直接 ``datetime.now()``）：``updated_at``、词典
去重的刷新、超限淘汰的排序、面板的时间列全挂在同一个时钟上，单测把它换掉就能
确定性地断言「谁先谁后」。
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

#: 插件私有 kv 里的键名（落地键 = ``plugin:cocreation_projects:state``）。
_STATE_KEY = "state"

#: 本插件对外提供的服务名（与 ``manifest.provides`` 必须一致）。
_SERVICE_NAME = "cocreation_projects"

#: 面板 id（``PluginPanelView`` 按登记时的 id 渲染）。
_PANEL_ID = "overview"

#: 字段长度上限（超出截断而不是报错——档案是「记住」，不是「校验表单」）。
_NAME_MAX = 40
_GOAL_MAX = 200
_ITEM_MAX = 200
_REASON_MAX = 80
_TERM_MAX = 24
_DEFINITION_MAX = 200
_ALIAS_MAX = 16
_ALIASES_MAX = 6
_KEYWORD_MAX = 16
_KEYWORDS_MAX = 12
#: 轮后自动沉淀时用户句摘要的长度上限。
_SUMMARY_MAX = 120

#: 单个项目内三类记录/词典的「注入与面板」取样条数（只影响展示，不限制存储）。
_INJECT_RECENT = 3
_PANEL_RECENT = 5

#: 配置默认值（``ctx.config`` 不可用 / 读坏时的兜底）。
_DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "auto_extract": True,
    "max_projects": 20,
    "max_glossary_items": 100,
    "drift_threshold": 3,
}

#: 数值型配置的硬边界（与 manifest 的 min/max 对齐，防止磁盘旧值把上限撑爆）。
_BOUNDS: dict[str, tuple[int, int]] = {
    "max_projects": (5, 50),
    "max_glossary_items": (20, 300),
    "drift_threshold": (2, 8),
}

#: 拍板线索（用户明确表态「这条定了」）。
_DECISION_CUES: tuple[str, ...] = ("就这么定了", "拍板", "确定采用")

#: 否决线索（用户明确表态「这条不要」）。
_REJECT_CUES: tuple[str, ...] = ("否决这个", "放弃这个方案")

#: 偏离线索（新开分支 / 换方向）。命中即累计 ``drift_streak``。
_DRIFT_CUES: tuple[str, ...] = (
    "先不管原来的", "顺便再加个新线", "干脆重写成", "突发奇想换个方向",
)

#: 回正线索（用户自己把方向盘打回来）。命中即清零。
_RECENTER_CUES: tuple[str, ...] = ("回到原定目标", "继续按原计划")

#: 「这一轮在谈设定」的软线索：不追求精确，只要不是零命中就不必注入档案。
_ARCHIVE_CUES: tuple[str, ...] = (
    "设定", "目标", "决定", "拍板", "方案", "背景", "世界观", "剧情", "大纲", "文档",
)

#: 合法 action 清单（也是报错文案里的提示）。
_PROJECT_ACTIONS: tuple[str, ...] = (
    "create", "switch", "archive", "add_decision", "add_rejected",
    "add_question", "resolve_question", "reset_drift", "list", "get",
)
_GLOSSARY_ACTIONS: tuple[str, ...] = ("upsert", "remove", "list")

#: 词典别名/关键词串的切分符：中英文逗号、顿号、分号、空白。
_SPLIT_RE = re.compile(r"[,，、;；\s]+")

#: 关键词提取用的 CJK 连续段（不含 ASCII：英文词交给分隔符切分就够了）。
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")

#: 关键词里要剔除的高频虚词/代词字：含它们的二元组几乎不可能成为「唤起词」。
_STOP_CHARS = frozenset(
    "的了着过们这那个不是有在和跟把被给让就都也还又才再"
    "我你他她它吧呢啊吗呀哦嗯很太没要会能下上想去来对说做好"
)

#: 注入提示的开头一句（只说用法，不出现 id / 分数 / 内部字段名）。
_PROVIDER_HEADER = (
    "共创项目档案（只在与这一轮相关时参考，别生硬复述，也不必解释来源）："
)

#: 模块级上下文（``register`` 时注入；工具、钩子、provider、面板共用同一份）。
_CTX = None


# --------------------------------------------------------------------------- #
# 小工具
# --------------------------------------------------------------------------- #


def _now() -> datetime:
    """当前时间（单测替换这一个函数即可控制 ``updated_at`` 与淘汰顺序）。"""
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

    五个键逐个做类型校验而不是整份采信：一份坏配置只该让**那一项**回落默认，
    不该让另外四项跟着一起失效。
    """
    values = dict(_DEFAULTS)
    if ctx is None:
        return values
    try:
        raw = ctx.config.all()
    except Exception:
        logger.debug("[共创项目] 配置读取失败（按默认值继续）")
        return values
    if not isinstance(raw, dict):
        return values
    for key in ("enabled", "auto_extract"):
        if isinstance(raw.get(key), bool):
            values[key] = raw[key]
    for key, (low, high) in _BOUNDS.items():
        values[key] = _bounded_int(raw.get(key), _DEFAULTS[key], low, high)
    return values


def _clip(value: object, limit: int) -> str:
    """转成去首尾空白的字符串并截到 ``limit`` 字符（``None`` → 空串）。"""
    if value is None:
        return ""
    text = value if isinstance(value, str) else str(value)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit]


def _match(text: str, cues: tuple[str, ...]) -> bool:
    """文本是否命中任一线索词（子串匹配，中英混排也够用）。"""
    haystack = str(text or "")
    return any(cue and cue in haystack for cue in cues)


def _norm_list(raw: object, limit: int, max_items: int) -> list[str]:
    """把字符串（逗号/顿号/分号/空格分隔）或列表归一成去重、截断的字符串列表。"""
    if isinstance(raw, str):
        candidates: list[str] = _SPLIT_RE.split(raw)
    elif isinstance(raw, (list, tuple)):
        candidates = [item for item in raw if isinstance(item, str)]
    else:
        return []
    out: list[str] = []
    for item in candidates:
        token = _clip(item, limit)
        if token and token.lower() not in {value.lower() for value in out}:
            out.append(token)
        if len(out) >= max_items:
            break
    return out


def _keywords(*texts: str) -> list[str]:
    """从若干段文本里抽确定性的中文二元组关键词（无 LLM、无词典，纯字窗口）。

    只做一件事：把连续汉字切成相邻两字窗口，丢掉含虚词/代词的窗口，按出现顺序
    去重后取前几个。它显然不是「最好的关键词」，但**可解释、可复现、零依赖**——
    项目的唤起词本来就该来自用户自己说过的字，而不是模型猜的词。
    """
    out: list[str] = []
    seen: set[str] = set()
    for text in texts:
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


def _summary_text(text: str) -> str:
    """把用户那句话压成单行摘要（≤ :data:`_SUMMARY_MAX` 字）。"""
    return " ".join(str(text or "").split())[:_SUMMARY_MAX]


# --------------------------------------------------------------------------- #
# 数据模型：归一、读写、淘汰
# --------------------------------------------------------------------------- #


def _default_state() -> dict:
    """全新用户的初始档案：没有活跃项目、没有任何条目。"""
    return {"active_project_id": "", "projects": {}}


def _norm_records(raw: object) -> list[dict]:
    """把「已拍板 / 已否决」归一成 ``[{text, reason, at}]``（同文本去重、保序）。"""
    out: list[dict] = []
    if not isinstance(raw, (list, tuple)):
        return out
    seen: set[str] = set()
    for item in raw:
        if isinstance(item, str):
            text, reason, at = item, "", ""
        elif isinstance(item, dict):
            text = _clip(item.get("text"), _ITEM_MAX)
            reason = _clip(item.get("reason"), _REASON_MAX)
            at = str(item.get("at") or "").strip()
        else:
            continue
        text = _clip(text, _ITEM_MAX)
        if not text or text.lower() in seen:
            continue
        seen.add(text.lower())
        out.append({"text": text, "reason": reason, "at": at})
    return out


def _norm_questions(raw: object) -> list[dict]:
    """把「待定」归一成 ``[{id, text, at, resolved_at}]``（同文本去重、保序）。"""
    out: list[dict] = []
    if not isinstance(raw, (list, tuple)):
        return out
    seen: set[str] = set()
    for item in raw:
        if isinstance(item, str):
            text, at, resolved = item, "", ""
            question_id = ""
        elif isinstance(item, dict):
            text = item.get("text")
            at = str(item.get("at") or "").strip()
            resolved = str(item.get("resolved_at") or "").strip()
            question_id = str(item.get("id") or "").strip()
        else:
            continue
        text = _clip(text, _ITEM_MAX)
        if not text or text.lower() in seen:
            continue
        seen.add(text.lower())
        out.append({
            "id": question_id or uuid4().hex[:8],
            "text": text,
            "at": at,
            "resolved_at": resolved,
        })
    return out


def _norm_glossary(raw: object) -> list[dict]:
    """把概念词典归一成 ``[{term, definition, aliases, updated_at}]``。

    去重键是 ``term.lower()``：同一个词只留一条，后写的覆盖前面（词典就是「以最新
    定下的意思为准」）。空词条/空释义直接丢弃——它们既命中不了也解释不了。
    """
    out: list[dict] = []
    if not isinstance(raw, (list, tuple)):
        return out
    index: dict[str, int] = {}
    for item in raw:
        if not isinstance(item, dict):
            continue
        term = _clip(item.get("term"), _TERM_MAX)
        definition = _clip(item.get("definition"), _DEFINITION_MAX)
        if not term or not definition:
            continue
        entry = {
            "term": term,
            "definition": definition,
            "aliases": _norm_list(item.get("aliases"), _ALIAS_MAX, _ALIASES_MAX),
            "updated_at": str(item.get("updated_at") or "").strip(),
        }
        key = term.lower()
        if key in index:
            out[index[key]] = entry
        else:
            index[key] = len(out)
            out.append(entry)
    return out


def _normalize_project(project_id: str, raw: object) -> dict | None:
    """把一条磁盘上的项目归一成标准形状；不合法返回 ``None``（丢弃而不是抛错）。

    存储层是插件私有 kv，历史数据/人工写入都可能出现畸形条目——一条坏项目不该
    让工具、provider、面板三处一起失效，所以这里「读时净化」。
    """
    if not isinstance(raw, dict):
        return None
    name = _clip(raw.get("name"), _NAME_MAX)
    if not name:
        return None
    try:
        streak = max(0, int(raw.get("drift_streak") or 0))
    except (TypeError, ValueError):
        streak = 0
    return {
        "id": str(raw.get("id") or project_id or "").strip() or uuid4().hex[:8],
        "name": name,
        "goal": _clip(raw.get("goal"), _GOAL_MAX),
        "keywords": _norm_list(raw.get("keywords"), _KEYWORD_MAX, _KEYWORDS_MAX),
        "decisions": _norm_records(raw.get("decisions")),
        "rejected": _norm_records(raw.get("rejected")),
        "open_questions": _norm_questions(raw.get("open_questions")),
        "glossary": _norm_glossary(raw.get("glossary")),
        "drift_streak": streak,
        "last_drift_reason": _clip(raw.get("last_drift_reason"), _REASON_MAX),
        "updated_at": str(raw.get("updated_at") or "").strip(),
    }


def _load_state(ctx, user_id: str, *, strict: bool = False) -> dict:
    """读该用户的整份档案（坏条目在读取时被净化丢弃；strict=True 时读失败抛错防覆盖）。"""
    state = _default_state()
    if ctx is None or not user_id:
        return state
    try:
        raw = ctx.storage.get(user_id, _STATE_KEY, None)
    except DatabaseLockedError:
        raise
    except Exception:
        if strict:
            raise
        logger.debug("[共创项目] 档案读取失败（按空档案继续）")
        return state
    if not isinstance(raw, dict):
        return state
    raw_projects = raw.get("projects")
    if isinstance(raw_projects, dict):
        for project_id, item in raw_projects.items():
            project = _normalize_project(str(project_id), item)
            if project is not None:
                state["projects"][project["id"]] = project
    active = str(raw.get("active_project_id") or "").strip()
    state["active_project_id"] = active if active in state["projects"] else ""
    return state


def _save_state(ctx, user_id: str, state: dict) -> None:
    """写回整份档案（kv 是「一份档案」而不是「一条记录」，故整体覆盖）。"""
    if ctx is None:
        raise RuntimeError("插件上下文未就绪")
    ctx.storage.set(user_id, _STATE_KEY, dict(state))


def _active_project(state: dict) -> dict | None:
    """当前活跃项目（没有 / 已失效一律返回 ``None``）。"""
    project_id = str(state.get("active_project_id") or "")
    if not project_id:
        return None
    project = state.get("projects", {}).get(project_id)
    return project if isinstance(project, dict) else None


def _new_project(name: str, goal: str, now_iso: str) -> dict:
    """按 ``create`` 的参数造一条新项目（关键词由 name + goal 确定性抽取）。"""
    return {
        "id": uuid4().hex[:8],
        "name": name,
        "goal": goal,
        "keywords": _keywords(name, goal),
        "decisions": [],
        "rejected": [],
        "open_questions": [],
        "glossary": [],
        "drift_streak": 0,
        "last_drift_reason": "",
        "updated_at": now_iso,
    }


def _evict_projects(state: dict, limit: int) -> None:
    """超 ``limit`` 时淘汰**非活跃且** ``updated_at`` 最旧的项目。

    活跃项目永远不淘汰（哪怕它是全场最旧的）：用户此刻正在做的就是它，删掉它等于
    在用户眼皮底下把当前工作丢掉。只有一个项目且它就是活跃项目时直接放弃淘汰。
    """
    projects = state.get("projects")
    if not isinstance(projects, dict):
        return
    active = str(state.get("active_project_id") or "")
    while len(projects) > limit:
        candidates = [(pid, record) for pid, record in projects.items() if pid != active]
        if not candidates:
            return
        oldest_id, _record = min(
            candidates, key=lambda pair: str((pair[1] or {}).get("updated_at") or ""))
        projects.pop(oldest_id, None)


def _evict_glossary(project: dict, limit: int) -> None:
    """超 ``limit`` 时按 ``updated_at`` 淘汰最旧的词条（保留其余词条的相对顺序）。"""
    glossary = project.get("glossary")
    if not isinstance(glossary, list):
        return
    while len(glossary) > limit:
        oldest = min(
            range(len(glossary)),
            key=lambda i: (str(glossary[i].get("updated_at") or ""), i),
        )
        glossary.pop(oldest)


# --------------------------------------------------------------------------- #
# 匹配与摘要
# --------------------------------------------------------------------------- #


def _glossary_hits(project: dict, text: str) -> list[dict]:
    """命中概念词典的条目：``text`` 含某条的 ``term`` 或任一 ``aliases``。

    命中数相同时按最近更新优先——同一句话里，「她刚澄清过的那条」比三个月前的
    更该被想起来；吃书防线要拦的是**此刻**的意思漂移。
    """
    needle = str(text or "").strip().lower()
    if not needle:
        return []
    scored: list[tuple[int, dict]] = []
    for entry in project.get("glossary") or []:
        score = 0
        term = str(entry.get("term") or "").strip().lower()
        if term and term in needle:
            score += 1
        for alias in entry.get("aliases") or []:
            token = str(alias or "").strip().lower()
            if token and token in needle:
                score += 1
        if score > 0:
            scored.append((score, entry))
    if not scored:
        return []
    scored.sort(key=lambda pair: str(pair[1].get("updated_at") or ""), reverse=True)
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [entry for _score, entry in scored]


def _project_hit(project: dict, text: str) -> bool:
    """``text`` 是否命中项目名或项目关键词（档案相关性的硬判据）。"""
    needle = str(text or "").strip().lower()
    if not needle:
        return False
    name = str(project.get("name") or "").strip().lower()
    if name and name in needle:
        return True
    for keyword in project.get("keywords") or []:
        token = str(keyword or "").strip().lower()
        if token and token in needle:
            return True
    return False


def _archive_hit(project: dict, text: str) -> bool:
    """这一轮是否在谈「设定 / 目标 / 决定」这类需要档案兜底的话题。"""
    return _project_hit(project, text) or _match(text, _ARCHIVE_CUES)


def _open_questions(project: dict) -> list[dict]:
    """尚未解决的待定项（``resolved_at`` 非空的不再算待定）。"""
    return [item for item in project.get("open_questions") or []
            if not str(item.get("resolved_at") or "").strip()]


def _find_project(state: dict, project_id: str = "", name: str = "") -> dict | None:
    """按 id（精确）或名字（精确 → 包含）查项目；都查不到返回 ``None``。"""
    projects = state.get("projects") or {}
    needle_id = str(project_id or "").strip()
    if needle_id:
        found = projects.get(needle_id)
        return found if isinstance(found, dict) else None
    needle_name = str(name or "").strip().lower()
    if not needle_name:
        return None
    for record in projects.values():
        if str(record.get("name") or "").strip().lower() == needle_name:
            return record
    for record in projects.values():
        if needle_name in str(record.get("name") or "").strip().lower():
            return record
    return None


def _format_project(project: dict, *, active: bool) -> str:
    """一条项目的多行摘要（工具回执用，不出现内部字段名）。"""
    head = f"📁 {project['name']}（{project['id']}）"
    if active:
        head += " · 当前活跃"
    lines = [head]
    lines.append(f"目标：{project.get('goal') or '（还没写目标）'}")
    if project.get("keywords"):
        lines.append(f"唤起词：{'、'.join(project['keywords'])}")
    decisions = project.get("decisions") or []
    rejected = project.get("rejected") or []
    questions = _open_questions(project)
    glossary = project.get("glossary") or []
    lines.append(
        f"已拍板 {len(decisions)} 条 / 已否决 {len(rejected)} 条 / "
        f"待定 {len(questions)} 条 / 词典 {len(glossary)} 条")
    for record in decisions[-_PANEL_RECENT:]:
        suffix = f"（{record['reason']}）" if record.get("reason") else ""
        lines.append(f"· 已拍板：{record['text']}{suffix}")
    for record in rejected[-_PANEL_RECENT:]:
        suffix = f"（{record['reason']}）" if record.get("reason") else ""
        lines.append(f"· 已否决：{record['text']}{suffix}")
    for question in questions[-_PANEL_RECENT:]:
        lines.append(f"· 待定：{question['text']}（{question['id']}）")
    for entry in glossary[-_PANEL_RECENT:]:
        lines.append(f"· 词典「{entry['term']}」：{entry['definition']}")
    streak = int(project.get("drift_streak") or 0)
    if streak:
        reason = project.get("last_drift_reason") or ""
        lines.append(f"跑偏：连续偏离 {streak} 轮" + (f"（最近一次：{reason}）" if reason else ""))
    else:
        lines.append("跑偏：正常")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# 工具：project_manage
# --------------------------------------------------------------------------- #


async def project_manage(action: str, name: str = "", goal: str = "",
                         item: str = "", reason: str = "",
                         project_id: str = "") -> str:
    """共创项目档案的唯一写入口：建项目 / 切换 / 收档 / 记拍板否决待定 / 查。"""
    ctx = _CTX
    if ctx is None:
        return tool_failure("（插件上下文未就绪，请重载插件或重启后端）")
    act = str(action or "").strip().lower()
    if act not in _PROJECT_ACTIONS:
        return tool_failure(
            f"（action 不支持: {act or '(空)'}，可选 {' / '.join(_PROJECT_ACTIONS)}）")
    user_id = str(current_user_id.get() or "")
    if not user_id:
        return tool_failure("（缺少用户身份，无法管理共创项目）")

    values = _cfg(ctx)
    now_iso = _now().isoformat(timespec="seconds")
    if act in ("list", "get"):
        state = _load_state(ctx, user_id)
        projects = state["projects"]
        if act == "list":
            if not projects:
                return "还没有任何共创项目（用 action=create + name + goal 开一个）"
            active_id = state["active_project_id"]
            lines = [f"📚 共创项目共 {len(projects)} 个"
                     + (f"，当前活跃：{projects[active_id]['name']}" if active_id else "，当前没有活跃项目")]
            for record in projects.values():
                mark = "[活跃] " if record["id"] == active_id else ""
                lines.append(
                    f"- {mark}{record['name']}（{record['id']}）目标：{record.get('goal') or '（空）'}"
                    f" · 拍板 {len(record.get('decisions') or [])}"
                    f" / 否决 {len(record.get('rejected') or [])}"
                    f" / 待定 {len(_open_questions(record))}"
                    f" / 词典 {len(record.get('glossary') or [])}")
            return "\n".join(lines)

        target = _find_project(state, project_id, name) or _active_project(state)
        if target is None:
            return tool_failure("（没有匹配的项目，也没有活跃项目；可先 action=create）")
        return _format_project(target, active=target["id"] == state["active_project_id"])

    with _STORAGE_LOCK:
        state = _load_state(ctx, user_id, strict=True)
        projects = state["projects"]

        if act == "create":
            clean_name = _clip(name, _NAME_MAX)
            clean_goal = _clip(goal, _GOAL_MAX)
            if not clean_name:
                return tool_failure("（create 需要 name：一句话的项目名）")
            if not clean_goal:
                return tool_failure("（create 需要 goal：这个项目要一起做成什么）")
            project = _new_project(clean_name, clean_goal, now_iso)
            projects[project["id"]] = project
            state["active_project_id"] = project["id"]
            _evict_projects(state, values["max_projects"])
            _save_state(ctx, user_id, state)
            return f"✅ 已开新项目并设为活跃\n{_format_project(project, active=True)}"

        if act == "switch":
            target = _find_project(state, project_id, name)
            if target is None:
                return tool_failure(
                    f"（没找到要切换的项目：{project_id or name or '(未给 id/name)'}）")
            target["updated_at"] = now_iso
            state["active_project_id"] = target["id"]
            _save_state(ctx, user_id, state)
            return f"✅ 已切换到项目「{target['name']}」\n{_format_project(target, active=True)}"

        project = _active_project(state)
        if project is None:
            return tool_failure("（当前没有活跃项目：先 action=create 或 action=switch）")

        if act == "archive":
            state["active_project_id"] = ""
            _save_state(ctx, user_id, state)
            return f"✅ 已收起项目「{project['name']}」（档案保留，可随时 action=switch 回来）"

        if act == "reset_drift":
            project["drift_streak"] = 0
            project["last_drift_reason"] = ""
            project["updated_at"] = now_iso
            _save_state(ctx, user_id, state)
            return f"✅ 已把「{project['name']}」的跑偏计数清零（回到原定目标）"

        clean_item = _clip(item, _ITEM_MAX)
        if not clean_item:
            return tool_failure(f"（{act} 需要 item：要记下的那条内容）")
        clean_reason = _clip(reason, _REASON_MAX)

        if act in ("add_decision", "add_rejected"):
            bucket = project["decisions"] if act == "add_decision" else project["rejected"]
            label = "已拍板" if act == "add_decision" else "已否决"
            existing = {str(entry.get("text") or "").strip().lower() for entry in bucket}
            if clean_item.lower() in existing:
                return f"✅ 这条早就记下了（{label}），没有重复堆叠：{clean_item}"
            bucket.append({"text": clean_item, "reason": clean_reason, "at": now_iso})
            project["updated_at"] = now_iso
            _save_state(ctx, user_id, state)
            suffix = f"（{clean_reason}）" if clean_reason else ""
            return f"✅ 已记下{label}：{clean_item}{suffix}\n项目「{project['name']}」共 {len(bucket)} 条"

        if act == "add_question":
            existing = {str(entry.get("text") or "").strip().lower()
                        for entry in project.get("open_questions") or []}
            if clean_item.lower() in existing:
                return f"✅ 这条待定早就记下了，没有重复堆叠：{clean_item}"
            project["open_questions"].append(
                {"id": uuid4().hex[:8], "text": clean_item, "at": now_iso, "resolved_at": ""})
            project["updated_at"] = now_iso
            _save_state(ctx, user_id, state)
            return f"✅ 已记下待定：{clean_item}"

        # act == "resolve_question"
        needle = clean_item.lower()
        target = None
        for entry in project.get("open_questions") or []:
            if str(entry.get("id") or "") == clean_item:
                target = entry
                break
        if target is None:
            for entry in project.get("open_questions") or []:
                if needle in str(entry.get("text") or "").strip().lower():
                    target = entry
                    break
        if target is None:
            return tool_failure(f"（没有匹配的待定项：{clean_item}）")
        if str(target.get("resolved_at") or "").strip():
            return f"✅ 这条待定早就解决了：{target['text']}"
        target["resolved_at"] = now_iso
        project["updated_at"] = now_iso
        _save_state(ctx, user_id, state)
        remaining = len(_open_questions(project))
        return f"✅ 已解决待定：{target['text']}（还剩 {remaining} 条待定）"


# --------------------------------------------------------------------------- #
# 工具：glossary_manage
# --------------------------------------------------------------------------- #


async def glossary_manage(action: str, term: str = "", definition: str = "",
                          aliases: str = "") -> str:
    """当前活跃项目的私人概念词典：收录/更新、删除、查看（防吃书）。"""
    ctx = _CTX
    if ctx is None:
        return tool_failure("（插件上下文未就绪，请重载插件或重启后端）")
    act = str(action or "").strip().lower()
    if act not in _GLOSSARY_ACTIONS:
        return tool_failure(
            f"（action 不支持: {act or '(空)'}，可选 {' / '.join(_GLOSSARY_ACTIONS)}）")
    user_id = str(current_user_id.get() or "")
    if not user_id:
        return tool_failure("（缺少用户身份，无法管理概念词典）")

    values = _cfg(ctx)
    now_iso = _now().isoformat(timespec="seconds")
    if act == "list":
        state = _load_state(ctx, user_id)
        project = _active_project(state)
        if project is None:
            return tool_failure("（当前没有活跃项目：先用 project_manage action=create 开一个）")
        glossary = project.setdefault("glossary", [])
        if not glossary:
            return f"「{project['name']}」的概念词典还是空的（用 action=upsert 收录）"
        lines = [f"📖 「{project['name']}」概念词典（共 {len(glossary)} 条）"]
        for entry in glossary:
            alias = "、".join(entry.get("aliases") or [])
            suffix = f"（别名：{alias}）" if alias else ""
            lines.append(f"- {entry['term']}{suffix}：{entry['definition']}")
        return "\n".join(lines)

    with _STORAGE_LOCK:
        state = _load_state(ctx, user_id, strict=True)
        project = _active_project(state)
        if project is None:
            return tool_failure("（当前没有活跃项目：先用 project_manage action=create 开一个）")

        glossary = project.setdefault("glossary", [])
        clean_term = _clip(term, _TERM_MAX)
        if not clean_term:
            return tool_failure(f"（{act} 需要 term：要收录/删除的那个说法）")

        if act == "remove":
            needle = clean_term.lower()
            for index, entry in enumerate(glossary):
                if str(entry.get("term") or "").strip().lower() == needle:
                    removed = glossary.pop(index)
                    project["updated_at"] = now_iso
                    _save_state(ctx, user_id, state)
                    return f"✅ 已从概念词典删掉「{removed['term']}」"
            return tool_failure(f"（概念词典里没有「{clean_term}」）")

        clean_definition = _clip(definition, _DEFINITION_MAX)
        if not clean_definition:
            return tool_failure("（upsert 需要 definition：这个词在你们这里到底指什么）")
        fresh_aliases = _norm_list(aliases, _ALIAS_MAX, _ALIASES_MAX)

        for entry in glossary:
            if str(entry.get("term") or "").strip().lower() == clean_term.lower():
                entry["term"] = clean_term
                entry["definition"] = clean_definition
                if fresh_aliases:  # 没给新别名就保留旧的：改释义不该顺手清空唤起条件
                    entry["aliases"] = fresh_aliases
                entry["updated_at"] = now_iso
                project["updated_at"] = now_iso
                _evict_glossary(project, values["max_glossary_items"])
                _save_state(ctx, user_id, state)
                alias = "、".join(entry.get("aliases") or [])
                suffix = f"（别名：{alias}）" if alias else ""
                return f"✅ 已更新概念「{entry['term']}」{suffix}：{entry['definition']}"

        entry = {
            "term": clean_term,
            "definition": clean_definition,
            "aliases": fresh_aliases,
            "updated_at": now_iso,
        }
        glossary.append(entry)
        project["updated_at"] = now_iso
        _evict_glossary(project, values["max_glossary_items"])
        _save_state(ctx, user_id, state)
        alias = "、".join(fresh_aliases)
        suffix = f"（别名：{alias}）" if alias else ""
        return f"✅ 已收录概念「{entry['term']}」{suffix}：{entry['definition']}"


# --------------------------------------------------------------------------- #
# 轮后钩子：确定性规则提取（零 LLM、零出网、不阻塞）
# --------------------------------------------------------------------------- #


def _handle_turn(summary) -> None:
    """一轮**提交完成之后**做确定性提取：拍板/否决沉淀 + 跑偏计数。

    五道闸门按代价从低到高排：配置关 → 自动提取关 → mock 轮 → 无 user_id →
    无活跃项目。``mock`` 轮（没有模型的降级回复）一律跳过：那一刻用户并没有真的
    拍板什么，写进档案等于给档案造假。

    跑偏计数与拍板沉淀是**两条独立的判定**（一句话既可能是拍板也可能是新分支），
    但跑偏方向内部是互斥的优先级：偏离 > 回正 > 相关（回落一格）。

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
        text = str(getattr(summary, "text", "") or "").strip()
        if not user_id or not text:
            return

        with _STORAGE_LOCK:
            state = _load_state(ctx, user_id, strict=True)
            project = _active_project(state)
            if project is None:
                return

            now_iso = _now().isoformat(timespec="seconds")
            digest = _summary_text(text)
            if not digest:
                return
            changed = False

            # 1) 拍板 / 否决沉淀（自动去重：同一句话重复说不会堆第二条）
            if _match(text, _DECISION_CUES):
                existing = {str(entry.get("text") or "").strip().lower()
                            for entry in project["decisions"]}
                if digest.lower() not in existing:
                    project["decisions"].append({"text": digest, "reason": "", "at": now_iso})
                    changed = True
            if _match(text, _REJECT_CUES):
                existing = {str(entry.get("text") or "").strip().lower()
                            for entry in project["rejected"]}
                if digest.lower() not in existing:
                    project["rejected"].append({"text": digest, "reason": "", "at": now_iso})
                    changed = True

            # 2) 防跑偏追踪
            if _match(text, _DRIFT_CUES):
                streak = int(project.get("drift_streak") or 0) + 1
                project["drift_streak"] = streak
                project["last_drift_reason"] = _clip(digest, _REASON_MAX)
                changed = True
            elif _match(text, _RECENTER_CUES):
                if int(project.get("drift_streak") or 0) != 0:
                    project["drift_streak"] = 0
                    project["last_drift_reason"] = ""
                    changed = True
            elif _archive_hit(project, text) or _glossary_hits(project, text):
                # 这一轮在谈本项目（项目名/关键词/设定类词）或提到了词典里定过的说法：
                # 说明方向盘还在原轨道上，偏离计数回落一格（不清零——清零只认明确回正）。
                streak = int(project.get("drift_streak") or 0)
                if streak > 0:
                    project["drift_streak"] = max(0, streak - 1)
                    changed = True

            if changed:
                project["updated_at"] = now_iso
                _save_state(ctx, user_id, state)
    except Exception:
        logger.exception("[共创项目] 轮后提取失败（跳过本轮）")


# --------------------------------------------------------------------------- #
# 语境 provider：只在真的命中时贡献一段提示
# --------------------------------------------------------------------------- #


class CocreationProjectsContextProvider:
    """项目档案 / 概念词典 / 跑偏守护的语境 provider。

    形状与 ``UnifiedContextAssembler._call_provider`` 的鸭子类型契约对齐：优先走
    关键字调用的 ``provide``，所以这里给 ``text`` 默认值——老调用方只传 ``user_id``
    也能存活。

    **无活跃项目 / 零命中且未达跑偏阈值时返回 ``None``** 是本类最重要的契约：这条
    提示占的是上下文预算，不该在九成的普通闲聊里白花。命中不上的那一轮，本插件对
    prompt 的贡献恰好是零 token。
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
            state = _load_state(ctx, str(user_id or ""))
            project = _active_project(state)
            if project is None:
                return None

            needle = str(text or "").strip()
            hits = _glossary_hits(project, needle) if needle else []
            related = _archive_hit(project, needle) if needle else False
            streak = int(project.get("drift_streak") or 0)
            drifting = streak >= values["drift_threshold"]
            if not hits and not related and not drifting:
                return None

            lines: list[str] = [_PROVIDER_HEADER]
            if hits:
                lines.append("下面这些说法是你们自己定过的，按原意用，别写成别的意思：")
                for entry in hits[:3]:
                    alias = "、".join(entry.get("aliases") or [])
                    suffix = f"（也叫：{alias}）" if alias else ""
                    lines.append(f"- 「{entry['term']}」{suffix} = {entry['definition']}")
            if related:
                lines.append(f"- 项目「{project['name']}」的目标：{project['goal'] or '（未写）'}")
                decisions = project.get("decisions") or []
                rejected = project.get("rejected") or []
                questions = _open_questions(project)
                for record in decisions[-_INJECT_RECENT:]:
                    lines.append(f"- 已拍板（不要推翻）：{record['text']}")
                for record in rejected[-_INJECT_RECENT:]:
                    lines.append(f"- 已否决（别再提）：{record['text']}")
                for question in questions[-_INJECT_RECENT:]:
                    lines.append(f"- 还待定：{question['text']}")
            if drifting:
                reason = project.get("last_drift_reason") or ""
                recent = f"（最近一次是「{reason}」）" if reason else ""
                goal = project.get("goal") or "原定目标"
                lines.append(
                    f"⚠️ 已经连续 {streak} 轮偏离初衷{recent}。先确认一下：是回到「{goal}」，"
                    f"还是用 project_manage 明确改成新方向？别两边都含糊地继续写。")
            return "\n".join(lines)
        except Exception:
            logger.debug("[共创项目] 语境 provider 失败（本轮不注入）")
            return None


# --------------------------------------------------------------------------- #
# 服务实现（供其它插件经 ctx.service("cocreation_projects") 只读消费）
# --------------------------------------------------------------------------- #


class CocreationProjectsService:
    """``cocreation_projects`` 服务的实现：**只读**查询面。

    刻意不提供写方法：档案的写入口只有两个工具（模型用）与轮后钩子（确定性规则）。
    服务是给别的插件「看一眼现在是什么状态」用的，多开一条写路径就多一处规则分叉。

    返回值一律是**拷贝**：调用方改手里的 dict 不该悄悄改掉磁盘上的档案。
    """

    def __init__(self, ctx=None) -> None:
        self._ctx = ctx

    def _project(self, user_id: str) -> dict | None:
        state = _load_state(self._ctx, str(user_id or ""))
        return _active_project(state)

    def get_active_project(self, user_id: str) -> dict | None:
        """当前活跃项目（没有则 ``None``）。"""
        project = self._project(user_id)
        return dict(project) if project is not None else None

    def list_projects(self, user_id: str) -> list[dict]:
        """该用户的全部项目（写入顺序；含 id / 名称 / 目标与各类计数）。"""
        state = _load_state(self._ctx, str(user_id or ""))
        active_id = state.get("active_project_id") or ""
        out: list[dict] = []
        for record in (state.get("projects") or {}).values():
            out.append({
                "id": record["id"],
                "name": record["name"],
                "goal": record["goal"],
                "keywords": list(record.get("keywords") or []),
                "decisions": len(record.get("decisions") or []),
                "rejected": len(record.get("rejected") or []),
                "open_questions": len(_open_questions(record)),
                "glossary": len(record.get("glossary") or []),
                "drift_streak": int(record.get("drift_streak") or 0),
                "active": record["id"] == active_id,
            })
        return out

    def match_glossary(self, user_id: str, text: str) -> list[dict]:
        """``text`` 命中的词典条目（零命中返回空列表；按命中数 → 更新时间排序）。"""
        project = self._project(user_id)
        if project is None:
            return []
        return [dict(entry) for entry in _glossary_hits(project, text)]

    def get_drift_status(self, user_id: str) -> dict:
        """跑偏状态：``{active, streak, reason, threshold, drifting}``（无项目时 active=False）。"""
        values = _cfg(self._ctx)
        threshold = int(values["drift_threshold"])
        project = self._project(user_id)
        if project is None:
            return {"active": False, "streak": 0, "reason": "",
                    "threshold": threshold, "drifting": False}
        streak = int(project.get("drift_streak") or 0)
        return {
            "active": True,
            "streak": streak,
            "reason": str(project.get("last_drift_reason") or ""),
            "threshold": threshold,
            "drifting": streak >= threshold,
        }


# --------------------------------------------------------------------------- #
# 管理面板：当前活跃项目 + 词典 + 跑偏状态（只读）
# --------------------------------------------------------------------------- #


def _panel_provider() -> list[dict]:
    """面板数据源：活跃项目的目标 / 拍板 / 否决 / 待定 / 跑偏 / 词典清单。

    走 ``current_user_id`` 而不是把 user_id 记在 provider 签名上：面板 provider 的
    契约是「无参可调用」，用户身份由请求上下文提供（``render_panel`` 会带上
    contextvars 快照）。
    """
    try:
        user_id = str(current_user_id.get() or "")
    except Exception:
        user_id = ""
    state = _load_state(_CTX, user_id)
    project = _active_project(state)
    if project is None:
        return [{
            "title": "还没有进行中的共创项目",
            "subtitle": "对她说一个项目名和目标，或让模型调用 project_manage(action=\"create\")",
            "meta": "",
        }]

    values = _cfg(_CTX)
    items: list[dict] = [{
        "title": f"目标「{project['name']}」",
        "subtitle": project.get("goal") or "（还没写目标）",
        "meta": str(project.get("updated_at") or "")[:10],
    }]
    for record in (project.get("decisions") or [])[-_PANEL_RECENT:]:
        items.append({
            "title": f"已拍板：{record['text']}",
            "subtitle": record.get("reason") or "",
            "meta": str(record.get("at") or "")[:10],
        })
    for record in (project.get("rejected") or [])[-_PANEL_RECENT:]:
        items.append({
            "title": f"已否决：{record['text']}",
            "subtitle": record.get("reason") or "",
            "meta": str(record.get("at") or "")[:10],
        })
    for question in _open_questions(project)[-_PANEL_RECENT:]:
        items.append({
            "title": f"待定：{question['text']}",
            "subtitle": "",
            "meta": str(question.get("at") or "")[:10],
        })

    streak = int(project.get("drift_streak") or 0)
    threshold = int(values["drift_threshold"])
    if streak >= threshold:
        items.append({
            "title": f"跑偏守护：已连续偏离 {streak} 轮（阈值 {threshold}）",
            "subtitle": f"最近一次：{project.get('last_drift_reason') or '（未记录）'}",
            "meta": "",
        })
    else:
        items.append({
            "title": f"跑偏守护：正常（连续偏离 {streak} 轮 / 阈值 {threshold}）",
            "subtitle": "",
            "meta": "",
        })

    for entry in project.get("glossary") or []:
        alias = "、".join(entry.get("aliases") or [])
        suffix = f"（别名：{alias}）" if alias else ""
        items.append({
            "title": f"词典·{entry['term']}{suffix}",
            "subtitle": entry["definition"],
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
            _save_state(ctx, uid, _default_state())
    except Exception:
        logger.debug("[共创项目] 用户重置清理失败（跳过）")


# --------------------------------------------------------------------------- #
# 插件入口
# --------------------------------------------------------------------------- #


def register(ctx=None) -> None:
    """登记全部能力：2 个工具 + 1 个服务 + 轮后钩子 + 语境 provider + 1 块面板。

    全部走插件基建的注册面（``ToolRegistry`` / ``ctx.provide`` / ``ctx.on_after_turn``
    / ``ctx.register_context_provider`` / ``ctx.register_panel``），所以卸载或重载时
    ``cleanup_plugin`` 会一起摘掉——插件自己不需要写任何 teardown。

    ``ctx is None``（无参 register / 单文件脚本场景）时只注册工具：工具是「本插件的
    产出」，而服务、钩子、面板都依附于插件运行期，缺上下文就该干脆不登记。
    """
    global _CTX
    _CTX = ctx

    ToolRegistry.register_func(
        name="project_manage",
        description=(
            "共创项目档案的唯一写入口。action=create（需要 name + goal，新建并设为活跃）/ "
            "switch（按 project_id 或 name 切换活跃项目）/ archive（收起当前活跃项目）/ "
            "add_decision / add_rejected / add_question（item 必填，reason 可选）/ "
            "resolve_question（item 传待定项 id 或文字片段）/ reset_drift（跑偏计数清零）/ "
            "list / get。拍板与改向前先查档，别把已经否决过的方案再提一遍"
        ),
        func=project_manage,
        owner=_SERVICE_NAME,
        input_schema={
            "type": "object",
            "properties": {
                "action": {"type": "string",
                           "description": "create / switch / archive / add_decision / "
                                          "add_rejected / add_question / resolve_question / "
                                          "reset_drift / list / get"},
                "name": {"type": "string", "description": "项目名（create 必填；switch 可按名切）"},
                "goal": {"type": "string", "description": "项目目标（create 必填）"},
                "item": {"type": "string",
                         "description": "要记下的那条内容（拍板/否决/待定/待解决项）"},
                "reason": {"type": "string", "description": "为什么这么定（可选）"},
                "project_id": {"type": "string", "description": "项目 id（switch/get 精确定位）"},
            },
            "required": ["action"],
        },
        category="write",
        danger_level="normal",
        needs_confirm=False,
    )

    ToolRegistry.register_func(
        name="glossary_manage",
        description=(
            "当前活跃共创项目的私人概念词典（防吃书）：action=upsert 收录/更新一个说法的"
            "准确含义（term + definition，aliases 用逗号分隔），action=remove 删除，"
            "action=list 查看。同一个说法只有一个意思——用户澄清过就立刻收录"
        ),
        func=glossary_manage,
        owner=_SERVICE_NAME,
        input_schema={
            "type": "object",
            "properties": {
                "action": {"type": "string", "description": "upsert / remove / list"},
                "term": {"type": "string", "description": "术语/说法（upsert、remove 必填）"},
                "definition": {"type": "string",
                               "description": "这个词在你们这里到底指什么（upsert 必填）"},
                "aliases": {"type": "string",
                            "description": "别名，逗号/顿号/空格分隔（最多 6 个）"},
            },
            "required": ["action"],
        },
        category="write",
        danger_level="normal",
        needs_confirm=False,
    )

    if ctx is None:
        return

    ctx.provide(_SERVICE_NAME, CocreationProjectsService(ctx))
    ctx.on_after_turn(_handle_turn)
    ctx.register_context_provider(CocreationProjectsContextProvider(ctx))
    ctx.register_panel(
        _PANEL_ID, "共创项目与词典", _panel_provider, kind="list",
        description="当前活跃共创项目档案、概念词典与防跑偏状态",
    )
    ctx.on_event(UserResetRequested, _on_user_reset)


__all__ = [
    "CocreationProjectsContextProvider",
    "CocreationProjectsService",
    "glossary_manage",
    "project_manage",
    "register",
]
