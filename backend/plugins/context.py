# -*- coding: utf-8 -*-
"""插件上下文（PluginContext v3）：给插件注册定时任务 / 钩子 / HTTP 路由 / 事件订阅 /
语境 provider / 私有存储的能力面。

每个插件在 register(ctx) 时拿到一个属于自己的 PluginContext，所有注册都记录在
模块级注册表里，插件卸载/重载时 `cleanup_plugin(name)` 统一撤销。

v2 能力（行为不变）

- ctx.schedule(interval, fn, name="")   周期定时任务（asyncio task，自动取消）
- ctx.on_system_prompt(fn)              系统提示注入：fn() -> str | None
- ctx.on_user_message(fn)               用户消息钩子：fn(text) -> str | None（可改写）
- ctx.on_reply(fn)                      回复钩子：fn(reply) -> str | None（可改写）
- ctx.route(method, path, handler)      HTTP 路由 → /plugins/{插件名}/{path}

v3 新增（Phase 1 Slice 1.4）

- ctx.storage                           插件私有 kv（:class:`PluginStorage`）：键前缀
  ``plugin:<插件名>:``，落在 ``user_state_repo`` 的 ``kv_store`` 上——**不新增任何
  核心表**，所以换机导出、reset 清理、加密态这些既有机制照旧覆盖它；
- ctx.events                            进程内事件总线（``backend.foundation.events.event_bus``）；
- ctx.on_event(event_type, handler)     订阅领域事件；插件卸载/重载时自动退订；
- ctx.register_context_provider(p)      登记语境 provider，经 ``plugin_context_providers()``
  查询；卸载时自动摘除；
- ctx.include_router(router)            登记 FastAPI ``APIRouter``，经 ``plugin_routers()``
  查询；卸载时自动摘除。

设计取舍：「谁注册的，就由谁清理」是这张能力面的**唯一**卸载契约——所有新增能力
一律先记进按插件名分组的模块级注册表，``cleanup_plugin(name)`` 只需遍历注册表，
不需要插件自己写 teardown。少一个注册表，卸载就会漏一块能力（上一版 system 提示
钩子就是这么漏的源头，故这里刻意保持结构统一）。

钩子调用一律逐个执行、异常跳过并记日志，永不阻断主流程。
"""
from __future__ import annotations

import asyncio
import inspect
import json
from typing import Any, Callable

from ..core.log import logger
from ..foundation.events import event_bus
from ..repositories.user_state_repo import user_state_repo

# ---- 各类注册表（插件名 → 条目列表） ----

_SCHED_TASKS: dict[str, list[tuple[str, asyncio.Task]]] = {}   # name → [(task_name, task)]
_SYSTEM_PROMPT_HOOKS: dict[str, list[Callable[[], Any]]] = {}
_USER_MSG_HOOKS: dict[str, list[Callable[[str], Any]]] = {}
_REPLY_HOOKS: dict[str, list[Callable[[str], Any]]] = {}
_ROUTES: dict[str, dict[tuple[str, str], Callable[..., Any]]] = {}  # name → {(method, path): handler}

# v3 新增注册表
_EVENT_SUBSCRIPTIONS: dict[str, list[tuple[type, Callable[[Any], Any]]]] = {}
_CONTEXT_PROVIDERS: dict[str, list[Any]] = {}
_PLUGIN_ROUTERS: dict[str, list[Any]] = {}

#: 插件私有 kv 的键前缀模板（落地键形如 ``plugin:companion_atelier:theme``）。
STORAGE_KEY_PREFIX = "plugin:{name}:"


