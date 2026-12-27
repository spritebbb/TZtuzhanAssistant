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

Part 2A（插件间 Service 依赖）：插件之间不再只能「各扫门前雪」，可以提供/消费
服务——

- ``ctx.provide(name, impl)``  把实现登记到自己名下（服务名形如 ``demo.echo``）；
- ``ctx.service(name)``        取用别处提供的实现，拿不到抛 :class:`ServiceUnavailable`；
- 卸载时 ``cleanup_plugin`` 把该插件提供的服务条目一起摘掉，不需要插件自己写
  teardown（与其余能力面同一条「谁注册谁被清理」的契约）。

**消费方必须每次用时调用 ``ctx.service()``，不得把实现缓存在模块全局变量里**：
提供方重载后旧对象就失效了（模块缓存被清、定时任务被取消），缓存下来的引用会
变成「活着的僵尸」——调用不报错，但副作用再也落不到真实插件上。

服务名的规则定义在 :mod:`backend.plugins.loader`（``SERVICE_NAME_RE`` /
``validate_service_name``），这里再导出一次：严格 manifest 校验与运行期
``ctx.provide`` 必须共用同一套规则，而本模块在模块级 import loader，反向定义会
立刻成环。

Part 2B（通用插件面板槽位）：插件可以把自己的状态声明成**只读面板**，由前端
一套通用槽位（``PluginPanelView.vue``）按 ``kind`` 统一渲染——

- ``ctx.register_panel(id, title, provider, kind=…, …)`` 登记一块面板，
  记进 ``_PANELS``（插件名 → {面板 id → :class:`PanelSpec`}）；
- ``panel_specs(plugin=None)`` 查询（按 ``(plugin, order, id)`` 排序）；
- ``async render_panel(plugin, panel_id)`` 真正渲染：调 provider 并把结果**严格
  归一**成 kv / list / markdown 三种形状之一，任何异常/超时/格式不符都折成
  ``ok=False`` 的载荷返回，**绝不把异常抛给请求层**。

