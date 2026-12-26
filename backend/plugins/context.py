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

Slice 1（自描述配置面）：插件在 ``PLUGIN_META`` / ``manifest.json`` 里用
``config_schema`` 声明可配置项，本模块负责三件事：

- ``ctx.config``（:class:`PluginConfig`）：插件内部读自己的配置（``get`` /
  ``all`` / ``on_change``），**实时读盘**——管理面板 PUT 之后插件下一条消息就能
  读到新值，不需要重载；
- 配置落地在 ``data/plugin_configs.json``（``{插件名: {键: 值}}``），一次原子
  写入、带 mtime 缓存；
- ``validate_and_update_plugin_config`` 是唯一写入口：严格按 schema 校验，
  任何一项不合法就整体拒绝（不写半份配置）。

设计取舍：配置值**不随插件卸载删除**（``cleanup_plugin`` 只摘监听）。用户禁用
插件是「先关掉」，不是「清空我的设置」；磁盘值留着，重启/重新启用后原样回来。

v4（生命周期插槽：Turn / Tool）：

- ``ctx.on_after_turn(fn)``     一轮**真的落库提交之后**的钩子：``fn(TurnSummary)``，
  拿到 ``user_id / turn_id / text / reply / persona_name / committed_at / mock``
  这份**只读**（frozen dataclass）轮次摘要；
- ``ctx.on_before_tool(fn)``    工具执行前观察：``fn(tool_name, args, ctx)``；
- ``ctx.on_after_tool(fn)``     工具执行后观察：``fn(tool_name, args, result)``。

三条插槽的共同契约：**只发「已经发生」的事实，不参与决策**。钩子拿到的是深拷贝，
返回值一律忽略，异常/超时只记日志不改变主流程结果——「插件会不会写坏」不该由轮次
提交和工具执行来承担风险。