class PluginStorage:
    """插件私有 kv（PluginContext v3 的 ``ctx.storage``）。

    存储层复用 ``user_state_repo`` 的 ``kv_store``（``(user_id, key)`` 二元组），
    靠键前缀 ``plugin:<插件名>:`` 做命名空间隔离：两个插件用同一个 key 互不覆盖，
    也**不新增核心表**——kv_store 本就在建表基线与 reset/导出清单里。

    取值语义：``set()`` 一律 JSON 编码，``get()`` 一律 JSON 解码，因此
    ``str / int / float / bool / None / list / dict`` 都能原样往返；读到非 JSON
    的裸文本（例如历史数据或人工写入）时按原文返回，不抛错。
    """

    def __init__(self, plugin_name: str) -> None:
        self.plugin_name = str(plugin_name)
        self.prefix = STORAGE_KEY_PREFIX.format(name=self.plugin_name)

    # ---- 键 ----
    def full_key(self, key: str) -> str:
        """把插件内 key 拼成落地键；空 key 直接拒绝（避免写出 ``plugin:x:`` 这种孤儿键）。"""
        k = str(key).strip()
        if not k:
            raise ValueError("storage key 不能为空")
        return f"{self.prefix}{k}"

    # ---- 读写 ----
    def get(self, user_id: str, key: str, default: Any = None) -> Any:
        """读；键不存在返回 ``default``（默认 None）。"""
        raw = user_state_repo.kv_get(user_id, self.full_key(key))
        if raw is None:
            return default
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return raw

    def set(self, user_id: str, key: str, value: Any) -> None:
        """写（覆盖）。非 JSON 可序列化对象退化为 ``str(value)``，不抛给插件。"""
        user_state_repo.kv_set(user_id, self.full_key(key),
                               json.dumps(value, ensure_ascii=False, default=str))

    def delete(self, user_id: str, key: str) -> bool:
        """删；返回是否真的删掉了一行（不存在返回 False，不抛错）。"""
        return user_state_repo.kv_delete(user_id, self.full_key(key))

    def keys(self, user_id: str) -> list[str]:
        """本插件在该用户下的全部 key（不含前缀），排序后返回（诊断/清理用）。"""
        raw = user_state_repo.kv_prefix(user_id, self.prefix)
        # kv_prefix 走 SQL LIKE，插件名里的 "_" 在 LIKE 里是通配符；这里按真实前缀
        # 再过滤一次，保证「插件 A 的 keys() 里不会出现插件 B 的键」。
        return sorted(k[len(self.prefix):] for k in raw if k.startswith(self.prefix))


