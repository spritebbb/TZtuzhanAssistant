# -*- coding: utf-8 -*-
"""工具基类 + 全局注册表。

设计：
- FunctionTool：函数式工具，用普通 async/sync 函数快速注册（推荐）
- ToolRegistry：全局注册表，注册/查找/执行工具
- 工具调用方式：LLM 用原生 Function Calling（首选）或 ```tool {json}``` 代码块发起，
  经 ToolRegistry 分发
- 统一执行管线：参数校验 → 确认钩子（confirm_hook）→ 执行 → 结果压缩 → 审计
- 工具观察者（``set_tool_observers``）：执行前/执行后各一次回调，**由插件层注入**
  （``backend.plugins.context`` 在 import 期调用）。本模块**不导入** ``backend.plugins``
  也不导入 ``backend.orchestration``——``plugins.loader`` 已经依赖 ``tools.base``，
  反向导入会立刻成环，所以这里只认「两个可调用对象」，不认识插件这个概念。
"""
from __future__ import annotations

import asyncio
import contextvars
import copy
import inspect
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from ..core.log import logger
from ..models.tool import ToolResult, ToolSpec

# 工具类别（用于决定是否需要确认 / 提示分组）
CATEGORY_READ = "read"          # 只读，自动执行
CATEGORY_WRITE = "write"        # 写操作，默认需确认
CATEGORY_RUN = "run"            # 命令/进程，默认需确认
CATEGORY_EXTERNAL = "external"  # 外部 Agent（codex/dsh），默认需确认

# 危险等级（用于确认框颜色与文案）
DANGER_INFO = "info"      # 无风险
DANGER_NORMAL = "normal"  # 常规操作
DANGER_HIGH = "high"      # 高风险（删除/覆盖/命令）
DANGER_CRITICAL = "critical"  # 直接拒绝，不弹确认


class ToolFailure(str):
    """工具的预期失败结果。

    工具函数过去只能返回字符串，导致“路径不允许/命令失败”等结果也被统一包装为
    ``ToolResult(ok=True)``。保留 ``str`` 子类可兼容现有工具签名和文本拼接，同时
    让执行管线可靠地区分成功输出与预期失败。
    """


def tool_failure(message: str) -> ToolFailure:
    """构造一个可由 :class:`FunctionTool` 识别的失败结果。"""
    return ToolFailure(message)


def compress_text(text: str, max_chars: int = 4000) -> str:
    """结果压缩：超长输出保留头尾 + 中间摘要提示，避免撑爆上下文。"""
    if not text:
        return text
    if len(text) <= max_chars:
        return text
    head_len = int(max_chars * 0.7)
    tail_len = max_chars - head_len
    return (
        text[:head_len]
        + f"\n…[内容过长，中间省略 {len(text) - head_len - tail_len} 字符]…\n"
        + text[-tail_len:]
    )


def _is_binding_error(exc: TypeError) -> bool:
    """判断 TypeError 是否属于"调用参数绑定"错误（缺参/多参/未知关键字等）。"""
    msg = str(exc)
    hints = (
        "missing ",
        "required positional",
        "unexpected keyword",
        "got an unexpected keyword",
        "takes ",
        "positional argument",
        "multiple values for argument",
        "argument after **",
        "keyword-only",
    )
    return any(h in msg for h in hints)


