# -*- coding: utf-8 -*-
"""插件系统 v2：自动发现并加载 plugins/*.py（对标 Harness 的插件扩展）。

插件 = 项目根下 plugins/ 目录里的一个 Python 文件，暴露 `register(ctx)`（或无参 `register()`），
在函数内通过 ToolRegistry.register_func 注册工具，或通过 ctx 注册更多能力：

```python
PLUGIN_META = {"name": "示例", "version": "1.0.0", "description": "演示插件", "author": "you"}

def register(ctx):
    def my_tool(**kw):
        return "hello"
    ToolRegistry.register_func(name="my_tool", description="…", func=my_tool,
                               input_schema={"type": "object", "properties": {}})
    ctx.schedule(60, my_job)          # 定时任务（卸载自动取消）
    ctx.on_system_prompt(lambda: "今天天气晴")   # 系统提示注入
    ctx.route("GET", "/status", handler)         # HTTP 路由 → /plugins/示例/status
    ctx.on_user_message(lambda t: t)             # 用户消息钩子（可改写）
    ctx.on_reply(lambda r: r)                    # 回复钩子（可改写）
```

加载顺序：先内置工具，后插件（插件可覆盖同名工具，插件优先级更高）。

卸载语义（v2 修复）：加载前对全部工具做快照；卸载时移除插件工具，并把被覆盖的
内置工具按快照精确恢复 —— 不会残留，也不会丢内置。

热加载：`start_watch()` 启动后台任务监听 plugins/ 目录，新增/修改/删除 .py 文件时
自动加载/重载/卸载，无需重启服务。禁用的插件（data/plugins.json）不加载。

Phase 1 Slice 1.4（插件 v3 能力面）：插件可以用 ``PLUGIN_META["ui_capabilities"]``
声明自己点亮哪些**界面能力**，本模块负责汇总（``ui_capabilities()`` /
``has_capability()`` / ``is_plugin_enabled()``），``/api/meta`` 与 ``/api/plugins``
把它透给前端，前端据此决定显示哪些面板。能力一律**从已加载且未禁用的插件**现算，
不做缓存——启停插件后能力面必须立刻跟着变（缓存会让「点了禁用但界面没变」）。

微内核插件基建 Slice 1（目录级插件包 + 自描述配置）：插件不再只能是
``plugins/<name>.py``，也可以是一个目录包 ``plugins/<name>/``（带
``manifest.json`` 自描述 + 入口 ``plugin.py`` / ``__init__.py``）。两种形态统一
解析成 :class:`PluginSource`，加载/热加载/启停/源码预览/配置读写全部走同一条
路径；manifest 里的 ``config_schema`` 声明插件可配置项（类型/默认值/上下界/
可选项），由 :func:`normalize_config_schema` 规范化、由
``backend/plugins/context.py`` 校验并落盘。

Part 2A（插件间 Service 依赖）：manifest / ``PLUGIN_META`` 可以用
``provides`` / ``requires`` 声明「我提供哪些服务」「我依赖哪些服务」，插件在
``register()`` 里用 ``ctx.provide(name, impl)`` 落地、用 ``ctx.service(name)``
取用（实现与注册表在 ``backend/plugins/context.py``）。本模块负责**顺序与
生命周期**：

- 加载顺序由 :func:`_dependency_order` 按 ``requires`` 做 Kahn 拓扑排序给出
  （同层按插件名升序），提供方永远先于消费方加载——所以「提供方名字字母序
  在后」不再需要用户手工调顺序；
- 注定失败的插件（依赖无人提供 / 提供方被禁用 / 成环）在**不执行模块代码**的
  前提下记为 ``loaded=False`` 并写明原因，工具与钩子一个都不会半注册；
- 卸载走「级联下线」：提供方下线后，依赖其服务的下游插件一并卸载（只改内存
  状态，不写 ``plugins.json``，用户没禁用它们）；提供方恢复后
  :func:`_retry_dependents` 自动把它们重新拉起来。
"""
from __future__ import annotations

import asyncio
import importlib.util
import inspect
import json
import math
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Literal

from ..core.config import config
from ..core.log import logger
from ..tools.base import FunctionTool, ToolRegistry

# 插件目录：项目根下 plugins/
PLUGINS_DIR = Path(__file__).resolve().parents[2] / "plugins"

# 禁用状态持久化文件：默认 data/plugins.json；测试/部署可随数据目录隔离。
_STATE_FILE = config.data_dir / "plugins.json"

# 出厂默认禁用的插件（Phase 0 Slice 0.3 起只有 system）。
#
# system = 本机操控（system_info / 进程 / 窗口 / 截图 / 剪贴板 / 打开应用），
# 装完就能读屏、结束进程、启动任意程序——默认发行版不该自带这份能力面，
# 需要的人在插件管理里点「启用」即可（启用会写 plugins.json 持久化，之后
# 热加载/重启都保持启用）。
#
# Prune-1（2026-10 极简地基）：tavern_bridge / world_feeds 两个功能插件已物理
# 删除，出厂禁用清单不再提及它们。
#
# 语义边界很重要：默认禁用只在「状态文件不存在」（= 全新安装 / 用户从未
# 改过插件开关）时生效。一旦用户启用过某个默认禁用插件，plugins.json 里就
# 不再含它，之后即使升级代码也不会被重新禁用——不能让默认值覆盖用户的
# 显式选择。
DEFAULT_DISABLED_PLUGINS: frozenset[str] = frozenset({"system"})


def plugin_name_ok(name: str) -> bool:
    """插件名必须是非空、纯 [A-Za-z0-9_-] 的单层文件名。

    拒绝 ../、子目录、空串等越界名——enable/reload/source 等 API 用 name
    拼路径前先过此校验（纵深防御，与 source 端点的 is_relative_to 一致）。
    """
    return bool(name) and all(ch.isalnum() or ch in "_-" for ch in name)


# ==========================================================================
# 插件间服务名（Part 2A：provides / requires 共用同一套规则）
# ==========================================================================
#
# 规则的权威定义放在 loader 而不是 context：严格加载路径（manifest 校验）与
# 运行期注册（``ctx.provide``）必须用同一套判定，否则会出现「manifest 通过、
# provide 拒绝」这种自相矛盾的状态。而 context 在模块级 import loader（取配置
# schema），把规则放 context 会让 loader 反向依赖它 → 立刻成环；函数内 import
# 又是架构水位明令禁止的坏结构。所以这里定义、context 再导出一次
# （见 ``backend/plugins/context.py`` 的 import 区）。
#
# 形如 ``demo.echo`` / ``tts.local``：小写字母开头，点分段，段内允许数字与下划线。

#: 服务名合法形态（点分小写标识符，不允许大写/连字符/连续点）。
SERVICE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$")

#: 服务名长度上限：够长到能表达命名空间，又短到不会在日志/界面上撑爆一行。
SERVICE_NAME_MAX_LEN = 64

#: 服务可用性查询（服务名 → 提供方插件名 | None），由 ``plugins/context.py``
#: 在 import 期注入。方向是**单向**的（context → loader），与
#: ``ToolRegistry.set_tool_observers`` 同一套路：loader 不认识 context，
#: 但需要问它「这个服务现在能拿到吗」。
_SERVICE_PROVIDER_RESOLVER: Callable[[str], str | None] | None = None


def validate_service_name(name: str) -> str:
    """校验服务名，合法则原样返回，否则抛 ``ValueError``（带人话原因）。"""
    if not isinstance(name, str):
        raise ValueError(f"服务名必须是字符串（实得 {type(name).__name__}）")
    if not name:
        raise ValueError("服务名不能为空")
    if len(name) > SERVICE_NAME_MAX_LEN:
        raise ValueError(f"服务名不能超过 {SERVICE_NAME_MAX_LEN} 个字符: {name}")
    if SERVICE_NAME_RE.fullmatch(name) is None:
        raise ValueError(
            f"服务名不合法: {name}（要求形如 demo.echo：小写字母开头、点分段，"
            f"只允许小写字母/数字/下划线）"
        )
    return name


def set_service_provider_resolver(resolver: Callable[[str], str | None] | None) -> None:
    """注入服务可用性查询（供 ``plugins/context.py`` 在 import 期调用一次）。"""
    global _SERVICE_PROVIDER_RESOLVER
    _SERVICE_PROVIDER_RESOLVER = resolver