class PluginContext:
    """单个插件的注册上下文（register(ctx) 收到的对象）。"""

    def __init__(self, name: str, state) -> None:  # state: loader.PluginState
        self.name = name
        self._state = state
        self._storage: PluginStorage | None = None

    # ---- a) 定时任务 ----

    def schedule(self, interval: float, fn: Callable[..., Any], name: str = "",
                 initial_delay: float | None = None) -> str:
        """注册周期任务：每 interval 秒执行一次 fn（支持 async/sync）。

        返回任务名；插件卸载/重载时任务自动取消。
        需要事件循环运行中（启动加载与热加载均在 async 上下文内执行）。

        ``initial_delay``：首轮等待时长（v3）。默认 None = 先等 interval 再跑第一轮
        （v2 行为）；给 0 表示「加载后立刻补跑一次，再按 interval 周期执行」——用于
        把原先「启动即跑一次」的常驻循环（如 world_feeds 的当日摘要）搬进插件后
        保持行为一致。
        """
        if interval <= 0:
            raise ValueError("interval 必须大于 0")
        if initial_delay is not None and initial_delay < 0:
            raise ValueError("initial_delay 不能为负")
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError as e:
            raise RuntimeError(
                "ctx.schedule 需要事件循环：插件须在异步上下文中加载"
                "（后端 startup / 热加载 / 管理 API 均满足；同步脚本请用 asyncio.run 包裹）"
            ) from e
        task_name = name or f"{self.name}:job{len(_SCHED_TASKS.get(self.name, [])) + 1}"

        async def _runner() -> None:
            delay = interval if initial_delay is None else initial_delay
            while True:
                try:
                    await asyncio.sleep(delay)
                except asyncio.CancelledError:
                    raise
                delay = interval  # 只有首轮可能用 initial_delay，之后一律按周期
                try:
                    r = fn()
                    if inspect.isawaitable(r):
                        await r
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("[插件任务] {} 执行失败（继续）", task_name)

        task = loop.create_task(_runner())
        _SCHED_TASKS.setdefault(self.name, []).append((task_name, task))
        if self._state is not None:
            self._state.tasks.append(task_name)
        logger.info("[插件] {} 注册定时任务 {}（每 {}s）", self.name, task_name, interval)
        return task_name

    # ---- b) 系统提示钩子 ----

    def on_system_prompt(self, fn: Callable[[], Any]) -> None:
        """注册系统提示贡献：fn() -> str | None，逐条追加到 system prompt 末尾。"""
        _SYSTEM_PROMPT_HOOKS.setdefault(self.name, []).append(fn)
        self._bump_hook("system_prompt")

    # ---- c) HTTP 路由 ----

    def route(self, method: str, path: str, handler: Callable[..., Any]) -> None:
        """注册 HTTP 路由：最终挂到 /plugins/{插件名}{path}（经插件网关分发）。

        handler 为 FastAPI 风格：async def handler(request) -> Response | dict | str。
        path 不含插件前缀，如 "/status"；支持同一路径多 method 各自注册。
        """
        m = method.strip().upper()
        p = "/" + path.strip().strip("/")
        _ROUTES.setdefault(self.name, {})[(m, p)] = handler
        label = f"{m} {p}"
        if self._state is not None and label not in self._state.routes:
            self._state.routes.append(label)
        logger.info("[插件] {} 注册路由 /plugins/{}/{}", self.name, self.name, p.lstrip("/"))

    # ---- d) 消息钩子 ----

    def on_user_message(self, fn: Callable[[str], Any]) -> None:
        """注册用户消息钩子：fn(text) -> str | None；返回 str 时改写用户消息文本。"""
        _USER_MSG_HOOKS.setdefault(self.name, []).append(fn)
        self._bump_hook("user_message")

    def on_reply(self, fn: Callable[[str], Any]) -> None:
        """注册回复钩子：fn(reply) -> str | None；返回 str 时改写最终回复文本。"""
        _REPLY_HOOKS.setdefault(self.name, []).append(fn)
        self._bump_hook("reply")

    # ---- e) 插件私有存储（v3） ----

    @property
    def storage(self) -> PluginStorage:
        """本插件的私有 kv（键前缀 ``plugin:<插件名>:``，落在 kv_store 上）。"""
        # 惰性建一次并复用：同一个 ctx 上多次取 ctx.storage 应拿到同一命名空间对象。
        if self._storage is None:
            self._storage = PluginStorage(self.name)
        return self._storage

    # ---- f) 事件总线（v3） ----

    @property
    def events(self):
        """进程内事件总线（``backend.foundation.events.event_bus`` 的单例）。"""
        return event_bus

    def on_event(self, event_type: type, handler: Callable[[Any], Any]) -> Callable[[Any], Any]:
        """订阅领域事件（如 ``TurnCommitted``）；返回 handler 便于当句柄比对。

        卸载/重载时 ``cleanup_plugin`` 会把本插件登记的订阅全部退订——插件不需要
        （也不应该）自己持有退订逻辑。
        """
        if not isinstance(event_type, type):
            raise TypeError("ctx.on_event 的第一个参数必须是事件类型（frozen dataclass 类）")
        if not callable(handler):
            raise TypeError("ctx.on_event 的 handler 必须可调用")
        event_bus.subscribe(event_type, handler)
        _EVENT_SUBSCRIPTIONS.setdefault(self.name, []).append((event_type, handler))
        self._bump_hook("event")
        logger.info("[插件] {} 订阅事件 {}", self.name, getattr(event_type, "__name__", event_type))
        return handler

    # ---- g) 语境 provider（v3） ----

    def register_context_provider(self, provider: Any) -> Any:
        """登记语境 provider（供 ``plugin_context_providers()`` 查询），返回 provider。

        provider 的形状由使用方约定（对象/可调用皆可）——本层只负责登记与卸载归属，
        不对内容做解释，避免把语境选择策略焊进插件基础设施。
        """
        if provider is None:
            raise TypeError("ctx.register_context_provider 不接受 None")
        _CONTEXT_PROVIDERS.setdefault(self.name, []).append(provider)
        self._bump_hook("context_provider")
        logger.info("[插件] {} 登记语境 provider: {}", self.name, type(provider).__name__)
        return provider

    # ---- h) FastAPI 路由表（v3） ----

    def include_router(self, router: Any) -> Any:
        """登记一个 FastAPI ``APIRouter``（供 ``plugin_routers()`` 查询），返回它。

        只登记不挂载：挂载时机由应用组装层决定（app startup / 插件热加载），这样
        插件文件不需要 import 全局 app，也不会在 import 期产生挂载副作用。
        """
        if router is None or not hasattr(router, "routes"):
            raise TypeError("ctx.include_router 需要 FastAPI APIRouter（缺 .routes 属性）")
        _PLUGIN_ROUTERS.setdefault(self.name, []).append(router)
        self._bump_hook("router")
        logger.info("[插件] {} 登记 APIRouter（{} 条路由）", self.name, len(router.routes))
        return router

    # ---- 内部 ----

    def _bump_hook(self, kind: str) -> None:
        if self._state is not None:
            self._state.hooks[kind] = self._state.hooks.get(kind, 0) + 1


# ---- 钩子统一调用入口（供 pipeline / persona 接线） ----

def _call_each(registry: dict[str, list], value: str) -> str:
    """逐插件执行钩子链；返回 str 则替换当前文本，返回 None/其他则保持不变。"""
    for name, hooks in registry.items():
        for fn in hooks:
            try:
                out = fn(value)
                if isinstance(out, str) and out:
                    value = out
            except Exception:
                logger.exception("[插件钩子] {} 执行失败（跳过）", name)
    return value


def apply_user_message(text: str) -> str:
    """pipeline 入口调用：依次过所有插件的 on_user_message 钩子。"""
    return _call_each(_USER_MSG_HOOKS, text)