工具的收口点是 :meth:`backend.tools.base.ToolRegistry.execute`——``tool_loop``、
``mcp_server``、Agent 会话全部经它执行，所以在这一个点上挂观察者就覆盖了所有调用
路径（模型原生 function calling、``tool {json}`` 代码块、MCP 服务端回灌都一样）。
反过来，``backend.tools`` **不导入**本模块：``plugins.loader`` 依赖 ``tools.base``，
反向导入会立刻成环，因此由本模块在 import 期调用
``ToolRegistry.set_tool_observers(...)`` 单向注入。
"""
from __future__ import annotations

import asyncio
import contextvars
import copy
import inspect
import json
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from ..core.config import config
from ..core.log import logger
from ..foundation.events import event_bus
from ..repositories.user_state_repo import user_state_repo
from ..tools.base import ToolRegistry
from .loader import get_plugin_config_schema, normalize_config_schema

# ---- v4：轮次摘要（after_turn 钩子的唯一入参） ----


@dataclass(frozen=True)
class TurnSummary:
    """一轮「已经提交」的事实快照。

    ``frozen=True`` 是刻意的：钩子只能读、不能改。它不是轮次结果的可写把手——
    改了既不会影响已落库的回复与已生成的向量，又会让后面的钩子看到假数据。
    钩子想扩展信息，请用自己的 ``ctx.storage`` 存、用 ``ctx.events`` 旁听。
    """

    user_id: str
    turn_id: str
    text: str
    reply: str
    persona_name: str
    committed_at: str
    mock: bool = False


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

# Slice 1：插件配置变更监听（插件名 → [回调]）
_CONFIG_LISTENERS: dict[str, list[Callable[[dict[str, Any]], Any]]] = {}

# v4：生命周期插槽注册表（插件名 → [hook]）
# 与上面几张表同构：谁注册谁被 cleanup_plugin 摘掉。三个钩子表分开存（而不是
# 合成一张带 kind 的大表），是因为它们的签名不同，合并后每次派发都要先分辨
# 类型——分离的表能让「没有插件关心」这条常见路径只付一次空字典判断。
_AFTER_TURN_HOOKS: dict[str, list[Callable[[TurnSummary], Any]]] = {}
_BEFORE_TOOL_HOOKS: dict[str, list[Callable[[str, dict[str, Any], dict[str, Any]], Any]]] = {}
_AFTER_TOOL_HOOKS: dict[str, list[Callable[[str, dict[str, Any], dict[str, Any]], Any]]] = {}

#: after_turn 钩子的单钩子超时（秒）。慢钩子不配拖住后台任务；
#: 超时只放弃等待，钩子所在的线程/协程由 asyncio 侧取消（to_thread 无法强杀）。
_AFTER_TURN_HOOK_TIMEOUT = 10.0

#: 工具观察钩子的单钩子超时（秒）。工具调用在请求主路径上，预算比 after_turn 更紧。
_TOOL_HOOK_TIMEOUT = 2.0

#: 插件私有 kv 的键前缀模板（落地键形如 ``plugin:<插件名>:<key>``）。
STORAGE_KEY_PREFIX = "plugin:{name}:"

# ---- 插件配置的磁盘形态（data/plugin_configs.json） ----
#
# 一个文件装所有插件的配置：``{插件名: {键: 值}}``。选单文件而不是「每插件一份」
# 是因为写入量极小（管理面板偶尔改一次），单文件能让「读-改-写」在一次
# ``os.replace`` 里原子完成，不会出现半写状态，也不需要管目录权限。
_CONFIG_FILE = config.data_dir / "plugin_configs.json"

#: mtime 缓存：``((文件路径, mtime), 配置字典)``。
#: 缓存键里**带路径**，换数据目录（测试夹具/多实例）时自动失效，不会读到上一份
#: 目录的内容。
_config_cache: tuple[tuple[str, float], dict[str, dict[str, Any]]] | None = None


def _load_all_configs() -> dict[str, dict[str, Any]]:
    """读取全部插件配置（带 mtime 缓存）；文件不存在/损坏一律返回 ``{}``。

    损坏时返回空而不是抛错：配置是「可选增强」，一份坏 JSON 不该让管理面板
    整个 500——用户还能继续改，下一次合法写入就会把文件覆盖回来。
    返回值是缓存对象的直接引用，调用方**只读**；需要改请自行拷贝再
    :func:`_save_all_configs`。
    """
    global _config_cache
    path = Path(_CONFIG_FILE)
    try:
        mtime = path.stat().st_mtime
    except FileNotFoundError:
        _config_cache = None
        return {}
    except OSError:
        _config_cache = None
        return {}
    key = (str(path), mtime)
    cached = _config_cache
    if cached is not None and cached[0] == key:
        return cached[1]
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        logger.exception("[插件配置] {} 读取失败（按空配置处理）", path)
        _config_cache = (key, {})
        return {}
    cleaned: dict[str, dict[str, Any]] = {}
    if isinstance(data, dict):
        for name, values in data.items():
            if isinstance(name, str) and isinstance(values, dict):
                cleaned[name] = dict(values)
    _config_cache = (key, cleaned)
    return cleaned


def _save_all_configs(data: dict[str, dict[str, Any]]) -> None:
    """原子写回全部插件配置：先写临时文件，再 ``os.replace`` 覆盖。"""
    global _config_cache
    path = Path(_CONFIG_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp{os.getpid()}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    _config_cache = None  # 失效缓存，下次读取以磁盘为准


def _is_number(value: object) -> bool:
    """``int | float`` 且非 bool、非 NaN/Inf。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except (OverflowError, ValueError):
        return True


def _validate_config_value(item: dict, value: Any) -> Any:
    """按单个 schema 条目校验一个写入值；不合法抛 ``ValueError``（带人话原因）。"""
    key = item.get("key", "")
    ctype = item.get("type")
    if ctype == "boolean":
        if not isinstance(value, bool):
            raise ValueError(f"配置项 {key} 需要布尔值")
        return value
    if ctype == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"配置项 {key} 需要数值")
        if not _is_number(value):
            raise ValueError(f"配置项 {key} 需要有限数值（不能是 NaN/Inf）")
        low, high = item.get("min"), item.get("max")
        if _is_number(low) and value < low:
            raise ValueError(f"配置项 {key} 不能小于 {low}")
        if _is_number(high) and value > high:
            raise ValueError(f"配置项 {key} 不能大于 {high}")
        return value
    if ctype == "string":
        if not isinstance(value, str):
            raise ValueError(f"配置项 {key} 需要字符串")
        max_length = item.get("max_length", 2000)
        if isinstance(max_length, int) and not isinstance(max_length, bool) \
                and len(value) > max_length:
            raise ValueError(f"配置项 {key} 长度不能超过 {max_length}")
        return value
    if ctype == "select":
        options = item.get("options") or []
        # 严格比对类型：True 不该命中 value=1 的选项
        if not any(type(opt.get("value")) is type(value) and opt.get("value") == value
                   for opt in options if isinstance(opt, dict)):
            raise ValueError(f"配置项 {key} 取值不在可选范围内")
        return value
    raise ValueError(f"配置项 {key} 的类型不受支持: {ctype}")