#: 面板声明查询（插件名 → PanelSpec 列表），同样由 ``plugins/context.py`` 在
#: import 期注入。为什么不直接 ``from .context import panel_specs``：context 在
#: 模块级 import 本模块（取配置 schema），反向的模块级 import 会立刻成环；函数内
#: import 又是架构水位明令禁止的坏结构。所以沿用服务表那条**单向注入**。
#:
#: 未注入时（单跑 loader 的脚本/用例）返回空列表——那时没有任何插件上下文，
#: 也就没有任何面板被登记过，报「没有面板」是事实而不是降级。
_PANEL_SPECS_RESOLVER: Callable[[str], list] | None = None


def set_panel_specs_resolver(resolver: Callable[[str], list] | None) -> None:
    """注入面板声明查询（供 ``plugins/context.py`` 在 import 期调用一次）。"""
    global _PANEL_SPECS_RESOLVER
    _PANEL_SPECS_RESOLVER = resolver


def _panel_summaries(name: str) -> list[dict]:
    """某插件的面板摘要（``id`` / ``title`` / ``kind``），供管理面板画按钮。

    只透这三项：前端列表只需要「画哪些按钮、点名哪一块」，description/order
    属于详情（点开时由 ``/api/plugins/{name}/panels/{panel_id}`` 一并回）。
    """
    resolver = _PANEL_SPECS_RESOLVER
    if resolver is None:
        return []
    try:
        specs = resolver(name)
    except Exception:  # noqa: BLE001 - 状态快照不该因为面板查询失败而 500
        logger.exception("[插件] {} 的面板声明查询失败（按无面板处理）", name)
        return []
    return [{"id": spec.id, "title": spec.title, "kind": spec.kind} for spec in specs]


def _service_is_ready(name: str) -> bool:
    """该服务此刻是否已注册（未注册 = 消费方不该加载，或该被级联下线）。

    没有注入解析器时一律当作「不可用」：单跑 loader（不经过插件上下文）这种
    场景下没有任何服务真的存在，报「依赖未就绪」比假装就绪更接近事实。
    """
    resolver = _SERVICE_PROVIDER_RESOLVER
    return resolver is not None and resolver(name) is not None


# ==========================================================================
# 插件来源（Slice 1：目录级插件包 + 单文件插件统一成 PluginSource）
# ==========================================================================
#
# 单文件插件的既有语义（plugins/<name>.py）一个字都不改；目录包只是多了一种
# 承载形式：plugins/<name>/ 下放一个自描述的 manifest.json + 入口 .py。
# 两者统一解析成 :class:`PluginSource` 之后，加载 / 热加载 / 启停 / 源码预览 /
# 配置 API 全部走同一条路径——不再有一处是 `PLUGINS_DIR / f"{name}.py"` 的
# 硬编码，目录包因此不会在某个端点上「神秘消失」。
#
# 目录包目录名**必须**带 manifest.json 才算插件包：这样 `plugins/_drafts/`、
# `plugins/__pycache__/` 之类普通子目录不会被误当成插件。


@dataclass(frozen=True)
class PluginSource:
    """一个插件的物理来源（单文件 .py 或目录级插件包）。

    - ``kind == "file"``：``plugins/<name>.py``。``root`` 是所在目录（= plugins/），
      ``entry`` 就是那个 .py，``manifest`` 为 None。
    - ``kind == "package"``：``plugins/<name>/`` 目录包。``root`` 是包目录，
      ``entry`` 是真正执行的入口 .py（``manifest.entry`` 优先，其次
      ``plugin.py`` → ``__init__.py``），``manifest`` 是 ``root/manifest.json``。
    """

    kind: Literal["file", "package"]
    root: Path                    # 单文件：文件所在目录；目录包：包目录本身
    entry: Path                   # 实际执行的 .py 入口
    manifest: Path | None = None  # 目录包才有


#: 目录包在 manifest 未声明 ``entry`` 时依次尝试的入口文件名。
_PACKAGE_ENTRY_NAMES: tuple[str, ...] = ("plugin.py", "__init__.py")


def _manifest_data_lenient(manifest_path: Path) -> dict | None:
    """尽力读一份 manifest.json：缺失 / 坏 JSON / 顶层非对象都返回 None（不抛）。"""
    try:
        raw = manifest_path.read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _package_entry_lenient(root: Path, manifest_path: Path) -> Path:
    """目录包入口的「尽力解析」：manifest.entry → plugin.py → __init__.py。

    刻意容错：这里只回答「这个目录包的入口看起来在哪」，供发现/管理 API 使用。
    真正加载时走 :func:`_package_meta_and_entry` 的严格校验，坏 manifest 与越界
    入口都由那条路径报出可读的 ``manifest.json: ...`` 错误。
    两者都找不到时返回 ``plugin.py`` —— 让 ``load_plugin`` 报「缺少入口文件」，
    而不是在解析阶段就静默把插件从列表里抹掉（用户看不到任何原因）。
    """
    data = _manifest_data_lenient(manifest_path)
    declared = (data or {}).get("entry")
    if isinstance(declared, str) and declared.strip():
        candidate = root / declared
        try:
            resolved = candidate.resolve()
            if resolved.is_relative_to(root.resolve()) and resolved.is_file():
                return resolved
        except (OSError, ValueError):
            pass
        # 越界或不存在：原样返回候选路径。加载时会被严格校验拦下；
        # 源码预览端点另有 is_relative_to 兜底（见 api/plugins.py）。
        return candidate
    for filename in _PACKAGE_ENTRY_NAMES:
        path = root / filename
        if path.is_file():
            return path
    return root / _PACKAGE_ENTRY_NAMES[0]


def _package_source(pkg_dir: Path) -> PluginSource:
    """把一个目录包目录解析成 :class:`PluginSource`（容错版，不抛异常）。"""
    root = Path(pkg_dir)
    manifest_path = root / "manifest.json"
    return PluginSource(kind="package", root=root,
                        entry=_package_entry_lenient(root, manifest_path),
                        manifest=manifest_path)


def _read_manifest(manifest_path: Path) -> dict:
    """严格读取 manifest.json；任何问题都以 ``manifest.json:`` 开头的 ValueError 抛出。"""
    try:
        raw = manifest_path.read_text(encoding="utf-8")
    except OSError as e:
        raise ValueError(f"manifest.json: 无法读取（{e}）") from e
    try:
        data = json.loads(raw)
    except ValueError as e:  # JSONDecodeError 是 ValueError 的子类
        raise ValueError(f"manifest.json: 不是合法 JSON（{e}）") from e
    if not isinstance(data, dict):
        raise ValueError("manifest.json: 顶层必须是 JSON 对象")
    return data


def _declared_entry(root: Path, manifest: dict) -> Path | None:
    """解析 manifest 声明的 ``entry``（相对包根）；越界/不存在分别报错。

    越界检查用 ``is_relative_to`` 而不是字符串前缀：``plugins/a`` 与
    ``plugins/ab`` 这类同前缀目录不会被混淆，``..`` 也一并挡掉。
    """
    declared = manifest.get("entry")
    if not (isinstance(declared, str) and declared.strip()):
        return None
    entry = (root / declared).resolve()
    if not entry.is_relative_to(root.resolve()):
        raise ValueError("manifest.json: 入口路径越界")
    if not entry.is_file():
        raise ValueError("manifest.json: 缺少入口文件")
    return entry


def _package_meta_and_entry(root: Path, manifest_path: Path | None) -> tuple[dict, Path]:
    """目录包的 ``(manifest 数据, 入口文件)``；失败抛带上下文的 ValueError。"""
    path = Path(manifest_path) if manifest_path is not None else (root / "manifest.json")
    data = _read_manifest(path)
    entry = _declared_entry(root, data)
    if entry is not None:
        return data, entry
    for filename in _PACKAGE_ENTRY_NAMES:
        candidate = root / filename
        if candidate.is_file():
            return data, candidate
    raise ValueError("缺少入口文件")


