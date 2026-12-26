# -*- coding: utf-8 -*-
"""目录插件包：技能检索与加载（``plugins/skill/``）。

两个工具（对标 Harness 的 skill 工具）：

- ``skill_search``：按关键词检索技能目录，返回名称与描述
- ``skill_load``：按名称加载技能全文，注入当前对话上下文

技能本身仍由 ``backend/skills`` 承载（``skills/*.md`` + frontmatter）——本插件
只做"检索 / 加载"这一层工具面，**不改也不搬**技能目录。

manifest 提供的 ``config_schema``：

- ``max_results``：检索最多返回条数（默认 20）。对「命中」与「无匹配列出全部」
  两条分支同时生效；超出时末尾追加 ``…（共 N 个，仅显示前 M）``，让模型知道
  还有没看到的技能，而不是以为技能库就这么大；
- ``fallback_list_all``：无匹配时是否列出全部技能（默认 true）。历史上这条兜底
  是为了避免 LLM 误判"技能库为空"；技能库变大后它可以关掉以省 token，关掉时
  返回 ``（未找到与查询匹配的技能）``——这是**正常的空结果**，不是执行失败。

两项都实时读（面板改完下一次调用即生效，不重载插件）。
"""
from __future__ import annotations

from backend.skills import load_catalog
from backend.tools.base import ToolRegistry, tool_failure

#: 注入的插件上下文（配置读取用；None = 只有内置默认值可用）。
_ctx = None

_DEFAULT_MAX_RESULTS = 20
_MAX_RESULTS_MIN = 5
_MAX_RESULTS_MAX = 100
_DEFAULT_FALLBACK_LIST_ALL = True


def _cfg(key: str, default):
    """实时读一个插件配置项；无 ctx / 任何异常都回退 default。"""
    ctx = _ctx
    if ctx is None:
        return default
    try:
        return ctx.config.get(key, default)
    except Exception:  # noqa: BLE001 - 配置面不可用不许拖垮工具
        return default


def _max_results() -> int:
    """检索最多返回条数；类型不对回退默认，越界夹到 manifest 声明的上下界。"""
    raw = _cfg("max_results", _DEFAULT_MAX_RESULTS)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return _DEFAULT_MAX_RESULTS
    try:
        value = int(float(raw))
    except (TypeError, ValueError, OverflowError):
        return _DEFAULT_MAX_RESULTS
    return max(_MAX_RESULTS_MIN, min(_MAX_RESULTS_MAX, value))


def _fallback_list_all() -> bool:
    """无匹配时是否列出全部技能；非布尔回退默认。"""
    value = _cfg("fallback_list_all", _DEFAULT_FALLBACK_LIST_ALL)
    return value if isinstance(value, bool) else _DEFAULT_FALLBACK_LIST_ALL


def _render(skills: list, limit: int) -> list[str]:
    """把技能列表渲染成条目（最多 ``limit`` 条，超出时末尾标注总数）。"""
    lines: list[str] = []
    for s in skills[:limit]:
        tags = ", ".join(s.triggers[:3]) if s.triggers else ""
        lines.append(f"- **{s.name}**：{s.description}" + (f"（触发词：{tags}）" if tags else ""))
    if len(skills) > limit:
        lines.append(f"…（共 {len(skills)} 个，仅显示前 {limit}）")
    return lines


def _skill_search(query: str = "") -> str:
    """按关键词检索可用技能，返回名称和描述。"""
    skills = load_catalog()
    if not skills:
        return "（暂无可用技能）"
    limit = _max_results()
    matched = skills
    if query:
        ql = query.lower()
        matched = [s for s in skills
                   if ql in s.name.lower()
                   or ql in s.description.lower()
                   or any(ql in t.lower() for t in s.triggers)]
    lines = _render(matched, limit)
    if lines:
        return "\n".join(lines)
    # 无匹配：按配置决定是否兜底列出全部（避免 LLM 误判"技能库为空"）
    if not _fallback_list_all():
        return "（未找到与查询匹配的技能）"
    lines = _render(skills, limit)
    if not lines:
        return "（暂无可用技能）"
    return "（未找到与查询匹配的技能，以下是全部可用技能）\n" + "\n".join(lines)


def _skill_load(name: str = "") -> str:
    """按名称加载技能全文。"""
    if not name:
        return tool_failure("（缺少技能名称）")
    qn = name.strip().lower()
    skills = load_catalog()
    for s in skills:
        if s.name.lower() == qn:
            return f"# {s.name}\n\n{s.description}\n\n---\n\n{s.content}"
    return tool_failure(f"（未找到技能：{name}）")


def register(ctx=None) -> None:
    """注册技能插件的 2 个工具（``owner="skill"``）并记下 ctx（配置读取用）。"""
    global _ctx
    _ctx = ctx
    ToolRegistry.register_func(
        name="skill_search",
        description="按关键词检索可用技能，返回技能名称和描述。技能是预制的专家指令模板，可以指导你更高效地完成特定类型任务",
        func=_skill_search,
        is_async=False,
        owner="skill",
        input_schema={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索关键词，不传则返回全部技能"}
            },
        },
    )
    ToolRegistry.register_func(
        name="skill_load",
        description="按名称加载技能全文，注入到当前对话上下文作为执行指导",
        func=_skill_load,
        is_async=False,
        owner="skill",
        input_schema={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "技能名称（精确匹配）"}
            },
            "required": ["name"],
        },
    )