@dataclass
class FunctionTool:
    """函数式工具：用普通 async/sync 函数快速注册。"""

    name: str
    description: str
    func: Callable[..., Any]
    input_schema: dict = field(default_factory=dict)
    is_async: bool = True
    # ---- Agent 协议增强 ----
    category: str = CATEGORY_READ           # read/write/run/external
    danger_level: str = DANGER_NORMAL       # info/normal/high/critical
    needs_confirm: bool | None = None       # 是否必须弹确认（write/run/external 默认 True）
    max_output_chars: int = 4000            # 结果截断上限（0=不截断）
    # ---- 来源标记 ----
    owner: str = "builtin"                  # 注册来源：builtin / 插件名（插件卸载恢复用）

    def __post_init__(self) -> None:
        if self.needs_confirm is None:
            self.needs_confirm = self.category in (
                CATEGORY_WRITE, CATEGORY_RUN, CATEGORY_EXTERNAL
            )
        else:
            self.needs_confirm = bool(self.needs_confirm)

    async def execute(self, args: dict, ctx: dict | None = None) -> ToolResult:
        t0 = time.monotonic()
        try:
            if self.is_async:
                output = await self.func(**args)
            else:
                # sync 函数运行在线程池（to_thread 不继承 contextvars），
                # 需显式拷贝当前 context，保证 current_user_id 等传递
                cur_ctx = contextvars.copy_context()
                output = await asyncio.to_thread(
                    lambda: cur_ctx.run(self.func, **args)
                )
            failed = isinstance(output, ToolFailure)
            output = str(output)
            if self.max_output_chars and len(output) > self.max_output_chars:
                output = compress_text(output, self.max_output_chars)
            if failed:
                return ToolResult(ok=False, tool=self.name, error=output, elapsed_ms=ms(t0))
            return ToolResult(ok=True, tool=self.name, output=output, elapsed_ms=ms(t0))
        except TypeError as e:
            # 只把"参数绑定"类 TypeError 当参数错误返回（缺参/多参/未知关键字）；
            # 工具函数内部的 TypeError 也必须归一化成失败结果；若继续抛出，会越过
            # ToolResult/审计管线并中断整轮对话。仅文案上区分绑定错误和实现错误。
            if _is_binding_error(e):
                return ToolResult(ok=False, tool=self.name, error=f"参数错误: {e}", elapsed_ms=ms(t0))
            return ToolResult(ok=False, tool=self.name, error=f"TypeError: {e}", elapsed_ms=ms(t0))
        except Exception as e:
            return ToolResult(ok=False, tool=self.name, error=f"{type(e).__name__}: {e}", elapsed_ms=ms(t0))

    def to_spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.name,
            description=self.description,
            input_schema=self.input_schema,
            category=self.category,
            danger_level=self.danger_level,
            needs_confirm=bool(self.needs_confirm),
            max_output_chars=self.max_output_chars,
            owner=self.owner,
        )

    def to_openai_schema(self) -> dict:
        """转换为 OpenAI Function Calling 的 tools 条目。"""
        # OpenAI 的 required 需要在顶层 parameters 里；args 参数名取 schema 的 required
        params = dict(self.input_schema or {})
        params.setdefault("type", "object")
        params.setdefault("properties", {})
        # 兼容两种 required 位置：tool schema 可能把 required 挂在顶层
        return {
            "type": "function",
            "function": {
                "name": openai_safe_name(self.name),
                "description": self.description,
                "parameters": params,
            },
        }


def ms(t0: float) -> int:
    return int((time.monotonic() - t0) * 1000)


_OPENAI_NAME_RE = __import__("re").compile(r"[^A-Za-z0-9_-]")


def openai_safe_name(name: str) -> str:
    """把内部工具名转成符合 OpenAI 函数名规则的写法。

    OpenAI/DeepSeek 等端点要求 ``^[a-zA-Z0-9_-]{1,64}$``；MCP 工具内部用
    ``服务器::工具`` 命名（便于命名空间隔离），其中的 ``:`` 会让整个 tools
    数组被 400 拒绝，因此对外暴露时替换为下划线，调用回来时再还原。
    """
    return _OPENAI_NAME_RE.sub("_", str(name))[:64]


def resolve_openai_name(sent_name: str, registry_names) -> str | None:
    """把模型回传的（已转义）工具名映射回注册表里的真实名字。"""
    sent = str(sent_name or "")
    if sent in registry_names:
        return sent
    for real in registry_names:
        if openai_safe_name(real) == sent:
            return real
    return None