def resolve_plugin_source(name: str, plugins_dir: Path | None = None) -> PluginSource | None:
    """解析插件名对应的来源：目录包优先，其次单文件；不合法/不存在返回 None。

    ``plugins_dir`` 缺省取模块级 ``PLUGINS_DIR``（**函数内**取，不在默认参数里
    固化——测试与脚本会在运行期把它指到临时目录）。
    """
    if not plugin_name_ok(name) or name.startswith("_"):
        return None
    d = Path(plugins_dir) if plugins_dir is not None else PLUGINS_DIR
    pkg_dir = d / name
    if pkg_dir.is_dir() and (pkg_dir / "manifest.json").is_file():
        return _package_source(pkg_dir)
    py_file = d / f"{name}.py"
    if py_file.is_file():
        return PluginSource(kind="file", root=d, entry=py_file, manifest=None)
    return None


def _discover_plugins(plugins_dir: Path) -> dict[str, PluginSource]:
    """扫描插件目录，返回 ``插件名 → PluginSource``（供加载与热加载共用）。

    规则：
    - 子目录：忽略 ``_`` 开头与 ``__pycache__``，名字必须过得去 ``plugin_name_ok``，
      且含 ``manifest.json``，才算目录包；
    - ``*.py``：忽略 ``_`` 开头，文件名（去后缀）过 ``plugin_name_ok``；
    - 同名冲突（``foo.py`` 与 ``foo/`` 同时存在）：**目录包优先**，单文件跳过并告警——
      目录包是「更完整的那份」（自带 manifest 与包内模块），静默择优比报错更符合
      热加载「不因一个冲突卡住整轮扫描」的语义。
    """
    found: dict[str, PluginSource] = {}
    d = Path(plugins_dir)
    if not d.is_dir():
        return found
    try:
        children = sorted(d.iterdir())
    except OSError:
        return found
    for child in children:
        if not child.is_dir():
            continue
        if child.name.startswith("_") or child.name == "__pycache__":
            continue
        if not plugin_name_ok(child.name):
            continue
        if not (child / "manifest.json").is_file():
            continue
        found[child.name] = _package_source(child)
    for path in sorted(d.glob("*.py")):
        if path.name.startswith("_"):
            continue
        name = path.stem
        if not plugin_name_ok(name):
            continue
        if name in found:
            logger.warning("[插件] 同名冲突：{} 同时存在目录包与单文件，目录包优先（跳过 {}）",
                           name, path.name)
            continue
        found[name] = PluginSource(kind="file", root=d, entry=path, manifest=None)
    return found


def _coerce_source(value: Path | PluginSource) -> PluginSource | None:
    """把 ``Path`` / :class:`PluginSource` 统一成 PluginSource（Path 可为 .py 或包目录）。"""
    if isinstance(value, PluginSource):
        return value
    try:
        path = Path(value)
    except TypeError:
        return None
    if path.is_dir():
        return _package_source(path)
    return PluginSource(kind="file", root=path.parent, entry=path, manifest=None)


def _source_name(source: PluginSource) -> str:
    """插件名：目录包取包目录名，单文件取入口文件名（去后缀）。"""
    return source.root.name if source.kind == "package" else source.entry.stem


def _source_mtime(source: PluginSource) -> float:
    """来源的「内容新鲜度」时间戳。

    目录包取 manifest 与入口的**最大值**：只改 manifest（例如调整 config_schema
    或 display 元信息）也必须触发重载，否则前端看到的还是旧声明。
    """
    if source.kind == "package":
        return max(_safe_mtime(source.manifest), _safe_mtime(source.entry))
    return _safe_mtime(source.entry)


# 轮询间隔（秒）
_WATCH_INTERVAL = 2.0


# 禁用状态缓存：(文件 mtime, 集合)——热加载每 2s 轮询多次调用 _load_disabled，
# mtime 未变直接用缓存，避免反复磁盘 IO
_disabled_cache: tuple[float, set[str]] | None = None

#: 改名插件映射：状态文件里的**旧名** → **现名**。
#:
#: 插件名是持久化状态（``data/plugins.json``）与能力面的对外标识。插件从单文件
#: ``desktop_sensory_voice.py`` 收口成目录包 ``plugins/desktop_awareness/`` 之后，
#: 老用户状态文件里留的还是旧名——不映射的话「他明明禁用过，升级后却自己开起来
#: 了」，反过来手动启用过的也会失效。
#:
#: 只做**读时映射**（解析后改名，不回写文件）：写回会把用户没做过的事情记成事实，
#: 且升级再降级时旧版本读不懂新名字。``DEFAULT_DISABLED_PLUGINS`` 分支不经过这里
#: ——出厂默认清单里从来只有新名，没有历史包袱。
_RENAMED_PLUGINS: dict[str, str] = {
    "desktop_sensory_voice": "desktop_awareness",
}


def _load_disabled() -> set[str]:
    """读取持久化的禁用插件集合（带 mtime 缓存）。

    文件缺失（全新安装 / 从未改过插件开关）时返回 ``DEFAULT_DISABLED_PLUGINS``
    ——出厂默认禁用的插件（见上方常量）；文件损坏时返回空集（宁可多加载，
    也不要因为一个坏 JSON 把所有插件锁死，用户还能在管理面板里改回来）。

    读出来的名字按 :data:`_RENAMED_PLUGINS` 归一（旧名 → 现名），否则改过名的
    插件会绕开禁用记录。
    """
    global _disabled_cache
    try:
        mtime = _STATE_FILE.stat().st_mtime
    except FileNotFoundError:
        # 不写缓存：这个分支可能在用户点「启用」前被反复调用（热加载每 2s 一次），
        # 返回一份新 set 也避免调用方（set_disabled）就地修改到共享常量。
        return set(DEFAULT_DISABLED_PLUGINS)
    except OSError:
        mtime = 0.0
    cached = _disabled_cache
    if cached is not None and cached[0] == mtime:
        return cached[1]
    try:
        data = json.loads(_STATE_FILE.read_text(encoding="utf-8"))
        disabled = ({_RENAMED_PLUGINS.get(str(n), str(n))
                     for n in data.get("disabled", [])}
                    if isinstance(data, dict) else set())
    except FileNotFoundError:
        # stat 与 read 之间被删掉：按「全新安装」处理，与上面的默认禁用语义一致
        return set(DEFAULT_DISABLED_PLUGINS)
    except Exception:
        logger.exception("[插件] 禁用状态文件读取失败（忽略）")
        disabled = set()
    _disabled_cache = (mtime, disabled)
    return disabled


def _save_disabled(disabled: set[str]) -> None:
    global _disabled_cache
    try:
        _STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        _STATE_FILE.write_text(
            json.dumps({"disabled": sorted(disabled)}, ensure_ascii=False, indent=2),
            encoding="utf-8")
        _disabled_cache = None  # 失效缓存，下次读取以磁盘为准
    except Exception:
        logger.exception("[插件] 禁用状态写入失败")


@dataclass
class PluginState:
    """记录一个插件的加载状态，用于热加载对比与管理 API 展示。"""
    mtime: float = 0.0                    # 内容时间戳（目录包 = max(manifest, 入口)）
    meta: dict = field(default_factory=dict)          # PLUGIN_META（目录包合并 manifest）
    tools: list[str] = field(default_factory=list)    # 该插件注册的工具名
    overridden: dict[str, FunctionTool] = field(default_factory=dict)  # 被覆盖的旧工具快照
    owned: dict[str, FunctionTool] = field(default_factory=dict)  # 工具名 → 本插件注册的对象（卸载按对象归属判断）
    routes: list[str] = field(default_factory=list)   # 注册的 HTTP 路由（"METHOD /path"）
    tasks: list[str] = field(default_factory=list)    # 定时任务名
    hooks: dict[str, int] = field(default_factory=dict)  # 各类钩子数量
    loaded: bool = False                # 是否成功加载
    disabled: bool = False              # 是否被禁用（用户手动）
    error: str = ""                     # 最近一次加载失败的错误信息
    kind: str = "file"                  # 来源形态："file"（单文件）/ "package"（目录包）
    # Part 2A：服务依赖。provides 是**实际已注册**的服务（ctx.provide 落地的），
    # requires 是**声明**的依赖服务（manifest 写的，不随运行期变化）。
    provides: list[str] = field(default_factory=list)
    requires: list[str] = field(default_factory=list)
    # Part 2B：本插件登记过的面板 id（ctx.register_panel 落地的，去重保序）。
    # 卸载时不需要遍历它——``cleanup_plugin`` 按插件名整组 pop；
    # 留着是为了让「这个插件有哪些面板」在状态里可查（诊断/断言用）。
    panels: list[str] = field(default_factory=list)


