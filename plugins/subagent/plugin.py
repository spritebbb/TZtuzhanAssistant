# -*- coding: utf-8 -*-
"""目录插件包：子代理协作（``plugins/subagent/``）。

两个工具（对标 Harness 的 subagent + parallel fan-out）：

- ``agent_run``：派发一个独立子任务给 LLM，返回其结果
- ``agent_fanout``：并行派发多个独立子任务，收集所有结果

子代理是"独立上下文"的执行者：它看不到主对话，只拿到任务描述和可选背景。
适合：把大任务拆成小块并行处理、独立研究、独立审查。

成本闸门（§24.3 第 1 项，2026-09-20）：全局并发信号量 + 嵌套深度闸 +
任务 token 预算预检；子代理用量增量显式回流父任务计量。**这四道闸门的唯一
权威仍然是 ``backend.core.config``**（``AGENT_SUBAGENT_CONCURRENCY`` /
``AGENT_FANOUT_MAX`` / ``AGENT_SUBAGENT_MAX_DEPTH`` / ``AGENT_TASK_TOKEN_BUDGET``）
——它们管的是"能不能跑、跑几个"，属于部署侧的硬约束，故刻意**不**搬进
manifest 的 ``config_schema``（插件配置是用户可调的表现层参数）。

manifest 提供的 ``config_schema`` 只管"怎么跑"：

- ``temperature``：子代理采样温度（默认 0.3，越低越稳）
- ``max_tokens``：子代理单次最大输出 tokens（默认 2048）
- ``system_prompt``：子代理系统提示词（默认 = 内置中性执行者提示词，空串回退默认）

三者都**实时读**（``ctx.config`` 带 mtime 缓存，面板改完下一次调用即生效，不重载
插件）。配置读坏（无 ctx / 抛异常 / 类型不对 / 越界）一律回退默认值——配置面
不可用不该让工具整片失效。
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import math

from backend.core import llm
from backend.core.config import config
from backend.tools.base import ToolRegistry, tool_failure

#: 注入的插件上下文（配置读取用；None = 只有内置默认值可用）。
_ctx = None

# ---- 成本闸门 ----
# 全局并发信号量：跨任务/跨轮次共享，限制同时在飞的子代理 LLM 调用数。
# 配置变化时重建（热重载支持）；重建瞬间旧持有者不受影响，可能短暂超限一格，
# 下一轮即收敛——可接受，不做跨代等待队列。
_semaphore: asyncio.Semaphore | None = None
_semaphore_limit: int = -1
# 嵌套深度：当前子代理默认不带工具，此闸防未来工具化子代理递归派发失控
_subagent_depth: contextvars.ContextVar[int] = contextvars.ContextVar(
    "tztuzhan_subagent_depth", default=0
)


def _get_semaphore() -> asyncio.Semaphore:
    global _semaphore, _semaphore_limit
    limit = max(1, config.agent_subagent_concurrency)
    if _semaphore is None or limit != _semaphore_limit:
        _semaphore = asyncio.Semaphore(limit)
        _semaphore_limit = limit
    return _semaphore


# 子代理系统提示词：中性执行者，不带菟菚人格（避免把拟人人格混入分析任务）
_SUBAGENT_SYSTEM = (
    "你是一个任务执行子代理。你的任务是独立完成用户交给你的子任务，"
    "并输出完整、准确、可用的结果。只输出任务要求的内容本身，不要寒暄，"
    "不要添加与任务无关的说明。"
)

# ---- 配置（manifest 声明的三项；读坏一律回退默认值） ----

_DEFAULT_TEMPERATURE = 0.3
_TEMPERATURE_MIN = 0.0
_TEMPERATURE_MAX = 1.5
_DEFAULT_MAX_TOKENS = 2048
_MAX_TOKENS_MIN = 256
_MAX_TOKENS_MAX = 8192
_SYSTEM_PROMPT_MAX_LEN = 2000


def _cfg(key: str, default):
    """实时读一个插件配置项；无 ctx / 任何异常都回退 default。"""
    ctx = _ctx
    if ctx is None:
        return default
    try:
        return ctx.config.get(key, default)
    except Exception:  # noqa: BLE001 - 配置面不可用不许拖垮工具
        return default


def _temperature() -> float:
    """子代理采样温度；类型不对 / NaN·Inf / 越界都回退默认。"""
    raw = _cfg("temperature", _DEFAULT_TEMPERATURE)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return _DEFAULT_TEMPERATURE
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        return _DEFAULT_TEMPERATURE
    if not math.isfinite(value) or not (_TEMPERATURE_MIN <= value <= _TEMPERATURE_MAX):
        return _DEFAULT_TEMPERATURE
    return value


def _max_tokens() -> int:
    """子代理单次最大输出 tokens；类型不对 / 越界都回退默认。"""
    raw = _cfg("max_tokens", _DEFAULT_MAX_TOKENS)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return _DEFAULT_MAX_TOKENS
    try:
        value = int(float(raw))
    except (TypeError, ValueError, OverflowError):
        return _DEFAULT_MAX_TOKENS
    if not (_MAX_TOKENS_MIN <= value <= _MAX_TOKENS_MAX):
        return _DEFAULT_MAX_TOKENS
    return value


def _system_prompt() -> str:
    """子代理系统提示词；非字符串或空串回退内置默认（空提示词等于放羊）。"""
    raw = _cfg("system_prompt", _SUBAGENT_SYSTEM)
    if not isinstance(raw, str):
        return _SUBAGENT_SYSTEM
    text = raw.strip()
    if not text:
        return _SUBAGENT_SYSTEM
    return text[:_SYSTEM_PROMPT_MAX_LEN]


async def _agent_run(prompt: str = "", background: str = "") -> str:
    """派发一个独立子任务，返回子代理的完整结果。"""
    if not prompt:
        return tool_failure("（缺少任务描述）")
    depth = _subagent_depth.get()
    if depth + 1 > max(1, config.agent_subagent_max_depth):
        return tool_failure(
            f"（嵌套深度超限：子代理最多 {config.agent_subagent_max_depth} 层，"
            "不能再从子代理里派发子代理；请直接给出结果）"
        )
    if llm.task_budget_exceeded():
        return tool_failure(
            f"（任务 token 预算已用尽（AGENT_TASK_TOKEN_BUDGET="
            f"{config.agent_task_token_budget}），本子代理未执行；请基于已有结果总结收尾）"
        )
    messages: list[dict] = [{"role": "system", "content": _system_prompt()}]
    if background:
        messages.append({
            "role": "user",
            "content": f"[任务背景信息]\n{background}\n\n[任务]\n{prompt}",
        })
    else:
        messages.append({"role": "user", "content": prompt})
    depth_token = _subagent_depth.set(depth + 1)
    try:
        async with _get_semaphore():
            result = await llm.chat(
                messages, temperature=_temperature(), max_tokens=_max_tokens()
            )
        return result or "（子代理返回空结果）"
    except Exception as e:
        return tool_failure(f"（子代理执行失败：{type(e).__name__}: {e}）")
    finally:
        _subagent_depth.reset(depth_token)


async def _agent_fanout(tasks_json: str = "") -> str:
    """并行执行多个独立子任务（JSON 数组），收集全部结果。

    tasks_json 示例：
    [{"id": "task1", "prompt": "调查 A 方案"}, {"id": "task2", "prompt": "调查 B 方案", "background": "可选背景"}]
    """
    if not tasks_json:
        return tool_failure("（缺少任务列表 JSON）")
    fanout_max = max(1, config.agent_fanout_max)
    try:
        tasks = json.loads(tasks_json)
        if not isinstance(tasks, list) or not tasks:
            return tool_failure("（任务列表必须是非空 JSON 数组）")
        if len(tasks) > fanout_max:
            return tool_failure(f"（任务数量超过上限 {fanout_max}，请分批执行）")
    except json.JSONDecodeError as e:
        return tool_failure(f"（JSON 解析失败：{e}）")
    if llm.task_budget_exceeded():
        return tool_failure(
            f"（任务 token 预算已用尽（AGENT_TASK_TOKEN_BUDGET="
            f"{config.agent_task_token_budget}），本轮 fanout 未执行；请基于已有结果总结收尾）"
        )

    async def _run_one(item: object) -> tuple[str, str, int]:
        if not isinstance(item, dict):
            return "?", "（任务项格式错误：必须是对象）", 0
        tid = str(item.get("id", "?"))
        prompt = str(item.get("prompt", ""))
        background = str(item.get("background", ""))
        if not prompt:
            return tid, "（缺少 prompt）", 0
        # gather 创建的子任务会复制上下文：子代理的 token 增量不会自动回流
        # 父任务计量，这里把增量带回来由外层统一入账
        start = llm.task_tokens()
        out = await _agent_run(prompt, background)
        return tid, out, llm.task_tokens() - start

    # 并发受全局信号量约束；单个失败不丢掉其余结果
    results = await asyncio.gather(*[_run_one(t) for t in tasks], return_exceptions=True)
    lines = []
    usage_delta = 0
    for t, r in zip(tasks, results):
        if isinstance(r, BaseException):
            tid = str(t.get("id", "?")) if isinstance(t, dict) else "?"
            lines.append(f"▶ 子任务 [{tid}]\n（子任务异常：{type(r).__name__}: {r}）")
        else:
            tid, out, delta = r
            usage_delta += max(0, delta)
            lines.append(f"▶ 子任务 [{tid}]\n{out}")
    llm.add_task_tokens(usage_delta)
    return "\n\n".join(lines)


def register(ctx=None) -> None:
    """注册两个子代理工具（``owner="subagent"``）并记下 ctx（配置读取用）。"""
    global _ctx
    _ctx = ctx
    ToolRegistry.register_func(
        name="agent_run",
        description="派发一个独立子任务给子代理执行（类似 subagent）。子代理有独立上下文，只返回任务结果",
        func=_agent_run,
        owner="subagent",
        input_schema={
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "子任务描述（要子代理做什么、输出什么）"},
                "background": {"type": "string", "description": "可选：任务背景信息（主对话上下文摘录等）"}
            },
            "required": ["prompt"],
        },
        category="external",
        needs_confirm=True,
    )
    ToolRegistry.register_func(
        name="agent_fanout",
        description="并行执行多个独立子任务并收集结果（类似 workflow 的 parallel）。tasks_json 为 JSON 数组",
        func=_agent_fanout,
        owner="subagent",
        input_schema={
            "type": "object",
            "properties": {
                "tasks_json": {"type": "string",
                               "description": 'JSON 数组，如 [{"id":"t1","prompt":"任务1"},{"id":"t2","prompt":"任务2","background":"背景"}]'}
            },
            "required": ["tasks_json"],
        },
        category="external",
        needs_confirm=True,
    )