class PluginConfig:
    """插件视角的配置读写（``ctx.config``）。

    读语义是「已存值 → schema 默认值 → 调用方给的 default」，且**每次都读盘**
    （带 mtime 缓存），所以管理面板 PUT 完立刻生效，不需要重载插件——重载会丢掉
    插件自己持有的运行期状态，代价远大于重新读一个 JSON。
    """

    def __init__(self, plugin_name: str, state=None) -> None:
        self.plugin_name = str(plugin_name)
        self._state = state  # loader.PluginState（只用来读 meta 里的 schema）

    def _schema(self) -> list[dict]:
        """本插件的配置声明：优先用加载时记下的 meta，回落到 loader 的解析。"""
        meta = getattr(self._state, "meta", None)
        if isinstance(meta, dict) and meta:
            return normalize_config_schema(meta)
        return get_plugin_config_schema(self.plugin_name)

    def _schema_defaults(self) -> dict[str, Any]:
        """schema 声明的默认值映射（key → default）。"""
        return {item["key"]: item.get("default") for item in self._schema()
                if isinstance(item, dict) and isinstance(item.get("key"), str)}

    def get(self, key: str, default: Any = None) -> Any:
        """读一个配置项：已存值 → schema 默认值 → ``default``。"""
        stored = _load_all_configs().get(self.plugin_name, {})
        if key in stored:
            return stored[key]
        defaults = self._schema_defaults()
        if key in defaults:
            return defaults[key]
        return default

    def all(self) -> dict[str, Any]:
        """本插件的全部配置（只含 schema 声明过的键，已存值覆盖默认值）。"""
        merged = self._schema_defaults()
        stored = _load_all_configs().get(self.plugin_name, {})
        for key in merged:
            if key in stored:
                merged[key] = stored[key]
        return merged

    def on_change(self, fn: Callable[[dict[str, Any]], Any]) -> Callable[[dict[str, Any]], Any]:
        """登记配置变更回调 ``fn(values)``；返回 fn 便于当句柄比对。

        回调在**写入方线程**里同步调用，异常逐个吞掉并记日志——一个插件的回调
        写坏不该让「保存设置」这个动作失败（配置已经落盘了）。
        """
        if not callable(fn):
            raise TypeError("ctx.config.on_change 需要可调用对象")
        _CONFIG_LISTENERS.setdefault(self.plugin_name, []).append(fn)
        logger.info("[插件配置] {} 登记变更监听", self.plugin_name)
        return fn


# ---- 配置读写入口（供 api/plugins.py 调用） ----


def get_plugin_config_values(name: str, schema: list[dict]) -> tuple[dict[str, Any], dict[str, Any]]:
    """返回 ``(merged_values, defaults)``：已存值覆盖 schema 默认值，只含声明键。

    只回 schema 里声明过的键——插件改了 manifest 去掉某个选项之后，磁盘上残留的
    旧值不该再出现在界面上（那会让用户以为「这个选项还在」）。
    """
    defaults: dict[str, Any] = {}
    for item in schema or []:
        if isinstance(item, dict) and isinstance(item.get("key"), str):
            defaults[item["key"]] = item.get("default")
    stored = _load_all_configs().get(name, {})
    merged = dict(defaults)
    for key in defaults:
        if key in stored:
            merged[key] = stored[key]
    return merged, defaults