#: 插件名 → 状态（进程内全局，供热加载与 API 使用）
_PLUGIN_STATE: dict[str, PluginState] = {}


def _meta_service_list(meta: dict, key: str) -> list[str]:
    """从一份 meta / manifest 里宽松取服务列表（``provides`` / ``requires``）。

    刻意容错：热加载的预读与状态快照都不该因为一份坏声明就抛异常——**严格校验
    只有一处**，即 :func:`_validate_service_decls`（目录包加载路径），它会以
    ``manifest.json: `` 开头的可读错误把插件挡在加载之外。这里只需回答「看起来
    声明了什么」：非 list、非字符串、名字不合法的条目一律丢弃。
    """
    if not isinstance(meta, dict):
        return []
    raw = meta.get(key)
    if not isinstance(raw, (list, tuple)):
        return []
    names: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        try:
            name = validate_service_name(item)
        except ValueError:
            continue
        if name not in names:
            names.append(name)
    return names


def _validate_service_decls(manifest: dict) -> tuple[list[str], list[str]]:
    """严格校验 manifest 的 ``provides`` / ``requires``，返回 ``(provides, requires)``。

    两条规矩：必须是字符串数组，每个名字都得过 :func:`validate_service_name`。
    报错一律以 ``manifest.json:`` 开头——管理面板要能直接说「坏在哪个字段、
    哪个值」，而不是只给一句「加载失败」。
    """
    if not isinstance(manifest, dict):
        return [], []
    parsed: dict[str, list[str]] = {}
    for key in ("provides", "requires"):
        raw = manifest.get(key)
        if raw is None:
            parsed[key] = []
            continue
        if not isinstance(raw, (list, tuple)):
            raise ValueError(f"manifest.json: {key} 必须是数组（实得 {type(raw).__name__}）")
        names: list[str] = []
        for item in raw:
            if not isinstance(item, str):
                raise ValueError(
                    f"manifest.json: {key} 里只能放字符串（实得 {type(item).__name__}）")
            try:
                name = validate_service_name(item)
            except ValueError as e:
                raise ValueError(f"manifest.json: {key} {e}") from e
            if name not in names:
                names.append(name)
        parsed[key] = names
    return parsed["provides"], parsed["requires"]


def _module_name(name: str) -> str:
    return f"plugin_{name}"


def _registered_tools_before() -> dict[str, FunctionTool]:
    """当前 ToolRegistry 里 name → FunctionTool 快照。"""
    return {t.name: t for t in ToolRegistry.list_tools()}


def _apply_overrides_owner(name: str, before: dict[str, FunctionTool],
                           after: dict[str, FunctionTool]) -> None:
    """把本次加载新注册/覆盖的工具标 owner=插件名（卸载恢复用）。"""
    for tname, tool in after.items():
        old = before.get(tname)
        if old is None or old is not tool:
            tool.owner = name


def _cleanup_context(name: str) -> None:
    """清理插件通过 ctx 注册的定时任务/钩子/路由（无 ctx 系统时静默跳过）。"""
    try:
        from .context import cleanup_plugin

        cleanup_plugin(name)
    except ImportError:
        pass
    except Exception:
        logger.exception("[插件] 上下文清理失败: {}", name)


def _build_ctx(name: str, state: PluginState):
    """构建插件上下文（无 ctx 系统时返回 None，插件用无参 register()）。"""
    try:
        from .context import PluginContext
    except ImportError:
        return None
    return PluginContext(name, state)


def _purge_module_cache(name: str) -> None:
    """清掉该插件的模块缓存：``plugin_<name>`` 以及全部 ``plugin_<name>.*``。

    目录包的子模块（``plugin_<name>.helper``）也挂在 sys.modules 上；只清顶层
    会让重载后的插件仍然 import 到上一版的子模块（改了 helper.py 却不生效）。
    """
    base = _module_name(name)
    for key in [k for k in list(sys.modules) if k == base or k.startswith(base + ".")]:
        sys.modules.pop(key, None)


def _load_module(source: PluginSource, name: str, state: PluginState):
    """加载插件模块并执行 register()，返回模块（失败抛异常由调用方捕获）。"""
    # 清理旧模块缓存，确保 import 的是磁盘最新内容
    _purge_module_cache(name)
    if source.kind == "package":
        manifest_data, entry = _package_meta_and_entry(source.root, source.manifest)
        # Part 2A：服务声明在这里严格校验（手动声明写错必须当场报出来，
        # 不能等到加载顺序计算时才发现）。坏声明 → ValueError("manifest.json: …")
        # → 走 load_plugin 的既有失败回滚。
        _validate_service_decls(manifest_data)
        # 目录包按「包」加载：__path__ 指向包目录，包内相对导入（from . import x）
        # 才能解析到 plugin_<name>.x
        search_paths: list[str] | None = [str(source.root)]
    else:
        manifest_data, entry = {}, source.entry
        search_paths = None
    spec = importlib.util.spec_from_file_location(
        _module_name(name), entry, submodule_search_locations=search_paths)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载模块: {entry}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[_module_name(name)] = module
    spec.loader.exec_module(module)
    # 元信息（可选）
    meta = getattr(module, "PLUGIN_META", None)
    module_meta = dict(meta) if isinstance(meta, dict) else {}
    # 目录包：manifest.json 是「对外声明」，优先级高于代码里的 PLUGIN_META
    state.meta = {**module_meta, **manifest_data} if source.kind == "package" else module_meta
    register = getattr(module, "register", None)
    if not callable(register):
        raise ValueError(f"插件 {entry.name} 未暴露 register() 函数")
    ctx = _build_ctx(name, state)
    if ctx is not None and _register_takes_arg(register):
        register(ctx)
    else:
        register()  # 无参 register()（v1 兼容）或无 ctx 系统
    # Part 2A：注册结束校验。manifest 声明了 provides 就必须真的 provide——
    # 「声明了却没注册」会让消费方按声明算出可用的顺序，运行期却拿不到服务，
    # 那种错误在加载期是看不见的。声明与实现不一致，一律当场失败并回滚。
    for svc in _meta_service_list(state.meta, "provides"):
        if svc not in state.provides:
            raise ValueError(f"声明 provides {svc} 但 register() 未调用 ctx.provide")
    # requires 是静态事实（manifest 写的），先记进状态供级联下线/恢复判断。
    state.requires = _meta_service_list(state.meta, "requires")
    return module


def _register_takes_arg(register) -> bool:
    """判断 register 是否接受位置参数（def register(ctx) → True；def register() → False）。"""
    try:
        sig = inspect.signature(register)
    except (TypeError, ValueError):
        return False
    for p in sig.parameters.values():
        if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD):
            return True
    return False


def _declared_requires(source: PluginSource) -> list[str]:
    """预读插件声明的依赖服务（**不执行模块代码**），自依赖直接剔除。

    只有目录包能预读：单文件插件的 ``PLUGIN_META`` 要执行模块才看得见，而那正是
    本函数要避免的事，所以单文件一律视为「无依赖」（它本来也不该是基座）。
    坏 manifest 也按「无依赖」处理——正确的报错由严格加载路径给出，预检阶段
    没有资格替用户改判。
    """
    if source.kind != "package" or source.manifest is None:
        return []
    manifest = _manifest_data_lenient(source.manifest)
    if not isinstance(manifest, dict):
        return []
    own = _meta_service_list(manifest, "provides")
    return [svc for svc in _meta_service_list(manifest, "requires") if svc not in own]