设计取舍（与 Part 2A 服务面同一条契约）：面板是**只读**的，provider 不给写入口
——插件想把数据变好，走自己的工具与 ``ctx.storage``，面板只负责「现在是什么样」。
渲染走超时 + 归一，是刻意的防御：provider 是插件代码，可能死循环、可能返回
ORM 对象、可能返回带 HTML 的字符串，这三件事里没有一件应该让管理面板 500。
"""
from __future__ import annotations

import asyncio
import contextvars
import copy
import inspect
import json
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from contextlib import contextmanager
from typing import Any, Callable, Literal

from ..core.config import config
from ..core.log import logger
from ..foundation.events import event_bus
from ..repositories.user_state_repo import user_state_repo
from ..storage.runtime import DatabaseLockedError
from ..tools.base import ToolRegistry
from .loader import (
    SERVICE_NAME_MAX_LEN,
    SERVICE_NAME_RE,
    get_plugin_config_schema,
    normalize_config_schema,
    set_panel_specs_resolver,
    set_service_provider_resolver,
    validate_service_name,
)

__all__ = [
    "PANEL_ID_RE",
    "PanelSpec",
    "PluginConfig",
    "PluginContext",
    "PluginStorage",
    "SERVICE_NAME_MAX_LEN",
    "SERVICE_NAME_RE",
    "ServiceUnavailable",
    "STORAGE_KEY_PREFIX",
    "TurnSummary",
    "apply_reply",
    "apply_user_message",
    "cleanup_all_plugins",
    "cleanup_plugin",
    "dispatch_route",
    "get_plugin_config_values",
    "has_after_turn_hooks",
    "panel_specs",
    "plugin_context_providers",
    "plugin_event_subscriptions",
    "plugin_provided_services",
    "plugin_routers",
    "render_panel",
    "run_after_turn_hooks",
    "run_after_tool_hooks",
    "run_before_tool_hooks",
    "service_provider",
    "service_registry",
    "system_prompt_contributions",
    "validate_and_update_plugin_config",
    "validate_service_name",
]


class ServiceUnavailable(LookupError):
    """服务取不到时抛的异常（``ctx.service()`` 无默认值的失败路径）。

    继承 ``LookupError`` 而不是裸 ``Exception``：语义上这就是「查不到」，调用方
    想用 ``except LookupError`` 一网打尽（例如可选增强整体降级）也说得通。
    """


class _Missing:
    """``ctx.service()`` 的「没传 default」哨兵。

    不能用 ``None`` 当哨兵：``ctx.service("x", None)`` 是合法调用（明说「没有就给我
    None」），必须与「压根没给默认值」区分开。
    """

    __slots__ = ()

    def __repr__(self) -> str:  # pragma: no cover - 只为调试可读
        return "<MISSING>"


_MISSING = _Missing()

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


# ---- Part 2B：通用插件面板（panel 槽位）----

#: 面板 id 合法形态：小写字母开头，之后只允许小写字母/数字/下划线/连字符，
#: 总长 1–32。与插件名同一条思路——它会出现在 URL 路径段里，形态必须可预测。
PANEL_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")

#: 单插件面板数量上限。面板是「给用户看的一小块状态」，不是通用页面容器：
#: 数量失控说明插件把管理面板当成了自己的 UI 框架。
_PANEL_MAX_PER_PLUGIN = 8

#: 面板标题长度上限（管理面板按钮文案，太长会把卡片头部挤成两行）。
_PANEL_TITLE_MAX = 40

#: 面板 provider 的渲染超时（秒）。provider 跑在请求主路径上（管理面板点开的
#: 那一下），预算比 after_turn 钩子更紧：宁可告诉用户「这块面板卡住了」，
#: 也不能让一次点击挂住整个设置弹窗。
_PANEL_RENDER_TIMEOUT = 3.0

#: 三种面板的归一上限（超出部分截断，而不是报错——面板是展示面，截断比空白好）。
_KV_MAX_ENTRIES = 50
_KV_LABEL_MAX = 80
_KV_VALUE_MAX = 500
_LIST_MAX_ENTRIES = 100
_LIST_TITLE_MAX = 120
_LIST_SUBTITLE_MAX = 240
_LIST_META_MAX = 80
_MARKDOWN_MAX_CHARS = 20_000

#: 归一失败时的统一文案（前端照原样展示，不必自己拼）。
_PANEL_KIND_MISMATCH = "面板数据格式不符（期望 kv/list/markdown）"


@dataclass(frozen=True)
class PanelSpec:
    """一块已登记的面板（``ctx.register_panel`` 的落地形态）。

    ``frozen=True`` 与 :class:`TurnSummary` 同理：面板是**声明**，运行期只读。
    想改标题/顺序就重新 ``register_panel``（同名 id 覆盖），不要在渲染路径上
    改一个已经登记过的 spec——那会让「管理面板看到的」与「注册表记着的」分叉。
    """

    plugin: str
    id: str
    title: str
    kind: Literal["kv", "list", "markdown"]
    description: str
    order: int
    provider: Callable[[], Any]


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

# Part 2A：服务注册表（服务名 → (提供方插件名, 实现)）。
# 这张表是**全局进程级**的（不是按插件名分组），因为消费方查的是「这个名字现在
# 谁提供」——多一层插件维度反而要遍历。归属信息放在 value 的第一位，
# ``cleanup_plugin(name)`` 才能只摘掉「自己提供的那些」，不误伤别人。
#
# 一张表只解决「提供服务」这一件事；加载顺序、级联下线/恢复由 ``loader`` 负责。
_SERVICES: dict[str, tuple[str, Any]] = {}

# Part 2B：面板注册表（插件名 → {面板 id → PanelSpec}）。
#
# 这里按插件名分组（与服务表不同）：面板本来就是「某个插件的一块状态」，
# 查询几乎总是「这个插件有哪些面板」/「渲染这个插件的这一块」，外层键天然对齐。
# ``cleanup_plugin`` 只需 pop 整组，插件不需要写任何 teardown。
_PANELS: dict[str, dict[str, PanelSpec]] = {}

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


def _mask_secret(value: Any) -> str:
    """配置声明为 secret 时只对外返回脱敏占位，空值维持空串。"""
    if isinstance(value, str) and value:
        return "****"
    return ""


def get_plugin_config_values(
    name: str,
    schema: list[dict],
    *,
    mask_secrets: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """返回 ``(merged_values, defaults)``：已存值覆盖 schema 默认值，只含声明键。

    只回 schema 里声明过的键——插件改了 manifest 去掉某个选项之后，磁盘上残留的
    旧值不该再出现在界面上（那会让用户以为「这个选项还在」）。
    ``mask_secrets=True`` 时对 ``secret`` 字段返回值做脱敏，不向前端回传明文凭据。
    """
    defaults: dict[str, Any] = {}
    secret_keys: set[str] = set()
    for item in schema or []:
        if isinstance(item, dict) and isinstance(item.get("key"), str):
            key = item["key"]
            defaults[key] = item.get("default")
            if item.get("secret"):
                secret_keys.add(key)
    stored = _load_all_configs().get(name, {})
    merged = dict(defaults)
    for key in defaults:
        if key in stored:
            merged[key] = stored[key]
    if mask_secrets and secret_keys:
        for key in secret_keys:
            if key in merged:
                merged[key] = _mask_secret(merged[key])
            if key in defaults:
                defaults[key] = _mask_secret(defaults[key])
    return merged, defaults


def validate_and_update_plugin_config(
    name: str,
    schema: list[dict],
    updates: dict[str, Any],
    *,
    mask_secrets: bool = False,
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
    store = {plugin: dict(values) for plugin, values in _load_all_configs().items()}
    existing = store.get(name, {})
    validated: dict[str, Any] = {}
    for key, value in updates.items():
        field = by_key[key]
        checked = _validate_config_value(field, value)
        if field.get("secret") and checked in ("", "****"):
            prev = existing.get(key)
            if isinstance(prev, str) and prev:
                checked = prev
            elif checked == "****":
                checked = ""
        validated[key] = checked

    store.setdefault(name, {}).update(validated)
    _save_all_configs(store)

    merged, defaults = get_plugin_config_values(name, schema)
    snapshot = dict(merged)
    for fn in list(_CONFIG_LISTENERS.get(name, [])):
        try:
            fn(dict(snapshot))
        except Exception:
            logger.exception("[插件配置] {} 的变更监听执行失败（跳过）", name)
    if mask_secrets:
        return get_plugin_config_values(name, schema, mask_secrets=True)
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

    @contextmanager
    def edit(self, user_id: str, *, source_message_id: int | None = None):
        """原子读改写插件条目。轮后任务须用返回值确认原消息仍归该用户所有。"""
        from ..storage.db_gateway import gateway

        with gateway.transaction() as conn:
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            yield source_message_id is None or bool(conn.execute(
                "SELECT 1 FROM messages WHERE user_id=? AND id=? AND role='user'",
                (user_id, source_message_id),
            ).fetchone())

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

    # ---- i) 插件间服务：提供与消费（Part 2A） ----

    def provide(self, name: str, impl: Any) -> Any:
        """把一份实现登记为服务 ``name``，返回 ``impl``（便于链式赋值）。

        四条硬规则，全部**当场抛错**而不是静默容错——服务是插件间的公共契约，
        错了要么立刻炸，要么以后以「莫名其妙拿到别人的实现」的方式炸：

        - 服务名不合法（非字符串 / 不匹配 ``SERVICE_NAME_RE`` / 超 64 字符）
          → ``ValueError``；
        - ``impl is None`` → ``TypeError``（``None`` 不是「没实现」，是「忘了实现」）；
        - 声明了 ``manifest.provides`` 的插件只能提供自己声明过的服务
          → 否则 ``ValueError``（声明与实现分离就会让依赖顺序失真）；
        - 同名服务已由**别的插件**提供 → ``ValueError``（一个服务只能有一个提供方）。
          同一插件重复 provide 同名服务是**覆盖**（重载/热更新自己的实现很正常）。

        登记成功后：``_SERVICES`` 记 (插件名, 实现)、``hooks["service"]`` 计数 +1、
        服务名追加进 ``state.provides``（卸载时据此快照要撤销哪些服务）。
        """
        value = validate_service_name(name)
        if impl is None:
            raise TypeError("ctx.provide 的 impl 不能是 None")
        state = self._state
        declared = self._declared_provides()
        if declared and value not in declared:
            raise ValueError(f"服务 {value} 未在 manifest.provides 中声明")
        owner = _SERVICES.get(value)
        if owner is not None and owner[0] != self.name:
            raise ValueError(f"服务 {value} 已由插件 {owner[0]} 提供")
        _SERVICES[value] = (self.name, impl)
        self._bump_hook("service")
        provides = getattr(state, "provides", None) if state is not None else None
        if isinstance(provides, list) and value not in provides:
            provides.append(value)
        logger.info("[插件] {} 提供服务 {}", self.name, value)
        return impl

    def service(self, name: str, default: Any = _MISSING) -> Any:
        """取用别处提供的服务实现；拿不到时返回 ``default`` 或抛异常。

        **约定（必须遵守，否则会出现最难查的那类 bug）**：消费方每次使用时调用
        ``ctx.service(...)``，**不得把返回的实现缓存在模块全局里**。提供方重载后
        旧对象就失效了（它的定时任务被取消、模块缓存被清），缓存下来的引用依然
        能被调用，但副作用再也落不到真实插件上——不报错、不崩、只是「没反应」。

        - 命中返回实现；
        - 未命中且显式传了 ``default``（含 ``None``）→ 返回 ``default``；
        - 未命中且没传 → :class:`ServiceUnavailable`。
        """
        entry = _SERVICES.get(name) if isinstance(name, str) else None
        if entry is not None:
            return entry[1]
        if default is not _MISSING:
            return default
        raise ServiceUnavailable(f"服务不可用: {name}")

    # ---- j) 通用面板槽位（Part 2B） ----

    def register_panel(
        self,
        panel_id: str,
        title: str,
        provider: Callable[[], Any],
        *,
        kind: Literal["kv", "list", "markdown"] = "kv",
        description: str = "",
        order: int = 100,
    ) -> str:
        """登记一块只读面板，返回 ``panel_id``（便于链式/记名）。

        四条硬规则，全部**当场抛错**——面板是给用户看的东西，写错了宁可在
        ``register()`` 里立刻炸（走 loader 的加载失败回滚），也不要留到用户点开
        设置面板时才看到一块空卡片或一个 500：

        - ``panel_id`` 不匹配 :data:`PANEL_ID_RE`（小写字母开头、1–32 字符）
          → ``ValueError``；
        - ``title`` 非字符串 / 去空白后为空 / 超过 40 字 → ``ValueError``；
        - ``kind`` 不在 ``("kv", "list", "markdown")`` 里 → ``ValueError``；
        - ``provider`` 不可调用 → ``TypeError``。

        单插件最多 :data:`_PANEL_MAX_PER_PLUGIN` 块；**同名 id 是覆盖**（不占新名额），
        因为「重载后重新登记同一块面板」是最常见的路径。

        登记成功后：``_PANELS`` 记 spec、``hooks["panel"]`` 计数 +1、面板 id 追加进
        ``state.panels``（去重；卸载时据此回溯）。
        """
        if not isinstance(panel_id, str) or PANEL_ID_RE.fullmatch(panel_id) is None:
            raise ValueError(
                f"面板 id 不合法: {panel_id!r}（要求小写字母开头、"
                f"只用小写字母/数字/下划线/连字符，长度 1–32）"
            )
        if not isinstance(title, str) or not title.strip():
            raise ValueError(f"面板 {panel_id} 的 title 不能为空")
        title = title.strip()
        if len(title) > _PANEL_TITLE_MAX:
            raise ValueError(
                f"面板 {panel_id} 的 title 不能超过 {_PANEL_TITLE_MAX} 个字符: {title}")
        if kind not in ("kv", "list", "markdown"):
            raise ValueError(
                f"面板 {panel_id} 的 kind 不支持: {kind!r}（只允许 kv / list / markdown）")
        if not callable(provider):
            raise TypeError(f"面板 {panel_id} 的 provider 必须可调用")
        if isinstance(order, bool) or not isinstance(order, int):
            raise TypeError(f"面板 {panel_id} 的 order 必须是整数")
        panels = _PANELS.setdefault(self.name, {})
        if panel_id not in panels and len(panels) >= _PANEL_MAX_PER_PLUGIN:
            raise ValueError(
                f"插件 {self.name} 的面板数量已达上限 {_PANEL_MAX_PER_PLUGIN}")
        panels[panel_id] = PanelSpec(
            plugin=self.name,
            id=panel_id,
            title=title,
            kind=kind,
            description=str(description or ""),
            order=order,
            provider=provider,
        )
        self._bump_hook("panel")
        recorded = getattr(self._state, "panels", None) if self._state is not None else None
        if isinstance(recorded, list) and panel_id not in recorded:
            recorded.append(panel_id)
        logger.info("[插件] {} 登记面板 {}/{}（{}）", self.name, self.name, panel_id, kind)
        return panel_id

    def _declared_provides(self) -> list[str]:
        """manifest / PLUGIN_META 声明的 ``provides``（宽松读取，写坏当没声明）。"""
        meta = getattr(self._state, "meta", None) if self._state is not None else None
        if not isinstance(meta, dict):
            return []
        raw = meta.get("provides")
        if not isinstance(raw, (list, tuple)):
            return []
        return [item for item in raw if isinstance(item, str)]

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


# ---- Part 2B：面板查询与渲染 ----

def panel_specs(plugin: str | None = None) -> list[PanelSpec]:
    """已登记的面板声明快照，按 ``(plugin, order, id)`` 升序。

    排序键里带上 ``plugin``：不传 ``plugin`` 时是「全部插件的面板」，调用方
    （管理面板列表接口）不该再自己排一次——同一份顺序在前后端之间只有这一个定义。
    ``order`` 相同时用 id 兜底，保证同一份注册表每次排出同一个顺序（列表渲染
    不该在两次刷新之间无端换位）。
    """
    if plugin is not None:
        specs = list(_PANELS.get(plugin, {}).values())
    else:
        specs = [spec for group in _PANELS.values() for spec in group.values()]
    return sorted(specs, key=lambda spec: (spec.plugin, spec.order, spec.id))


def _panel_payload(spec: PanelSpec) -> dict:
    """一块面板的空载荷（成功与两种失败分支共用同一形状，前端不必分支解析）。"""
    return {
        "ok": True,
        "plugin": spec.plugin,
        "id": spec.id,
        "title": spec.title,
        "kind": spec.kind,
        "kv": [],
        "items": [],
        "markdown": "",
        "error": "",
    }


def _clip(value: Any, limit: int) -> str:
    """把任意值转成不超过 ``limit`` 字符的字符串（``None`` → 空串）。"""
    if value is None:
        return ""
    text = value if isinstance(value, str) else str(value)
    return text[:limit]


def _normalize_kv(data: Any) -> list[dict] | None:
    """``kv`` 面板归一：``dict`` / ``[[label, value]]`` / ``[{label, value}]``。"""
    pairs: list[tuple[Any, Any]] = []
    if isinstance(data, dict):
        pairs = list(data.items())
    elif isinstance(data, (list, tuple)):
        for item in data:
            if isinstance(item, dict):
                if "label" not in item and "value" not in item:
                    return None
                pairs.append((item.get("label"), item.get("value")))
            elif isinstance(item, (list, tuple)) and len(item) == 2:
                pairs.append((item[0], item[1]))
            else:
                return None
    else:
        return None
    return [
        {"label": _clip(label, _KV_LABEL_MAX), "value": _clip(value, _KV_VALUE_MAX)}
        for label, value in pairs[:_KV_MAX_ENTRIES]
    ]


def _normalize_list(data: Any) -> list[dict] | None:
    """``list`` 面板归一：``[str | {title, subtitle, meta}]``。"""
    if not isinstance(data, (list, tuple)):
        return None
    entries: list[dict] = []
    for item in data[:_LIST_MAX_ENTRIES]:
        if isinstance(item, str):
            entries.append({"title": _clip(item, _LIST_TITLE_MAX),
                            "subtitle": "", "meta": ""})
        elif isinstance(item, dict):
            entries.append({
                "title": _clip(item.get("title"), _LIST_TITLE_MAX),
                "subtitle": _clip(item.get("subtitle"), _LIST_SUBTITLE_MAX),
                "meta": _clip(item.get("meta"), _LIST_META_MAX),
            })
        else:
            return None
    return entries


def _normalize_panel_data(kind: str, data: Any) -> dict | None:
    """按 ``kind`` 归一 provider 的返回值；类型不符返回 None（由调用方折成 error）。"""
    if kind == "kv":
        entries = _normalize_kv(data)
        return None if entries is None else {"kv": entries}
    if kind == "list":
        entries = _normalize_list(data)
        return None if entries is None else {"items": entries}
    if kind == "markdown":
        return None if not isinstance(data, str) else {"markdown": data[:_MARKDOWN_MAX_CHARS]}
    return None


async def _run_panel_provider(provider: Callable[[], Any]) -> Any:
    """执行 provider（sync 丢线程池，async 直接 await），统一套渲染超时。

    sync provider 显式带上 ``contextvars`` 快照，与 ``run_after_turn_hooks`` 对
    sync 钩子的做法一致：插件在 provider 里读 ``current_user_id`` 这类
    ContextVar 时，线程池里默认拿不到调用方的上下文。
    """
    if inspect.iscoroutinefunction(provider):
        return await asyncio.wait_for(provider(), timeout=_PANEL_RENDER_TIMEOUT)
    ctx_copy = contextvars.copy_context()
    result = await asyncio.wait_for(
        asyncio.to_thread(ctx_copy.run, provider), timeout=_PANEL_RENDER_TIMEOUT)
    if inspect.isawaitable(result):
        result = await asyncio.wait_for(result, timeout=_PANEL_RENDER_TIMEOUT)
    return result


async def render_panel(plugin: str, panel_id: str) -> dict | None:
    """渲染一块面板；面板不存在返回 ``None``，其余情况一律返回一份载荷。

    三种失败都不抛给请求层（``ok=False`` + ``error``）：

    - provider 抛异常 → ``error = "<异常类型>: <信息>"``；
    - provider 超时（> :data:`_PANEL_RENDER_TIMEOUT`）→ ``error = 渲染超时…``；
    - 返回值类型与 ``kind`` 不符 → ``error = 面板数据格式不符…``。

    ``CancelledError`` **向上抛**：那是请求被取消 / 进程收尾，不属于「面板坏了」，
    吞掉会让取消信号在这条调用链上消失。
    """
    group = _PANELS.get(plugin) if isinstance(plugin, str) else None
    spec = group.get(panel_id) if group else None
    if spec is None:
        return None
    payload = _panel_payload(spec)
    try:
        data = await _run_panel_provider(spec.provider)
    except asyncio.CancelledError:
        raise
    except DatabaseLockedError:
        raise
    except (asyncio.TimeoutError, TimeoutError):
        logger.warning("[插件面板] {}/{} 渲染超时（{}s）",
                       spec.plugin, spec.id, _PANEL_RENDER_TIMEOUT)
        payload.update(ok=False, error=f"面板渲染超时（>{_PANEL_RENDER_TIMEOUT}s）")
        return payload
    except Exception as e:  # noqa: BLE001 - provider 是插件代码，什么都能抛
        logger.exception("[插件面板] {}/{} 渲染失败（已折成 error 返回）", spec.plugin, spec.id)
        payload.update(ok=False, error=f"{type(e).__name__}: {e}")
        return payload
    normalized = _normalize_panel_data(spec.kind, data)
    if normalized is None:
        payload.update(ok=False, error=_PANEL_KIND_MISMATCH)
        return payload
    payload.update(normalized)
    return payload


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


# ---- Part 2A：服务注册表的只读查询 ----
#
# 全部返回**副本**：调用方拿去改造（比如给管理面板拼响应）不该影响真实注册表。
# 这三个函数同时也是 ``loader`` 的依赖入口——loader 通过
# ``set_service_provider_resolver`` 单向注入 ``service_provider``，不解本模块。

def service_registry() -> dict[str, str]:
    """``{服务名: 提供方插件名}`` 快照（诊断/管理面板用）。"""
    return {svc: provider for svc, (provider, _impl) in _SERVICES.items()}


def service_provider(name: str) -> str | None:
    """某个服务当前的提供方插件名；未注册返回 ``None``。"""
    entry = _SERVICES.get(name) if isinstance(name, str) else None
    return entry[0] if entry is not None else None


def plugin_provided_services(plugin_name: str) -> list[str]:
    """某插件当前提供的全部服务名（排序；卸载级联与诊断用）。"""
    return sorted(svc for svc, (provider, _impl) in _SERVICES.items()
                  if provider == plugin_name)


# ---- 卸载清理 ----

def cleanup_plugin(name: str) -> list[str]:
    """撤销插件注册的全部能力，返回它提供过、因而被撤销的服务名。

    覆盖：定时任务 / 四类文本钩子 / 路由 / 事件订阅 / provider / router /
    after_turn·before_tool·after_tool 三条生命周期插槽 / **提供的服务**（Part 2A）。
    注入给 ``ToolRegistry`` 的 observer 不在此列——它不是插件的东西（见文末）。

    服务的撤销必须在这里做（而不是留给 loader）：本表是「插件名下有什么」的
    唯一真相源，谁登记谁清理。返回值供 loader 判断「要不要级联下线下游」。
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
    # Part 2A：撤销本插件提供的服务（只摘自己名下那些，别人的不动）。
    revoked = [svc for svc, (provider, _impl) in _SERVICES.items() if provider == name]
    for svc in revoked:
        _SERVICES.pop(svc, None)
        logger.info("[插件] {} 撤销服务 {}", name, svc)
    # Part 2B：面板整组摘掉（插件卸载后管理面板不该还留着一块点开就 404 的卡片）。
    _PANELS.pop(name, None)
    return sorted(revoked)