def validate_and_update_plugin_config(
    name: str, schema: list[dict], updates: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """严格校验并写入插件配置；返回 ``(merged_values, defaults)``。

    「全对才写」是刻意的：配置项之间有隐含关系时（比如启用 A 才用得上 B），
    半份写入会让插件处于自相矛盾的状态，比整次失败更难排查。任何一项不合法
    直接抛 ``ValueError``，磁盘一个字节都不动。
    """
    if not schema:
        raise ValueError("该插件未声明可配置项")
    if not isinstance(updates, dict):
        raise ValueError("values 必须是对象")
    by_key = {
        item["key"]: item for item in schema
        if isinstance(item, dict) and isinstance(item.get("key"), str)
    }
    unknown = sorted(str(key) for key in updates if key not in by_key)
    if unknown:
        raise ValueError(f"未知配置项: {', '.join(unknown)}")
    validated: dict[str, Any] = {
        key: _validate_config_value(by_key[key], value) for key, value in updates.items()
    }

    store = {plugin: dict(values) for plugin, values in _load_all_configs().items()}
    store.setdefault(name, {}).update(validated)
    _save_all_configs(store)

    merged, defaults = get_plugin_config_values(name, schema)
    snapshot = dict(merged)
    for fn in list(_CONFIG_LISTENERS.get(name, [])):
        try:
            fn(dict(snapshot))
        except Exception:
            logger.exception("[插件配置] {} 的变更监听执行失败（跳过）", name)
    return merged, defaults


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
        self._config: PluginConfig | None = None

    # ---- a) 定时任务 ----

    def schedule(self, interval: float, fn: Callable[..., Any], name: str = "",
                 initial_delay: float | None = None) -> str:
        """注册周期任务：每 interval 秒执行一次 fn（支持 async/sync）。

        返回任务名；插件卸载/重载时任务自动取消。
        需要事件循环运行中（启动加载与热加载均在 async 上下文内执行）。

        ``initial_delay``：首轮等待时长（v3）。默认 None = 先等 interval 再跑第一轮
        （v2 行为）；给 0 表示「加载后立刻补跑一次，再按 interval 周期执行」——用于
        把原先「启动即跑一次」的常驻循环搬进插件后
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

    # ---- d2) 生命周期插槽（v4） ----

    def on_after_turn(self, fn: Callable[[TurnSummary], Any]) -> None:
        """注册轮次钩子：``fn(summary)``，一轮**提交完成之后**调用（支持 async）。

        summary 是 :class:`TurnSummary`（frozen），含本轮用户文本、回复、人格名、
        提交时间与 ``mock`` 标记。临时轮（``ephemeral``）不派发——那一类轮次按
        契约不落盘，不该让插件以为「有一条新对话」。
        """
        if not callable(fn):
            raise TypeError("ctx.on_after_turn 需要可调用对象")
        _AFTER_TURN_HOOKS.setdefault(self.name, []).append(fn)
        self._bump_hook("after_turn")

    def on_before_tool(self, fn: Callable[[str, dict[str, Any], dict[str, Any]], Any]) -> None:
        """注册工具前观察钩子：``fn(tool_name, args, ctx)``（支持 async）。

        拿到的是副本，返回值被忽略，异常只记日志——观察者不是拦截器（要拦截请用
        确认钩子 ``set_confirm_hook``）。未知工具 / critical 危险工具 / 确认被拒的
        调用都不会触发（那些没有真的执行）。
        """
        if not callable(fn):
            raise TypeError("ctx.on_before_tool 需要可调用对象")
        _BEFORE_TOOL_HOOKS.setdefault(self.name, []).append(fn)
        self._bump_hook("before_tool")

    def on_after_tool(self, fn: Callable[[str, dict[str, Any], dict[str, Any]], Any]) -> None:
        """注册工具后观察钩子：``fn(tool_name, args, result)``（支持 async）。

        ``result`` 是 ``ToolResult.model_dump()`` 的副本（含 ok/output/error/
        confirmed/elapsed_ms）。同样只能看不能改：改副本不影响返回给模型的 ToolResult。
        """
        if not callable(fn):
            raise TypeError("ctx.on_after_tool 需要可调用对象")
        _AFTER_TOOL_HOOKS.setdefault(self.name, []).append(fn)
        self._bump_hook("after_tool")

    # ---- e) 插件私有存储（v3） ----

    @property
    def storage(self) -> PluginStorage:
        """本插件的私有 kv（键前缀 ``plugin:<插件名>:``，落在 kv_store 上）。"""
        # 惰性建一次并复用：同一个 ctx 上多次取 ctx.storage 应拿到同一命名空间对象。
        if self._storage is None:
            self._storage = PluginStorage(self.name)
        return self._storage

    # ---- e2) 自描述配置（Slice 1） ----

    @property
    def config(self) -> PluginConfig:
        """本插件的配置读写面（schema 默认值 + 磁盘已存值，实时可读）。"""
        # 惰性建一次并复用：同一个 ctx 上多次取 ctx.config 应拿到同一实例
        # （否则 ``ctx.config is ctx.config`` 为假，监听登记也会分散到多个对象上）。
        if self._config is None:
            self._config = PluginConfig(self.name, self._state)
        return self._config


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


# ---- v4：生命周期插槽派发（Turn / Tool） ----


def _payload_copy(value: Any) -> Any:
    """给钩子一份独立数据：先深拷贝，不可拷贝时退化为浅层 ``dict(...)``。"""
    try:
        return copy.deepcopy(value)
    except Exception:
        try:
            return dict(value)
        except Exception:
            return value


def has_after_turn_hooks() -> bool:
    """是否有插件登记了 after_turn 钩子。

    提交侧用它做「零钩子零派发」判断：没有插件关心时，一轮提交**一次后台任务都不
    多发**——否则每轮多一个空任务，既浪费调度也让既有的派发计数断言失真。
    """
    return any(hooks for hooks in _AFTER_TURN_HOOKS.values())


async def run_after_turn_hooks(summary: TurnSummary) -> None:
    """把一份 :class:`TurnSummary` 依次发给所有插件的 after_turn 钩子。

    入口处先对注册表做快照：钩子执行途中若有插件被卸载（``cleanup_plugin`` 会
    pop 掉整组），直接遍历活字典会撞上「字典在迭代中被修改」。快照只是引用
    副本，不算「已经跑过」，被卸载插件的钩子是否已经进入本轮派发取决于时序——
    这是可接受的：卸载语义是「以后不再收到」，不是「正在跑的那次立刻消失」。

    sync 钩子丢线程池执行（不阻塞事件循环），因此显式带上 ``contextvars`` 快照，
    与 ``FunctionTool.execute`` 对 sync 工具的做法保持一致。
    """
    snapshot = [(name, list(hooks)) for name, hooks in _AFTER_TURN_HOOKS.items() if hooks]
    for name, hooks in snapshot:
        for fn in hooks:
            try:
                if inspect.iscoroutinefunction(fn):
                    await asyncio.wait_for(fn(summary), timeout=_AFTER_TURN_HOOK_TIMEOUT)
                else:
                    ctx_copy = contextvars.copy_context()
                    res = await asyncio.wait_for(
                        asyncio.to_thread(ctx_copy.run, fn, summary),
                        timeout=_AFTER_TURN_HOOK_TIMEOUT,
                    )
                    if inspect.isawaitable(res):
                        await asyncio.wait_for(res, timeout=_AFTER_TURN_HOOK_TIMEOUT)
            except asyncio.CancelledError:
                raise
            except (asyncio.TimeoutError, TimeoutError):
                logger.warning(
                    "[插件钩子] {} 的 after_turn 超时（{}s，已跳过）",
                    name, _AFTER_TURN_HOOK_TIMEOUT,
                )
            except Exception:
                logger.exception("[插件钩子] {} 的 after_turn 执行失败（跳过）", name)


async def _dispatch_tool_hooks(
    registry: dict[str, list[Callable[..., Any]]],
    kind: str,
    tool_name: str,
    args: dict[str, Any],
    payload: dict[str, Any],
) -> None:
    """before_tool / after_tool 共用的派发实现（两表结构相同、只有 kind 不同）。

    每个钩子拿一份**独立**副本：一个钩子原地改了参数/结果，不该让下一个钩子看到
    被改过的假数据。返回值一律丢弃，异常/超时只记日志——观察者没有决策权。
    """
    snapshot = [(name, list(hooks)) for name, hooks in registry.items() if hooks]
    for name, hooks in snapshot:
        for fn in hooks:
            try:
                out = fn(tool_name, _payload_copy(args), _payload_copy(payload))
                if inspect.isawaitable(out):
                    await asyncio.wait_for(out, timeout=_TOOL_HOOK_TIMEOUT)
            except asyncio.CancelledError:
                raise
            except (asyncio.TimeoutError, TimeoutError):
                logger.warning(
                    "[插件钩子] {} 的 {} 超时（{}s，已跳过）",
                    name, kind, _TOOL_HOOK_TIMEOUT,
                )
            except Exception:
                logger.exception("[插件钩子] {} 的 {} 执行失败（跳过）", name, kind)


async def run_before_tool_hooks(tool_name: str, args: dict[str, Any], ctx: dict[str, Any]) -> None:
    """工具执行前派发；没有插件关心时立刻返回（零拷贝、零 await 开销）。"""
    if not _BEFORE_TOOL_HOOKS:
        return
    await _dispatch_tool_hooks(_BEFORE_TOOL_HOOKS, "before_tool", tool_name, args, ctx)


async def run_after_tool_hooks(tool_name: str, args: dict[str, Any], result: dict[str, Any]) -> None:
    """工具执行后派发；没有插件关心时立刻返回（零拷贝、零 await 开销）。"""
    if not _AFTER_TOOL_HOOKS:
        return
    await _dispatch_tool_hooks(_AFTER_TOOL_HOOKS, "after_tool", tool_name, args, result)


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
    """撤销插件注册的全部能力。

    覆盖：定时任务 / 四类文本钩子 / 路由 / 事件订阅 / provider / router /
    after_turn·before_tool·after_tool 三条生命周期插槽。注入给 ``ToolRegistry``
    的 observer 不在此列——它不是插件的东西（见文末）。
    """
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
    # Slice 1：监听随插件一起摘掉。**磁盘上的配置值保留**——禁用/重载插件是
    # 「先关掉」不是「清空我的设置」，重新启用后应原样回来。
    _CONFIG_LISTENERS.pop(name, None)
    # v4：三条生命周期插槽随插件摘掉；注入给 ToolRegistry 的 observer 本身**不卸载**
    # ——它是本模块的函数，不是插件的东西，卸掉会让「之后加载的插件」失去观察能力。
    _AFTER_TURN_HOOKS.pop(name, None)
    _BEFORE_TOOL_HOOKS.pop(name, None)
    _AFTER_TOOL_HOOKS.pop(name, None)


def cleanup_all_plugins() -> list[str]:
    """撤销全部插件登记的能力（应用 lifespan 收尾调用），返回被清理的插件名。

    与 :func:`cleanup_plugin` 只差范围。为什么需要它：插件的常驻定时任务挂在
    ``_SCHED_TASKS`` 上，不在 ``app._bg_tasks`` 里——事件循环关闭时若没人取消，
    它们会在解释器退出时变成 "Task was destroyed but it is pending" 噪声，
    而「谁注册的任务谁负责取消」这条契约在插件系统里也只有这里能兑现。
    """
    names: set[str] = set()
    for registry in (_SCHED_TASKS, _SYSTEM_PROMPT_HOOKS, _USER_MSG_HOOKS, _REPLY_HOOKS,
                     _ROUTES, _EVENT_SUBSCRIPTIONS, _CONTEXT_PROVIDERS, _PLUGIN_ROUTERS,
                     _CONFIG_LISTENERS, _AFTER_TURN_HOOKS, _BEFORE_TOOL_HOOKS,
                     _AFTER_TOOL_HOOKS):
        names.update(registry)
    for name in sorted(names):
        cleanup_plugin(name)
    return sorted(names)


# ---- v4 注入：工具调用的唯一收口点 ----
#
# ``ToolRegistry.execute`` 既是模型原生 function calling 与 ``tool {json}`` 代码块
# 的出口，也是 ``mcp_server`` 把工具暴露给外部 Agent 时的入口——所以 before/after
# 观察者只要挂在这里，每条调用路径都自动被覆盖，不需要在 tool_loop / mcp_server
# 各接一次。
#
# 方向是**单向**的：本模块认识 ``backend.tools.base``，后者不认识本模块
# （``plugins.loader`` 已依赖 ``tools.base``，反向导入会立刻成环）。
ToolRegistry.set_tool_observers(run_before_tool_hooks, run_after_tool_hooks)