def load_plugin(path_or_source: Path | PluginSource) -> str | None:
    """加载一个插件，返回插件名（失败返回 None；被禁用也返回 None）。

    入参兼容三种形态：
    - 单文件插件的 ``Path``（``plugins/x.py``）——v2 既有调用方全部走这条；
    - 目录包的 ``Path``（``plugins/x/``）；
    - 已解析好的 :class:`PluginSource`（热加载/管理 API 走这条，避免二次解析）。

    v2 卸载语义不变：加载前快照全部工具，加载后对比得到
    - tools：本插件新注册的工具名；
    - overridden：被本插件覆盖的同名旧工具快照（卸载时精确恢复）。

    Part 2A：执行模块前先用预读的 ``requires`` 做一次**运行期守卫**——缺服务就
    记一条 ``loaded=False`` 并直接返回，一个字节的插件代码都不执行。这条守卫是
    「enable / reload / 热加载」三条路径共用的单点：热加载每轮都会重试，提供方
    就绪后插件自愈；在此之前它只是躺着的失败状态，不会注册出半个工具。
    """
    source = _coerce_source(path_or_source)
    if source is None:
        return None
    name = _source_name(source)
    if name.startswith("_"):  # 忽略 _ 开头（辅助文件/草稿）
        return None
    if name in _load_disabled():
        _PLUGIN_STATE[name] = PluginState(kind=source.kind, disabled=True)
        logger.info("[插件] 已禁用，跳过: {}", name)
        return None
    # 卸载该插件先前注册的能力（重载场景）
    prev = _PLUGIN_STATE.get(name)
    if prev and prev.loaded:
        _teardown(name, prev)
    requires = _declared_requires(source)
    missing = [svc for svc in requires if not _service_is_ready(svc)]
    if missing:
        _PLUGIN_STATE[name] = PluginState(
            kind=source.kind, mtime=_source_mtime(source), loaded=False,
            error=f"依赖服务未就绪: {', '.join(missing)}", requires=requires)
        logger.warning("[插件] {} 的依赖服务未就绪（{}），跳过加载", name, ", ".join(missing))
        return None
    before = _registered_tools_before()
    state = PluginState(kind=source.kind, mtime=_source_mtime(source))
    try:
        _load_module(source, name, state)
    except Exception as e:
        logger.exception("[插件] 加载失败: {}", name)
        # 加载失败：先把本次 register() 中途已注册/覆盖的工具精确回滚，
        # 避免"半注册"工具残留（旧版只在热重载路径清理，初次加载路径漏了）
        try:
            _rollback_registry(before)
            _cleanup_context(name)
            _purge_module_cache(name)
        except Exception:
            logger.exception("[插件] 加载失败回滚异常: {}", name)
        # 清空状态（若之前有工具已卸载，保持卸载）；kind 与 error 都留痕，
        # 管理面板才能告诉用户「这是目录包，坏在 manifest 第几行」
        _PLUGIN_STATE[name] = PluginState(kind=source.kind, mtime=0.0, loaded=False,
                                          error=f"{type(e).__name__}: {e}")
        return None
    after = _registered_tools_before()
    _apply_overrides_owner(name, before, after)
    state.tools = sorted(t for t, tool in after.items() if tool.owner == name)
    state.owned = {t: after[t] for t in state.tools if t in after}
    state.overridden = {
        t: old for t, old in before.items()
        if t in after and after[t] is not old
    }
    state.loaded = True
    state.error = ""
    _PLUGIN_STATE[name] = state
    # Part 2A：本插件重新提供出服务 → 之前被级联下线的下游插件可以回来了。
    _retry_dependents(name)
    return name


def _rollback_registry(before: dict[str, FunctionTool]) -> None:
    """把工具注册表回滚到加载前的快照：移除新增、恢复被覆盖/被移除的旧工具。"""
    after = _registered_tools_before()
    # 1) 恢复被插件覆盖或删除的旧工具
    for tname, old_tool in before.items():
        cur = after.get(tname)
        if cur is None or cur is not old_tool:
            ToolRegistry.register(old_tool)
    # 2) 移除插件新增的工具（before 里没有的）
    for tname in ToolRegistry.tool_names():
        if tname not in before:
            ToolRegistry.unregister(tname)


def _teardown(name: str, state: PluginState, _visited: set[str] | None = None) -> list[str]:
    """卸载插件已注册的全部能力（工具恢复 + 上下文清理 + 级联下线下游）。

    Part 2A：本插件提供过的服务一旦撤销，依赖它们的下游插件必须跟着下线——
    否则下游手里握着的 ``ctx.service()`` 会指向一个已经卸载的插件（它的定时任务
    被取消、模块缓存被清、对象活着但语义已死）。级联只改**内存状态**：
    ``loaded=False`` + 写明原因的 ``error``，**不写 ``disabled``、不动
    ``plugins.json``**——用户没禁用任何东西，提供方回来后下游应当自己回来
    （见 :func:`_retry_dependents`）。

    ``_visited`` 是防重入集合：A↔B 互相依赖时两边都会在对方的级联里被看到。
    返回被顺带下线的下游插件名（诊断/日志用）。
    """
    visited = _visited if _visited is not None else set()
    if name in visited:
        return []
    visited.add(name)
    # 服务集合要在 _cleanup_context 之前快照：清理之后注册表里就查不到了。
    revoked = list(state.provides)
    # 1) 移除本插件注册的工具：按「对象身份」判断，若同名工具已被其他插件覆盖
    #    （registry 里不是本插件注册的那个对象），跳过——避免误删新插件工具
    for tname in state.tools:
        obj = state.owned.get(tname)
        cur = ToolRegistry.get(tname)
        if obj is not None and cur is obj:
            ToolRegistry.unregister(tname)
    # 2) 精确恢复被覆盖的旧工具（对象身份 + 归属插件仍加载才恢复，避免
    #    卸载顺序（A 先卸载、B 后卸载）恢复出已卸载 A 的孤儿工具）
    for tname, old_tool in state.overridden.items():
        cur = ToolRegistry.get(tname)
        if cur is not None:
            continue  # 当前仍有工具（其他插件或本插件的残留覆盖），不覆盖
        owner_ok = old_tool.owner == "builtin"
        if not owner_ok:
            owner_state = _PLUGIN_STATE.get(old_tool.owner)
            owner_ok = owner_state is not None and owner_state.loaded
        if owner_ok:
            ToolRegistry.register(old_tool)
    # 3) 清理定时任务/钩子/路由/服务（cleanup_plugin 会把 _SERVICES 里本插件的条目摘掉）
    _cleanup_context(name)
    state.provides = []
    # 4) 级联：把依赖这些服务的下游插件一起卸掉（递归，visited 防重入）
    return _cascade_down(name, revoked, visited)


def _cascade_down(provider: str, revoked: list[str], visited: set[str]) -> list[str]:
    """把依赖 ``revoked`` 里任一服务的已加载插件递归下线，返回被下线的插件名。"""
    if not revoked:
        return []
    revoked_set = set(revoked)
    targets: list[tuple[str, str]] = []
    for other_name, other in sorted(_PLUGIN_STATE.items()):
        if other_name == provider or other_name in visited:
            continue
        if not other.loaded or other.disabled:
            continue
        hit = next((svc for svc in other.requires if svc in revoked_set), None)
        if hit is None:
            continue
        targets.append((other_name, hit))
    downed: list[str] = []
    for other_name, svc in targets:
        other = _PLUGIN_STATE.get(other_name)
        if other is None or not other.loaded:
            continue
        other.loaded = False
        other.error = f"依赖服务 {svc} 已下线（提供方 {provider}）"
        logger.warning("[插件] {} 依赖的服务 {} 随提供方 {} 下线，级联卸载",
                       other_name, svc, provider)
        downed.append(other_name)
        downed.extend(_teardown(other_name, other, visited))
    return downed


def _retry_dependents(name: str, _visited: set[str] | None = None) -> list[str]:
    """``name`` 就绪后，把「依赖全齐了」的下线插件按依赖顺序重新加载回来。

    只挑三类同时成立的插件：``loaded=False``（下线/失败中）、未被用户禁用、
    ``requires`` 非空且**此刻全部可就绪**。候选为空时立刻返回——绝大多数场景
    （没有插件声明依赖）连目录扫描都不做，热加载每 2s 一轮也不会多付成本。

    顺序仍走 :func:`_dependency_order`：恢复也是「提供方先、消费方后」，否则
    A→B→C 的链上 B 会因为 C 还没回来而再次被守卫拦下。

    扫描的是模块级 ``PLUGINS_DIR``（与 ``load_all_plugins`` / ``_scan_watch``
    用的同一棵目录树），状态表里找不到磁盘来源的插件直接跳过——没有源就没法加载，
    那属于「用户删了文件」，不是依赖问题。
    """
    visited = _visited if _visited is not None else set()
    if name in visited:
        return []
    visited.add(name)
    candidates = {
        other_name for other_name, other in _PLUGIN_STATE.items()
        if other_name != name and not other.loaded and not other.disabled
        and other.requires and all(_service_is_ready(svc) for svc in other.requires)
    }
    if not candidates:
        return []
    sources = _discover_plugins(PLUGINS_DIR)
    order, _failures = _dependency_order(sources, _load_disabled())
    restored: list[str] = []
    for other_name in order:
        if other_name not in candidates or other_name in visited:
            continue
        source = sources.get(other_name)
        if source is None:
            continue
        visited.add(other_name)
        if load_plugin(source):
            logger.info("[插件] 依赖已就绪，自动恢复: {}", other_name)
            restored.append(other_name)
    return restored