def apply_reply(reply: str) -> str:
    """pipeline 出口调用：依次过所有插件的 on_reply 钩子。"""
    return _call_each(_REPLY_HOOKS, reply)


def system_prompt_contributions() -> str:
    """persona 组装 system prompt 时调用：收集所有插件贡献的文本（\n 拼接）。"""
    parts: list[str] = []
    for name, hooks in _SYSTEM_PROMPT_HOOKS.items():
        for fn in hooks:
            try:
                out = fn()
                if isinstance(out, str) and out.strip():
                    parts.append(out.strip())
            except Exception:
                logger.exception("[插件钩子] system_prompt {} 执行失败（跳过）", name)
    return "\n".join(parts)


# ---- HTTP 路由网关（供 api/plugins.py 挂接） ----

def dispatch_route(plugin: str, method: str, path: str) -> Callable[..., Any] | None:
    """按 (插件名, METHOD, path) 查找 handler；未命中返回 None。"""
    return _ROUTES.get(plugin, {}).get((method.strip().upper(), path))


# ---- v3 查询入口 ----

def plugin_context_providers(plugin_name: str | None = None) -> list[Any]:
    """已登记的语境 provider 快照（按插件名过滤；不传则汇总全部插件）。"""
    if plugin_name is not None:
        return list(_CONTEXT_PROVIDERS.get(plugin_name, []))
    out: list[Any] = []
    for items in _CONTEXT_PROVIDERS.values():
        out.extend(items)
    return out


def plugin_routers(plugin_name: str | None = None) -> list[Any]:
    """已登记的 ``APIRouter`` 快照（按插件名过滤；不传则汇总全部插件）。"""
    if plugin_name is not None:
        return list(_PLUGIN_ROUTERS.get(plugin_name, []))
    out: list[Any] = []
    for items in _PLUGIN_ROUTERS.values():
        out.extend(items)
    return out


def plugin_event_subscriptions(plugin_name: str | None = None) -> list[tuple[type, Callable[[Any], Any]]]:
    """已登记的事件订阅快照（按插件名过滤；不传则汇总全部插件）。"""
    if plugin_name is not None:
        return list(_EVENT_SUBSCRIPTIONS.get(plugin_name, []))
    out: list[tuple[type, Callable[[Any], Any]]] = []
    for items in _EVENT_SUBSCRIPTIONS.values():
        out.extend(items)
    return out


# ---- 卸载清理 ----

def cleanup_plugin(name: str) -> None:
    """撤销插件注册的全部能力（定时任务/钩子/路由/事件订阅/provider/router）。"""
    for _tname, task in _SCHED_TASKS.pop(name, []):
        try:
            task.cancel()
        except RuntimeError:
            # 任务所属的事件循环已关闭（插件是在上一个 asyncio.run / 上一轮
            # 应用生命周期里加载的）：任务不可能再跑，cancel 时连投递都做不到。
            # 这里吞掉而不是抛错——收尾路径不该因为「循环已经没了」而失败。
            logger.debug("[插件] {} 的定时任务所属事件循环已关闭（跳过取消）", name)
    _SYSTEM_PROMPT_HOOKS.pop(name, None)
    _USER_MSG_HOOKS.pop(name, None)
    _REPLY_HOOKS.pop(name, None)
    _ROUTES.pop(name, None)
    # v3：事件订阅必须逐个退订——总线不认识「插件」这个维度，只认识 (类型, 函数)。
    for event_type, handler in _EVENT_SUBSCRIPTIONS.pop(name, []):
        try:
            event_bus.unsubscribe(event_type, handler)
        except Exception:
            logger.exception("[插件] {} 退订事件失败（跳过）", name)
    _CONTEXT_PROVIDERS.pop(name, None)
    _PLUGIN_ROUTERS.pop(name, None)


def cleanup_all_plugins() -> list[str]:
    """撤销全部插件登记的能力（应用 lifespan 收尾调用），返回被清理的插件名。

    与 :func:`cleanup_plugin` 只差范围。为什么需要它：插件的常驻定时任务挂在
    ``_SCHED_TASKS`` 上，不在 ``app._bg_tasks`` 里——事件循环关闭时若没人取消，
    它们会在解释器退出时变成 "Task was destroyed but it is pending" 噪声，
    而「谁注册的任务谁负责取消」这条契约在插件系统里也只有这里能兑现。
    """
    names: set[str] = set()
    for registry in (_SCHED_TASKS, _SYSTEM_PROMPT_HOOKS, _USER_MSG_HOOKS, _REPLY_HOOKS,
                     _ROUTES, _EVENT_SUBSCRIPTIONS, _CONTEXT_PROVIDERS, _PLUGIN_ROUTERS):
        names.update(registry)
    for name in sorted(names):
        cleanup_plugin(name)
    return sorted(names)