def cleanup_all_plugins() -> list[str]:
    """撤销全部插件登记的能力（应用 lifespan 收尾调用），返回被清理的插件名。

    与 :func:`cleanup_plugin` 只差范围。为什么需要它：插件的常驻定时任务挂在
    ``_SCHED_TASKS`` 上，不在 ``app._bg_tasks`` 里——事件循环关闭时若没人取消，
    它们会在解释器退出时变成 "Task was destroyed but it is pending" 噪声，
    而「谁注册的任务谁负责取消」这条契约在插件系统里也只有这里能兑现。

    Part 2A：``_SERVICES`` 的键是**服务名**而不是插件名，所以要先把它里面的
    提供方名字并进待清理集合——否则「只在服务表里出现过」的插件会被漏掉，
    服务注册表收完尾还留着条目（下一次加载就会撞「已由插件 X 提供」）。
    """
    names: set[str] = set()
    for registry in (_SCHED_TASKS, _SYSTEM_PROMPT_HOOKS, _USER_MSG_HOOKS, _REPLY_HOOKS,
                     _ROUTES, _EVENT_SUBSCRIPTIONS, _CONTEXT_PROVIDERS, _PLUGIN_ROUTERS,
                     _CONFIG_LISTENERS, _AFTER_TURN_HOOKS, _BEFORE_TOOL_HOOKS,
                     _AFTER_TOOL_HOOKS, _PANELS):
        names.update(registry)
    names.update(provider for provider, _impl in _SERVICES.values())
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

# Part 2A：同一条单向注入。``plugins.loader`` 要问「这个服务此刻有没有人提供」
# （运行期守卫 + 级联恢复都靠它），但 loader 不认识本模块——服务注册表在这里，
# 而本模块在模块级 import loader。所以由本模块在 import 期把查询函数交给 loader：
# 依赖方向始终是 context → loader，没有回头边。
set_service_provider_resolver(service_provider)

# Part 2B：面板同理。``loader.plugin_states()`` 要给管理面板透出每个插件的面板
# 摘要，但同一张表在 context 里、且 loader 不能在模块级 import context（成环）。
# 仍然走「context 在 import 期注入查询函数」这条单向边。
set_panel_specs_resolver(panel_specs)