def unload_plugin(name: str) -> bool:
    """卸载一个插件（移除其注册的工具并恢复被覆盖的内置工具），返回是否有工具被移除。"""
    state = _PLUGIN_STATE.get(name)
    if not state:
        return False
    removed = len(state.tools)
    if state.loaded:
        _teardown(name, state)
    _purge_module_cache(name)
    _PLUGIN_STATE.pop(name, None)
    return removed > 0


def set_disabled(name: str, disabled: bool) -> bool:
    """设置插件禁用状态并持久化；disabled=True 时立即卸载。返回是否生效。"""
    if not plugin_name_ok(name):
        return False
    if disabled:
        source = resolve_plugin_source(name)
        prev = _PLUGIN_STATE.get(name)
        if not prev and source is None:
            return False
        unload_plugin(name)
        st = _PLUGIN_STATE.get(name)
        if st is None:
            # 卸载会把状态整条弹掉；这里补建一条「禁用记录」，kind 按磁盘来源如实
            # 标注（否则目录包在禁用后会显示成单文件插件），error 也一并留住——
            # 「启用失败 → 回滚为禁用」时管理面板还要把加载错误显示给用户。
            kind = (prev.kind if prev is not None
                    else (source.kind if source is not None else "file"))
            st = PluginState(kind=kind, error=prev.error if prev is not None else "")
            _PLUGIN_STATE[name] = st
        st.disabled = True
    else:
        st = _PLUGIN_STATE.get(name)
        if st is not None:
            st.disabled = False
    disabled_set = _load_disabled()
    if disabled:
        disabled_set.add(name)
    else:
        disabled_set.discard(name)
    _save_disabled(disabled_set)
    return True


def enable_plugin(name: str) -> bool:
    """启用插件：清禁用标记（持久化）→ 加载 → 成功才算启用。

    顺序有讲究：``load_plugin`` 遇到禁用名单里的插件会直接跳过，所以必须先
    落「不再禁用」的状态。启用成功时 ``plugins.json`` 一定被写出来（哪怕内容
    是 ``{"disabled": []}``）——这样出厂默认禁用（``DEFAULT_DISABLED_PLUGINS``，
    只在状态文件缺失时生效）就不会在下次启动时把用户的显式启用顶回去。

    加载失败则回滚禁用标记（保持禁用），避免半注册的插件被热加载反复重试。
    返回是否真的启用成功。
    """
    if not plugin_name_ok(name):
        return False
    source = resolve_plugin_source(name)
    if source is None:
        return False
    set_disabled(name, False)
    if load_plugin(source) is None:
        set_disabled(name, True)
        return False
    st = _PLUGIN_STATE.get(name)
    if st is not None:
        st.disabled = False
    return True


def plugin_states() -> dict[str, dict]:
    """全部插件状态的只读快照（供管理 API 使用）。"""
    return {
        name: {
            "name": name,
            "display_name": st.meta.get("name") or name,
            "version": st.meta.get("version", ""),
            "description": st.meta.get("description", ""),
            "author": st.meta.get("author", ""),
            "kind": st.kind,
            "ui_capabilities": _meta_capabilities(st.meta),
            "config_schema": _meta_config_schema(st.meta),
            "tools": list(st.tools),
            "routes": list(st.routes),
            "tasks": list(st.tasks),
            "hooks": dict(st.hooks),
            "loaded": st.loaded,
            "disabled": st.disabled,
            "error": st.error,
            "mtime": st.mtime,
            # Part 2A：管理面板据此画出「谁提供什么、谁依赖谁」，也据此解释
            # 「为什么这个插件明明没被禁用却 loaded=False」。
            "provides": list(st.provides),
            "requires": list(st.requires),
            # Part 2B：只给「已加载且未禁用」的插件回面板——禁用/加载失败时
            # 注册表里其实已经没有它的面板了（cleanup_plugin 整组摘掉），这里
            # 再显式判一次，让状态与前端可点按钮永远一致。
            "panels": (_panel_summaries(name)
                       if st.loaded and not st.disabled else []),
        }
        for name, st in _PLUGIN_STATE.items()
    }


# ---- 界面能力面（Phase 1 Slice 1.4） ----

def _meta_capabilities(meta: dict) -> list[str]:
    """从一份 PLUGIN_META（或 manifest.json）里取 ``ui_capabilities``，规整成去重排序的 str 列表。

    例：``{"ui_capabilities": ["desktop_awareness"]}`` → ``["desktop_awareness"]``。

    写坏的值（字符串、None、含非字符串元素）一律**丢弃而不是抛错**：一个插件的
    META 写错不该让整个能力面查询失败（那会把「前端少一个面板」升级成 500）。
    """
    if not isinstance(meta, dict):
        return []
    raw = meta.get("ui_capabilities")
    if isinstance(raw, str):  # 常见笔误：写成单值字符串
        raw = [raw]
    if not isinstance(raw, (list, tuple, set, frozenset)):
        return []
    return sorted({c.strip() for c in raw if isinstance(c, str) and c.strip()})


# ---- 自描述配置（Slice 1：manifest.json / PLUGIN_META 的 config_schema） ----
#
# 插件用 ``config_schema`` 声明「我有哪些可配置项」，后端据此**校验写入**并给前端
# 渲染表单。声明写坏（类型不认识、select 没 options、default 类型不符）时一律
# **丢弃该条目**，绝不抛异常：一份坏声明不该让整个插件列表/配置接口 500，用户
# 还能在管理面板里看到其余可配置项并修正 manifest。

#: 允许的配置项类型。
CONFIG_SCHEMA_TYPES: frozenset[str] = frozenset({"boolean", "string", "number", "select"})

#: 配置项 key 的合法形态（只允许字母/数字/下划线，避免前端拿它当 JSON 路径或
#: 拼选择器时出怪）。
_CONFIG_KEY_RE = re.compile(r"[A-Za-z0-9_]+")

#: 数值型配置项可保留的边界字段。
_NUMERIC_BOUNDS: tuple[str, ...] = ("min", "max", "step")