class ToolRegistry:
    """全局工具注册表。

    并发安全：注册/卸载（热加载插件、外部 MCP 注册）与读取/执行可能发生在
    不同协程（事件循环单线程）与工作线程（to_thread 跑的同步工具函数）之间。
    这里用一把 threading.Lock + copy-on-write：写操作在锁内复制 dict 再替换，
    读操作在锁内取一次引用快照后立刻释放锁——既避免读到半更新状态，又不阻塞
    正常读路径。
    """

    _tools: dict[str, FunctionTool] = {}
    _lock: threading.Lock = threading.Lock()
    # 确认钩子：async (name, args, spec) -> "allow" | "deny" | "blocked" | None
    #   allow/None：放行；deny：用户拒绝（按拒绝结果返回给 LLM）；
    #   blocked：直接拒绝（不弹确认，危险命令白名单用）
    _confirm_hook: Callable[..., Awaitable[str]] | None = None
    # 工具观察者：(before, after)；None 表示没有插件关心。
    #   before(name, args_copy, ctx_copy) -> Any | awaitable
    #   after(name, args_copy, result_copy) -> Any | awaitable
    # 两个回调拿到的都是**深拷贝**，返回值一律忽略——观察者只能看，不能改执行。
    # 注入点固定在 backend.plugins.context（模块级 set_tool_observers），
    # 本模块不认识插件（见模块 docstring 的导入环说明）。
    _tool_observers: tuple[Callable[..., Any], Callable[..., Any]] | None = None

    @classmethod
    def _snapshot(cls) -> dict[str, FunctionTool]:
        """取当前注册表的只读快照引用（copy-on-write 下无需深拷贝）。"""
        with cls._lock:
            return cls._tools

    @classmethod
    def register(cls, tool: FunctionTool) -> None:
        with cls._lock:
            # copy-on-write：不原地 mutate，避免读方遍历到变更中间态
            cls._tools = {**cls._tools, tool.name: tool}

    @classmethod
    def register_func(cls, name: str, description: str, func: Callable[..., Any],
                      input_schema: dict | None = None, is_async: bool = True,
                      category: str = CATEGORY_READ, danger_level: str = DANGER_NORMAL,
                      needs_confirm: bool | None = None, max_output_chars: int = 4000,
                      owner: str = "builtin") -> None:
        cls.register(FunctionTool(
            name=name, description=description, func=func,
            input_schema=input_schema or {}, is_async=is_async,
            category=category, danger_level=danger_level,
            needs_confirm=needs_confirm, max_output_chars=max_output_chars,
            owner=owner,
        ))

    @classmethod
    def get(cls, name: str) -> FunctionTool | None:
        return cls._snapshot().get(name)

    @classmethod
    def unregister(cls, name: str) -> bool:
        """移除一个已注册的工具，返回是否移除成功。"""
        with cls._lock:
            if name not in cls._tools:
                return False
            cls._tools = {k: v for k, v in cls._tools.items() if k != name}
            return True

    @classmethod
    def unregister_many(cls, names: list[str]) -> int:
        """批量移除工具，返回移除数量。"""
        with cls._lock:
            drop = set(names)
            removed = sum(1 for n in names if n in cls._tools)
            if removed:
                cls._tools = {k: v for k, v in cls._tools.items() if k not in drop}
            return removed

    @classmethod
    def list(cls) -> list[ToolSpec]:
        return [t.to_spec() for t in cls._snapshot().values()]

    @classmethod
    def list_tools(cls) -> list[FunctionTool]:
        """返回全部已注册的 FunctionTool 对象（含 owner 来源，插件快照/恢复用）。"""
        return list(cls._snapshot().values())

    @classmethod
    def tool_names(cls) -> list[str]:
        """返回全部已注册工具名（只读视图，供外部遍历；避免直接触碰私有 _tools）。"""
        return list(cls._snapshot().keys())

    @classmethod
    def openai_tools(cls, predicate: Callable[["FunctionTool"], bool] | None = None) -> list[dict]:
        """返回工具的 OpenAI Function Calling schema（用于原生工具调用）。

        ``predicate`` 可选：只返回满足条件的工具（用于按需隐藏 MCP 工具，
        避免每轮把几十个外部工具 schema 全塞进 prompt）。
        """
        tools = cls._snapshot().values()
        if predicate is not None:
            tools = [t for t in tools if predicate(t)]
        return [t.to_openai_schema() for t in tools]

    @classmethod
    def set_confirm_hook(cls, hook: Callable[..., Awaitable[str]] | None) -> None:
        """设置全局确认钩子（由确认服务注入；None 表示直接放行）。"""
        cls._confirm_hook = hook

    @classmethod
    def get_confirm_hook(cls) -> Callable[..., Awaitable[str]] | None:
        return cls._confirm_hook

    @classmethod
    def set_tool_observers(
        cls,
        before: Callable[..., Any] | None,
        after: Callable[..., Any] | None,
    ) -> None:
        """注入工具观察者（与 :meth:`set_confirm_hook` 同构）。

        两个都为 None 时整体置空——「没有插件关心」和「有观察者但某一侧为空」
        是两种状态：前者走零开销的 ``is None`` 短路，后者仍要按侧判断。
        """
        cls._tool_observers = None if before is None and after is None else (before, after)

    @classmethod
    def get_tool_observers(cls) -> tuple[Callable[..., Any], Callable[..., Any]] | None:
        return cls._tool_observers

    @classmethod
    async def execute(cls, name: str, args: dict, ctx: dict | None = None) -> ToolResult:
        """统一执行管线：查工具 → 确认钩子 → 执行 → 审计。

        返回 ToolResult。确认被拒绝/拦截时返回 ok=False 但 confirmed 标注状态，
        供上层（工具循环）决定如何注入 LLM。
        """
        tool = cls._snapshot().get(name)
        if tool is None:
            return ToolResult(ok=False, tool=name, error=f"未知工具: {name}", confirmed="auto")
        from ..core.current_user import current_user_id
        user = current_user_id.get("assistant-main")
        t0 = time.monotonic()
        confirmed = "auto"
        hook = cls._confirm_hook

        # 1) 危险等级 critical：直接拒绝，不弹确认
        if tool.danger_level == DANGER_CRITICAL:
            from .audit import log_tool_call
            log_tool_call(tool=name, args=args, confirmed="blocked", ok=False,
                          elapsed_ms=ms(t0), result="", error="危险操作被策略拒绝", user=user)
            return ToolResult(ok=False, tool=name, error="该操作被安全策略拒绝，无法执行", confirmed="blocked",
                              elapsed_ms=ms(t0))

        # 2) 确认钩子：需要确认的工具在执行前征求用户批准
        if hook is not None and bool(tool.needs_confirm):
            try:
                decision = await hook(name, args, tool.to_spec(), ctx or {})
                confirmed = decision if decision in ("allow", "deny", "blocked") else "allow"
            except asyncio.CancelledError:
                raise
            except Exception:
                # 确认钩子异常（如前端断连导致 push 抛错）：对需要确认的工具
                # 按拒绝处理，绝不未经确认执行写/命令/外部操作
                confirmed = "deny"
            if confirmed in ("deny", "blocked"):
                from .audit import log_tool_call
                reason = "用户拒绝了该操作" if confirmed == "deny" else "操作被安全策略拒绝"
                log_tool_call(tool=name, args=args, confirmed=confirmed, ok=False,
                              elapsed_ms=ms(t0), result="", error=reason, user=user)
                return ToolResult(ok=False, tool=name, error=reason, confirmed=confirmed,
                                  elapsed_ms=ms(t0))

        # 3) 执行
        # 执行前给观察者一次机会（插件 before_tool 钩子）。三条早退路径——未知工具、
        # critical 拦截、确认 deny/blocked——都在上面 return 了，因此**不会**触发观察者：
        # 「没执行的工具」不该给插件发 before/after，否则插件统计的调用数与真实执行数
        # 就对不上。副本深拷贝，观察者怎么改都影响不到真正的 args/ctx。
        observers = cls._tool_observers
        if observers is not None and observers[0] is not None:
            try:
                args_copy = copy.deepcopy(args)
            except Exception:
                args_copy = dict(args)
            source_ctx = ctx if ctx is not None else {}
            try:
                ctx_copy = copy.deepcopy(source_ctx)
            except Exception:
                ctx_copy = dict(source_ctx)
            try:
                pending = observers[0](name, args_copy, ctx_copy)
                if inspect.isawaitable(pending):
                    await pending
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("[tools] before_tool 观察者执行失败（跳过）：{}", name)
        result = await tool.execute(args, ctx)
        result.confirmed = confirmed
        # 执行后给观察者一次机会（插件 after_tool 钩子）。此时 result 已定型，
        # 给出去的是 model_dump() 的副本：观察者改副本不会改动返回给上层的 ToolResult。
        observers = cls._tool_observers
        if observers is not None and observers[1] is not None:
            try:
                args_after = copy.deepcopy(args)
            except Exception:
                args_after = dict(args)
            try:
                result_copy = copy.deepcopy(result.model_dump())
            except Exception:
                result_copy = dict(result.model_dump())
            try:
                pending = observers[1](name, args_after, result_copy)
                if inspect.isawaitable(pending):
                    await pending
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("[tools] after_tool 观察者执行失败（跳过）：{}", name)

        # 4) 审计
        from .audit import log_tool_call
        log_tool_call(tool=name, args=args, confirmed=confirmed, ok=result.ok,
                      elapsed_ms=result.elapsed_ms,
                      result=result.output, error=result.error, user=user)
        return result
