# -*- coding: utf-8 -*-
"""L3 路由策略：这一轮用哪个模型、要不要开工具通道、MCP 工具可见性。

从 ``backend.core.pipeline`` 抽出（Phase 1 Slice 1.5a）。本模块只做**纯判定**：
不写库、不发网络请求、不持有状态；输入是「用户这句话 + 意图 + 命中技能」，
输出是布尔值或模型名，因此每条判定都能在单测里直接跑（``test_usage_routing`` /
``test_tool_loop_trigger`` / ``test_skill_tool_channel`` 正是这么用的）。

``_needs_tool_loop`` 经 :func:`backend.orchestration.hooks.resolve` 解析：现有用例
用 ``patch("backend.core.pipeline._needs_tool_loop", return_value=...)`` 来强制/
禁用工具循环，import 期绑定会让这个 patch 静默失效。
"""
from __future__ import annotations

import re

from ..core.intent import requires_search
from ..core.log import logger
from .hooks import resolve

# D5 强模型路由：写作/代码/长文类请求走强模型（LLM_MODEL_STRONG 已配置时）
_STRONG_MODEL_RE = re.compile(
    r"帮我写|写一篇|写个|写一段|写首|写封|作文|论文|报告|方案|脚本|代码|翻译|总结|分析|"
    r"小说|诗歌|诗词|debug|code|python|java|javascript|sql|excel|ppt|markdown",
    re.IGNORECASE,
)
_STRONG_MODEL_MIN_LEN = 80  # 超过该长度的消息大概率是复杂任务


def _needs_strong_model(text: str) -> bool:
    """是否走强模型：长消息或命中写作/代码/分析类关键词（误伤代价仅是多花点 tokens）。"""
    t = (text or "").strip()
    return len(t) >= _STRONG_MODEL_MIN_LEN or bool(_STRONG_MODEL_RE.search(t))


_SEARCH_KEYS = ("搜索", "搜一下", "查一下", "帮我查", "查查", "新闻", "天气", "多少钱", "价格", "汇率", "现在几点", "最新", "今天有", "今天有没有",
                 # 天气类：与天气分支（MOOD_CITY 真实天气查询）的关键词保持一致，
                 # 否则"冷/热/下雨/温度/气温/多少度"这些常见问法会因 _needs_search 总开关未命中
                 # 而永远不触发真实天气查询（历史死代码 bug）
                 "冷", "热", "下雨", "温度", "气温", "天气预报", "多少度")


def _needs_search(text: str) -> bool:
    """是否命中需要联网搜索的内容。"""
    return requires_search(text) or any(k in text for k in _SEARCH_KEYS)


# 工具循环触发词：命中表示消息有明确的工具诉求，应走工具循环而非纯流式
# （匹配前统一 lower，英文词如 Codex/DSH 大小写不敏感）
# 只收「强工具诉求」词：泛词（打开/执行/运行/生成/代码/文件等）曾把大量普通闲聊
# 拖进工具循环，凭空多一轮非流式往返还强制工具提醒——生涩感的主要来源之一。
# 生图/搜索/回忆类诉求由 intent.need_draw/need_search/need_recall 兜底，不靠关键词。
_TOOL_LOOP_KEYS = (
    "待办", "记一下", "记住", "记忆", "搜索", "搜索一下", "查一下", "帮我查", "查查",
    "写文件", "读文件", "汇率", "换算", "截图", "脚本",
    # 外部 Agent 桥 / 通用工具诉求（曾因漏词导致模型只能嘴上说"我去调"却无法真调）
    "codex", "dsh", "harness", "桥接", "插件", "工具", "调动",
    "能力", "确认一下", "测试一下", "验证一下",
    # 并行子代理：强诉求短语（说这个词必然要用 agent_fanout；裸"并行/比较/分析"
    # 是泛词不加——只收强工具诉求词的原则见上方注释）
    "并行子代理", "并行分析",
    # 3 个目录插件工具（共创项目与词典 / 共同梗与约定 / 交互认知印象）
    "共创项目", "项目档案", "概念词典", "术语词典", "词典",
    "共同梗", "专属暗号", "小约定", "忘掉这个梗",
    "她眼中的你", "对我的印象", "认知条目",
)


def _needs_tool_loop(text: str, intent: dict | None) -> bool:
    """判断这条消息是否需要走工具调用循环。"""
    if intent and (intent.get("need_search") or intent.get("need_draw") or intent.get("need_recall")):
        return True
    t = text.lower()
    return any(k in t for k in _TOOL_LOOP_KEYS)


def _skills_need_tools(skills: list | None) -> bool:
    """命中的技能正文点名了某个已注册工具 → 该轮必须给模型工具通道。

    否则「用 agent_fanout 并行派发」这类技能指令会落在没有工具的纯流式轮次里，
    模型只能照着技能的方法论嘴上说、却调不动工具（子代理工具零调用的根因）。
    """
    if not skills:
        return False
    try:
        from ..skills import skills_reference_tools
        from ..tools.base import ToolRegistry

        return bool(skills_reference_tools(skills, [t.name for t in ToolRegistry.list()]))
    except Exception:
        logger.exception("[orchestration] 技能工具识别失败（按无工具处理）")
        return False


def _tool_loop_enabled(
    text: str,
    intent: dict | None,
    skills: list | None,
    *,
    ephemeral: bool,
    mock: bool,
) -> bool:
    """这一轮是否走工具调用循环：关键词命中，或命中的技能点名了工具。"""
    if ephemeral or mock:
        return False
    needs_tool_loop = resolve("_needs_tool_loop", _needs_tool_loop)
    return needs_tool_loop(text, intent) or _skills_need_tools(skills)


def _mcp_tool_filter(user_text: str, skill_texts: list[str]):
    """MCP 外部工具按需注入：未命中触发条件时隐藏（本地工具不受影响）。"""
    try:
        from ..tools.mcp_server import mcp_tool_filter

        return mcp_tool_filter(user_text, skill_texts)
    except Exception:
        logger.exception("[orchestration] MCP 工具可见性判定失败，按全部可见处理")
        return None


__all__ = [
    "_needs_strong_model",
    "_needs_search",
    "_needs_tool_loop",
    "_skills_need_tools",
    "_tool_loop_enabled",
    "_mcp_tool_filter",
]