def _is_finite_number(value: object) -> bool:
    """``int | float`` 且非 bool、非 NaN/Inf（超大 int 也按有限处理）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except (OverflowError, ValueError):  # 超出 float 范围的天文 int
        return True


def _normalize_options(raw: object) -> list[dict]:
    """把 select 的 options 规整成 ``[{"value", "label"}, ...]``（去坏条目、去重）。"""
    if not isinstance(raw, (list, tuple)):
        return []
    options: list[dict] = []
    seen: list[object] = []
    for item in raw:
        if isinstance(item, str):
            value: object = item
            label = item
        elif isinstance(item, dict) and "value" in item:
            value = item.get("value")
            raw_label = item.get("label")
            label = raw_label if isinstance(raw_label, str) and raw_label else str(value)
        else:
            continue
        if isinstance(value, bool):
            pass
        elif isinstance(value, (int, float)):
            if not _is_finite_number(value):
                continue
        elif not isinstance(value, str):
            continue
        if any(type(existing) is type(value) and existing == value for existing in seen):
            continue
        seen.append(value)
        options.append({"value": value, "label": label})
    return options


def _value_in_options(value: object, options: list[dict]) -> bool:
    """值是否命中某个 option（比 ``in`` 更严：True 不会命中 1，1 不会命中 True）。"""
    return any(type(option["value"]) is type(value) and option["value"] == value
               for option in options)


def _normalize_config_item(item: dict) -> dict | None:
    """规范化单个配置项声明；不合规返回 None（静默丢弃）。"""
    key = item.get("key")
    if not isinstance(key, str):
        return None
    key = key.strip()
    if not _CONFIG_KEY_RE.fullmatch(key):
        return None
    ctype = item.get("type")
    if ctype not in CONFIG_SCHEMA_TYPES:
        return None
    raw_label = item.get("label")
    label = raw_label.strip() if isinstance(raw_label, str) and raw_label.strip() else key
    raw_description = item.get("description")
    description = raw_description if isinstance(raw_description, str) else ""
    normalized: dict = {
        "key": key,
        "type": ctype,
        "label": label,
        "description": description,
    }

    if ctype == "select":
        options = _normalize_options(item.get("options"))
        if not options:  # 没得选的选择题不是选择题
            return None
        normalized["options"] = options
        default = item.get("default")
        normalized["default"] = (default if _value_in_options(default, options)
                                 else options[0]["value"])
        return normalized

    if ctype == "boolean":
        default = item.get("default")
        normalized["default"] = default if isinstance(default, bool) else False
        return normalized

    if ctype == "string":
        default = item.get("default")
        normalized["default"] = default if isinstance(default, str) else ""
        max_length = item.get("max_length")
        if isinstance(max_length, int) and not isinstance(max_length, bool) and max_length > 0:
            normalized["max_length"] = max_length
        if item.get("secret"):
            normalized["secret"] = True
        return normalized

    # number
    default = item.get("default")
    normalized["default"] = default if _is_finite_number(default) else 0
    for name in _NUMERIC_BOUNDS:
        bound = item.get(name)
        if _is_finite_number(bound):
            normalized[name] = bound
    return normalized


def _meta_config_schema(meta: dict) -> list[dict]:
    """从一份 meta / manifest 里取出规范化的 ``config_schema``（坏条目静默丢弃）。

    支持两种写法：
    - ``dict[str, dict]``：键即配置名（``{"enabled": {"type": "boolean"}}``）；
    - ``list[dict]``：每项自带 ``key``。
    """
    if not isinstance(meta, dict):
        return []
    raw = meta.get("config_schema")
    candidates: list[dict] = []
    if isinstance(raw, dict):
        for key, spec in raw.items():
            if not isinstance(key, str):
                continue
            item = dict(spec) if isinstance(spec, dict) else {}
            item["key"] = key  # 映射键即权威配置名
            candidates.append(item)
    elif isinstance(raw, (list, tuple)):
        candidates = [dict(spec) for spec in raw if isinstance(spec, dict)]
    else:
        return []
    schema: list[dict] = []
    for item in candidates:
        normalized = _normalize_config_item(item)
        if normalized is not None:
            schema.append(normalized)
    return schema


def normalize_config_schema(meta: dict) -> list[dict]:
    """公共别名：供 ``context.py`` / ``api/plugins.py`` 复用同一套规范化规则。"""
    return _meta_config_schema(meta)


def get_plugin_config_schema(name: str) -> list[dict]:
    """某个插件声明的可配置项（已加载取 meta；禁用中的目录包退回去读 manifest）。

    为什么禁用态还要兜一层：用户在管理面板里禁用一个插件后仍应能看到并修改它的
    配置（例如先关掉再调参数）。此时 ``_PLUGIN_STATE`` 里的 meta 是空的，只有
    磁盘上的 manifest.json 还留着声明，所以直接把它读出来规范化。
    """
    if not isinstance(name, str) or not name:
        return []
    state = _PLUGIN_STATE.get(name)
    if state is not None and state.meta:
        return _meta_config_schema(state.meta)
    source = resolve_plugin_source(name)
    if source is None or source.kind != "package" or source.manifest is None:
        return []
    try:
        manifest = _read_manifest(source.manifest)
    except ValueError:
        return []
    return _meta_config_schema(manifest)


def is_plugin_enabled(name: str) -> bool:
    """插件是否「已加载且未被禁用」（= 当前真的在贡献工具/路由/能力）。

    判据只看加载状态：状态表里没有该插件、加载失败（loaded=False）、或用户在
    管理面板里禁用了它，都算「没启用」。
    """
    st = _PLUGIN_STATE.get(name)
    return bool(st is not None and st.loaded and not st.disabled)


def ui_capabilities() -> list[str]:
    """当前点亮的界面能力清单（去重 + 排序），来源是已加载且未禁用插件的 META。

    META 约定：``PLUGIN_META["ui_capabilities"] = ["desktop_awareness", ...]``。
    每次调用都现算（插件启停后立刻反映），O(插件数 × 能力数)，无需缓存。
    """
    caps: set[str] = set()
    for st in _PLUGIN_STATE.values():
        if not (st.loaded and not st.disabled):
            continue
        caps.update(_meta_capabilities(st.meta))
    return sorted(caps)


def has_capability(cap: str) -> bool:
    """某个界面能力当前是否点亮（前端/后端分支判据）。"""
    if not isinstance(cap, str):
        return False
    value = cap.strip()
    if not value:
        return False
    return value in ui_capabilities()


def _find_cycle(graph: dict[str, list[str]], nodes: list[str]) -> list[str]:
    """在（已知有环的）子图里找一条环路径：``[a, b, a]``。

    迭代实现 + 显式栈：插件的依赖链可能很长，递归会打爆 Python 栈。``nodes``
    已排序，出边也按字母序遍历，所以同一张图每次渲染出的环路径都一样（失败
    信息可复现）。找不到环时返回空列表（只会在调用方判断失误时发生）。
    """
    for start in nodes:
        stack: list[tuple[str, int]] = [(start, 0)]
        path: list[str] = [start]
        on_path: set[str] = {start}
        while stack:
            node, cursor = stack[-1]
            successors = graph.get(node, [])
            if cursor >= len(successors):
                stack.pop()
                on_path.discard(path.pop())
                continue
            stack[-1] = (node, cursor + 1)
            nxt = successors[cursor]
            if nxt in on_path:
                return path[path.index(nxt):] + [nxt]
            stack.append((nxt, 0))
            path.append(nxt)
            on_path.add(nxt)
    return []


def _dependency_order(sources: dict[str, PluginSource],
                      disabled: set[str]) -> tuple[list[str], dict[str, str]]:
    """按插件间服务依赖排出加载顺序，并预判注定失败的插件。

    返回 ``(order, failures)``：

    - ``order``：**禁用插件按名字升序排在最前**（它们不参与依赖图，交给
      ``load_plugin`` 记录禁用状态），随后是拓扑排序后的启用插件；
    - ``failures``：``插件名 → 人话原因``。这些插件的状态已经在
      ``_PLUGIN_STATE`` 里写成 ``loaded=False`` + ``error``，**模块代码一行都不会
      执行**——依赖没戏的插件不该有机会注册半个工具再被回滚。

    三条判定，按顺序叠加：

    1. **缺服务**：``requires`` 里的某个服务没有任何**未禁用**插件声明提供。
       有提供方但被禁用 → 明确写出「（提供方 X 已禁用）」，因为这是用户的一步
       操作，说清楚比让他去翻 plugins.json 强；
    2. **传递失败**：依赖的提供方全都被判失败（例如它自己缺服务），下游也失败
       ——不传递的话下游会带着「provider 在、但永远加载不起来」的状态反复重试；
    3. **成环**：Kahn 排完仍有剩余节点，说明剩下的互相等着。找出环路径（
       ``a -> b -> a``）并把环上所有插件连同它们的下游一起判失败。

    预读一律走 :func:`_manifest_data_lenient`：坏 manifest 当作「无声明」，让
    严格加载路径去报那条带 ``manifest.json: `` 前缀的可读错误，而不是在这里
    猜一个「依赖缺失」出来。单文件插件没有 manifest，视为无依赖。
    """
    names = sorted(sources)
    provides: dict[str, list[str]] = {}
    requires: dict[str, list[str]] = {}
    for name in names:
        source = sources[name]
        manifest = (_manifest_data_lenient(source.manifest)
                    if source.kind == "package" and source.manifest is not None else None)
        if not isinstance(manifest, dict):
            manifest = {}
        own = _meta_service_list(manifest, "provides")
        provides[name] = own
        # 自依赖（requires 里写了自己 provides 的服务）直接忽略：它由自己满足，
        # 既不该卡住排序，也不该在环检测里把自己认成环。
        requires[name] = [svc for svc in _meta_service_list(manifest, "requires")
                          if svc not in own]

    providers_of: dict[str, list[str]] = {}
    for name in names:
        for svc in provides[name]:
            providers_of.setdefault(svc, []).append(name)

    failures: dict[str, str] = {}

    # 1) 静态预判：没有「未禁用」的提供方
    for name in names:
        if name in disabled:
            continue
        for svc in requires[name]:
            candidates = providers_of.get(svc, [])
            live = [p for p in candidates if p not in disabled]
            if live:
                continue
            if candidates:
                failures[name] = f"缺少依赖服务: {svc}（提供方 {candidates[0]} 已禁用）"
            else:
                failures[name] = f"缺少依赖服务: {svc}"
            break

    # 2) 传递：依赖的提供方全被判失败 → 自己也失败（直到不动点）
    changed = True
    while changed:
        changed = False
        for name in names:
            if name in disabled or name in failures:
                continue
            for svc in requires[name]:
                live = [p for p in providers_of.get(svc, ()) if p not in disabled]
                if not live or any(p not in failures for p in live):
                    continue
                failures[name] = f"缺少依赖服务: {svc}（提供方 {live[0]} 加载失败）"
                changed = True
                break

    # 3) Kahn 拓扑排序：入度 = 尚未排出的提供方个数，每轮整层入队（层内按名字升序）
    pending = [n for n in names if n not in disabled and n not in failures]
    pending_set = set(pending)
    indegree: dict[str, int] = {}
    dependents: dict[str, list[str]] = {n: [] for n in pending}
    for name in pending:
        deps = {p for svc in requires[name]
                for p in providers_of.get(svc, ()) if p in pending_set and p != name}
        indegree[name] = len(deps)
        for dep in deps:
            dependents[dep].append(name)
    ready = sorted(n for n in pending if indegree[n] == 0)
    order: list[str] = []
    while ready:
        layer = ready
        ready = []
        for name in layer:
            order.append(name)
            for dependent in sorted(dependents[name]):
                indegree[dependent] -= 1
                if indegree[dependent] == 0:
                    ready.append(dependent)
        ready.sort()

    # 4) 排不出队的就是成环的那批（外加依赖它们的东西）
    remaining = [n for n in pending if n not in set(order)]
    if remaining:
        remaining_set = set(remaining)
        graph = {
            name: sorted({p for svc in requires[name]
                          for p in providers_of.get(svc, ()) if p in remaining_set and p != name})
            for name in remaining
        }
        cycle = _find_cycle(graph, remaining)
        cycle_error = "循环依赖: " + " -> ".join(cycle) if cycle else "循环依赖"
        for member in cycle[:-1]:
            failures[member] = cycle_error
        # 环的下游：直接或间接依赖环上成员的插件同样没有意义，一起预判失败
        doomed = set(cycle[:-1])
        changed = True
        while changed:
            changed = False
            for name in remaining:
                if name in doomed:
                    continue
                if any(p in doomed for svc in requires[name] for p in providers_of.get(svc, ())):
                    doomed.add(name)
                    failures[name] = cycle_error
                    changed = True

    # 5) 预判失败落状态（绝不执行模块代码）
    for name in sorted(failures):
        source = sources.get(name)
        previous = _PLUGIN_STATE.get(name)
        if previous is not None and previous.loaded:
            # 已经在跑的先不动它：这只是「按磁盘声明看它依赖不满足」，强行把状态
            # 改成失败会让已注册的工具/钩子变成孤儿。真要下线得走 _teardown 的
            # 级联（那条路径才会把工具/钩子/服务一起摘干净）。
            if previous.error != failures[name]:
                logger.warning("[插件] {} 的依赖声明已不满足，但它正在运行（保持现状）: {}",
                               name, failures[name])
            continue
        if previous is None or previous.error != failures[name]:
            logger.warning("[插件] {} 依赖不满足，跳过加载: {}", name, failures[name])
        _PLUGIN_STATE[name] = PluginState(
            kind=source.kind if source is not None else "file",
            mtime=_source_mtime(source) if source is not None else 0.0,
            loaded=False, error=failures[name], requires=list(requires.get(name, [])))

    return sorted(n for n in names if n in disabled) + order, failures


def load_all_plugins(plugins_dir: Path | None = None) -> list[str]:
    """扫描插件目录，加载所有未禁用的插件，返回成功加载的插件名列表。

    发现逻辑与热加载共用 :func:`_discover_plugins`（目录包 + 单文件，目录包优先）；
    加载顺序由 :func:`_dependency_order` 按服务依赖给出——提供方先于消费方，
    所以「提供方名字字母序排在后面」不会再让消费方先失败。
    """
    d = plugins_dir or PLUGINS_DIR
    if not d.exists():
        return []
    sources = _discover_plugins(d)
    order, _failures = _dependency_order(sources, _load_disabled())
    loaded: list[str] = []
    for name in order:
        source = sources.get(name)
        if source is None:
            continue
        if load_plugin(source):
            loaded.append(name)
    return loaded


def _safe_mtime(path: Path | None) -> float:
    if path is None:
        return 0.0
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _scan_watch(plugins_dir: Path) -> None:
    """执行一次热加载扫描：对比磁盘与内存状态，处理新增/修改/删除。"""
    d = plugins_dir
    if not d.exists():
        return
    disabled = _load_disabled()
    # 磁盘上发现的插件（目录包 + 单文件，目录包优先）
    disk = _discover_plugins(d)

    disk_names = set(disk)
    mem_names = set(_PLUGIN_STATE)

    # 0) 被禁用的插件：保持卸载状态（记录禁用标记）
    for name in disk_names & disabled:
        st = _PLUGIN_STATE.get(name)
        if st is None or st.loaded:
            _PLUGIN_STATE[name] = PluginState(kind=disk[name].kind,
                                              mtime=_source_mtime(disk[name]),
                                              disabled=True)

    # 1) 删除的插件（目录包 = 整个目录或 manifest.json 不见了）
    for name in mem_names - disk_names:
        st = _PLUGIN_STATE.get(name)
        if st is not None and st.disabled:
            continue  # 禁用中插件的源暂时移走不算删除，保留禁用状态
        logger.info("[热加载] 插件已删除，卸载: {}", name)
        unload_plugin(name)

    # 2) 新增 / 修改的插件（禁用的除外），按服务依赖排出的顺序处理
    #
    # 顺序必须来自 _dependency_order 而不是名字排序：提供方（比如 zz_provider）
    # 名字排在消费方后面时，按名字加载会让消费方先一步失败；依赖预判失败的插件
    # 已经被写成 loaded=False 且不在 order 里，这里自然跳过。
    order, _failures = _dependency_order(disk, disabled)
    for name in order:
        if name in disabled:
            continue
        source = disk[name]
        mtime = _source_mtime(source)
        state = _PLUGIN_STATE.get(name)
        if state is None or (state.disabled and not state.loaded):
            # 新增（或刚从禁用恢复）
            logger.info("[热加载] 发现新插件: {}", name)
            if load_plugin(source):
                logger.info("[热加载] 已加载新插件: {}", name)
        elif not state.loaded:
            # 上次加载失败（例如 manifest 写坏）：每轮都重试，修好即自动恢复
            logger.info("[热加载] 上次加载失败，重试: {}", name)
            if load_plugin(source):
                logger.info("[热加载] 已重新加载插件: {}", name)
        elif abs(mtime - state.mtime) > 0.01:
            # 内容变化（目录包含 manifest 变化）→ 重载
            logger.info("[热加载] 插件变化，重载: {}", name)
            if load_plugin(source):
                logger.info("[热加载] 重载完成: {}", name)


async def watch_plugins(plugins_dir: Path | None = None) -> None:
    """后台热加载循环：定期扫描插件目录，自动加载新插件/重载修改/卸载删除。"""
    d = plugins_dir or PLUGINS_DIR
    logger.info("[热加载] 开始监听插件目录: {}", d)
    while True:
        try:
            _scan_watch(d)
        except Exception:
            logger.exception("[热加载] 扫描异常（继续监听）")
        await asyncio.sleep(_WATCH_INTERVAL)


async def start_watch(plugins_dir: Path | None = None):
    """启动热加载后台任务（供 app startup 调用），返回 task。"""
    return asyncio.create_task(watch_plugins(plugins_dir))
