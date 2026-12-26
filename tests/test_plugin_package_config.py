# -*- coding: utf-8 -*-
"""微内核插件基建 Slice 1 回归：目录级插件包 + 自描述配置 + 配置 API。

覆盖六组验收点（每条都对应实现清单里的一条，不是顺手加的断言）：

1. 目录包加载：``manifest.json + plugin.py``（meta 来自 manifest 且覆盖
   ``PLUGIN_META``）、仅 ``__init__.py`` 的目录包、manifest 显式 ``entry``、
   包内相对导入、入口越界（``../evil.py``）被拒且不留半注册工具；
2. 热加载：只改 manifest 也触发重载、目录删除即卸载、坏 manifest 记
   ``loaded=False`` 且 ``error`` 以 ``manifest.json:`` 开头、修好后下一轮扫描
   自动加载成功；
3. 同名冲突（``x.py`` 与 ``x/`` 并存）：目录包优先，单文件跳过；
4. 管理 API：目录包的 enable / disable / reload / source 四个端点都 200，
   ``source`` 返回入口文件内容；
5. ``ctx.config``：无存值时返回 manifest 默认值、PUT 后**不重载**即可读到新值、
   ``on_change`` 被调用、``cleanup_plugin`` 后监听摘除而磁盘值保留；
6. 配置 API 校验：未知 key / 类型错误 / bool 冒充 number / NaN·Inf / 超
   min·max / 超 max_length / select 越界 / 无 schema，全部 400 且不写盘；
   非法名或不存在插件 404；禁用态插件仍可读写配置。

全部用 ``tmp_path`` 隔离插件目录与配置，不碰真实 ``plugins/`` 与 ``data/``。
不依赖真实 LLM/网络。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.plugins import context as plugctx  # noqa: E402
from backend.plugins import loader  # noqa: E402
from backend.tools.base import ToolRegistry  # noqa: E402

# ==========================================================================
# 夹具 / 小工具
# ==========================================================================


@pytest.fixture()
def plugin_sandbox(tmp_path, isolated_data_dir):
    """把 loader 的插件目录 / 状态文件 / 内存状态整体搬到 tmp_path。

    内存状态（``_PLUGIN_STATE``）一并清空并快照还原：热加载扫描会按「磁盘上没有
    的插件名」执行卸载，如果留着别的用例加载过的真实插件，一次 ``_scan_watch``
    就会把它们全卸掉（跨用例假红）。
    """
    root = Path(tmp_path) / "plugins_root"
    root.mkdir(parents=True, exist_ok=True)
    saved_dir, saved_state_file = loader.PLUGINS_DIR, loader._STATE_FILE
    saved_states = dict(loader._PLUGIN_STATE)
    saved_listeners = dict(plugctx._CONFIG_LISTENERS)
    loader.PLUGINS_DIR = root
    loader._STATE_FILE = root / "plugins_state.json"
    loader._disabled_cache = None
    loader._PLUGIN_STATE.clear()
    try:
        yield root
    finally:
        for name in list(loader._PLUGIN_STATE):
            loader.unload_plugin(name)
        loader._PLUGIN_STATE.clear()
        loader._PLUGIN_STATE.update(saved_states)
        plugctx._CONFIG_LISTENERS.clear()
        plugctx._CONFIG_LISTENERS.update(saved_listeners)
        loader.PLUGINS_DIR = saved_dir
        loader._STATE_FILE = saved_state_file
        loader._disabled_cache = None


def _write_package(root: Path, name: str, manifest: dict | None,
                   files: dict[str, str]) -> Path:
    """在 ``root`` 下写一个目录包（manifest.json + 入口/辅助文件）。"""
    pkg = Path(root) / name
    pkg.mkdir(parents=True, exist_ok=True)
    if manifest is not None:
        (pkg / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    for filename, code in files.items():
        path = pkg / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(code, encoding="utf-8")
    return pkg


def _client() -> TestClient:
    """最小 app（只挂插件管理路由），不触发主应用 startup。"""
    from backend.api import plugins as plugins_api

    app = FastAPI()
    app.include_router(plugins_api.router)
    return TestClient(app)


def _tool_src(tool: str) -> str:
    """一个注册单个工具的插件源码（工具名唯一，避免跨用例撞注册表）。"""
    return (
        "PLUGIN_META = {'name': '代码内名字', 'version': '0.1.0', 'description': '代码内描述'}\n"
        "from backend.tools.base import ToolRegistry\n"
        "def register(ctx):\n"
        "    ToolRegistry.register_func(name='%s', description='包工具',\n"
        "        func=lambda **kw: 'ok', is_async=False,\n"
        "        input_schema={'type': 'object', 'properties': {}})\n" % tool
    )


#: 只把 ctx 存起来，供用例直接读 ``ctx.config``
_CTX_SRC = "CTX = []\ndef register(ctx):\n    CTX.append(ctx)\n"


# ==========================================================================
# 1) 目录包加载
# ==========================================================================


def test_package_manifest_overrides_plugin_meta(plugin_sandbox) -> None:
    """manifest + plugin.py：kind=package，meta 来自 manifest 且覆盖 PLUGIN_META。"""
    root = plugin_sandbox
    manifest = {
        "name": "包插件演示",
        "version": "2.0.0",
        "description": "来自 manifest",
        "author": "pkg",
    }
    _write_package(root, "pkgcfg_meta", manifest,
                   {"plugin.py": _tool_src("pkgcfg_tool_meta")})

    assert loader.load_plugin(root / "pkgcfg_meta") == "pkgcfg_meta"
    st = loader.plugin_states()["pkgcfg_meta"]
    assert st["kind"] == "package", st
    assert st["loaded"] and not st["error"], st
    # manifest 优先：代码里写的是「代码内名字 / 0.1.0 / 代码内描述」
    assert st["display_name"] == "包插件演示", st
    assert st["version"] == "2.0.0", st
    assert st["description"] == "来自 manifest", st
    assert st["author"] == "pkg", st
    # 没有声明 config_schema 的插件，列表里给空数组（不是 None）
    assert st["config_schema"] == [], st
    assert ToolRegistry.get("pkgcfg_tool_meta") is not None

    src = loader.resolve_plugin_source("pkgcfg_meta")
    assert src is not None and src.kind == "package"
    assert src.root == root / "pkgcfg_meta"
    assert src.manifest == root / "pkgcfg_meta" / "manifest.json"
    assert src.entry.resolve() == (root / "pkgcfg_meta" / "plugin.py").resolve()


def test_package_sole_init_py_entry(plugin_sandbox) -> None:
    """只有 __init__.py 的目录包也能加载（入口回落到 __init__.py）。"""
    root = plugin_sandbox
    _write_package(root, "pkgcfg_init", {"name": "init 包", "version": "1.0.0"},
                   {"__init__.py": _tool_src("pkgcfg_tool_init")})

    assert loader.load_plugin(root / "pkgcfg_init") == "pkgcfg_init"
    st = loader.plugin_states()["pkgcfg_init"]
    assert st["kind"] == "package" and st["loaded"], st
    assert st["display_name"] == "init 包", st
    src = loader.resolve_plugin_source("pkgcfg_init")
    assert src is not None and src.entry.resolve() == (
        root / "pkgcfg_init" / "__init__.py").resolve()


def test_package_manifest_declared_entry(plugin_sandbox) -> None:
    """manifest 显式声明 entry 时用它，而不是默认的 plugin.py。"""
    root = plugin_sandbox
    _write_package(root, "pkgcfg_entry", {"name": "显式入口", "entry": "main.py"},
                   {"main.py": _tool_src("pkgcfg_tool_entry"),
                    "plugin.py": "def register(ctx):\n    raise AssertionError('不该执行 plugin.py')\n"})

    assert loader.load_plugin(root / "pkgcfg_entry") == "pkgcfg_entry"
    assert ToolRegistry.get("pkgcfg_tool_entry") is not None
    src = loader.resolve_plugin_source("pkgcfg_entry")
    assert src is not None and src.entry.resolve() == (
        root / "pkgcfg_entry" / "main.py").resolve()


def test_package_relative_import_works(plugin_sandbox) -> None:
    """包内相对导入可用（__path__ 指向包目录），卸载后子模块缓存一并清掉。"""
    root = plugin_sandbox
    _write_package(root, "pkgcfg_rel", {"name": "相对导入"}, {
        "plugin.py": (
            "from .helper import GREETING\n"
            "from backend.tools.base import ToolRegistry\n"
            "def register(ctx):\n"
            "    ToolRegistry.register_func(name='pkgcfg_tool_rel', description=GREETING,\n"
            "        func=lambda **kw: GREETING, is_async=False,\n"
            "        input_schema={'type': 'object', 'properties': {}})\n"),
        "helper.py": "GREETING = '来自包内 helper'\n",
    })

    assert loader.load_plugin(root / "pkgcfg_rel") == "pkgcfg_rel"
    tool = ToolRegistry.get("pkgcfg_tool_rel")
    assert tool is not None and tool.description == "来自包内 helper", tool
    assert "plugin_pkgcfg_rel.helper" in sys.modules, "子模块应按 plugin_<name>.* 命名"

    loader.unload_plugin("pkgcfg_rel")
    assert "plugin_pkgcfg_rel" not in sys.modules
    assert "plugin_pkgcfg_rel.helper" not in sys.modules, "卸载要连子模块缓存一起清"


def test_package_entry_escape_is_rejected(plugin_sandbox) -> None:
    """manifest 的 entry 指向包外（../evil.py）→ 加载失败，且有可读错误。"""
    root = plugin_sandbox
    (root.parent / "evil.py").write_text(
        "def register(ctx):\n    raise AssertionError('不应该执行到包外文件')\n",
        encoding="utf-8")
    _write_package(root, "pkgcfg_evil", {"name": "越界入口", "entry": "../evil.py"},
                   {"plugin.py": _tool_src("pkgcfg_tool_evil")})

    assert loader.load_plugin(root / "pkgcfg_evil") is None
    st = loader.plugin_states()["pkgcfg_evil"]
    assert not st["loaded"], st
    # 错误串形如 "ValueError: manifest.json: 入口路径越界"
    assert st["error"].startswith("ValueError: manifest.json: "), st["error"]
    assert "越界" in st["error"], st["error"]
    assert ToolRegistry.get("pkgcfg_tool_evil") is None, "越界入口不该留下任何工具"


def test_package_register_failure_leaves_no_half_registration(plugin_sandbox) -> None:
    """register() 中途抛错：已注册的工具必须被回滚，状态记 error。"""
    root = plugin_sandbox
    _write_package(root, "pkgcfg_boom", {"name": "半注册"}, {
        "plugin.py": (
            "from backend.tools.base import ToolRegistry\n"
            "def register(ctx):\n"
            "    ToolRegistry.register_func(name='pkgcfg_tool_boom', description='x',\n"
            "        func=lambda **kw: 'x', is_async=False,\n"
            "        input_schema={'type': 'object', 'properties': {}})\n"
            "    raise RuntimeError('boom')\n"),
    })

    assert loader.load_plugin(root / "pkgcfg_boom") is None
    assert ToolRegistry.get("pkgcfg_tool_boom") is None, "半注册的工具必须被回滚"
    st = loader.plugin_states()["pkgcfg_boom"]
    assert not st["loaded"] and "boom" in st["error"], st


# ==========================================================================
# 2) 热加载
# ==========================================================================


def test_scan_watch_reloads_on_manifest_change(plugin_sandbox) -> None:
    """只改 manifest.json（不动入口）也要触发重载——schema/元信息可能变了。"""
    root = plugin_sandbox
    pkg = _write_package(root, "pkgcfg_hot",
                         {"name": "热加载演示", "description": "旧描述"},
                         {"plugin.py": _tool_src("pkgcfg_tool_hot")})
    loader._scan_watch(root)
    assert loader.plugin_states()["pkgcfg_hot"]["loaded"]
    assert loader.plugin_states()["pkgcfg_hot"]["description"] == "旧描述"

    manifest_path = pkg / "manifest.json"
    manifest_path.write_text(
        json.dumps({"name": "热加载演示", "description": "新描述"}, ensure_ascii=False),
        encoding="utf-8")
    # mtime 显式推后：同一秒内改两次会让 0.01s 的判定看不到差别
    future = time.time() + 10
    os.utime(manifest_path, (future, future))

    loader._scan_watch(root)
    st = loader.plugin_states()["pkgcfg_hot"]
    assert st["loaded"] and st["description"] == "新描述", st
    assert ToolRegistry.get("pkgcfg_tool_hot") is not None, "重载后工具应重新注册"


def test_scan_watch_unloads_deleted_package(plugin_sandbox) -> None:
    """整个包目录被删 → 按删除处理，卸载并移除状态。"""
    root = plugin_sandbox
    pkg = _write_package(root, "pkgcfg_gone", {"name": "会被删"},
                         {"plugin.py": _tool_src("pkgcfg_tool_gone")})
    loader._scan_watch(root)
    assert loader.plugin_states()["pkgcfg_gone"]["loaded"]

    shutil.rmtree(pkg)
    loader._scan_watch(root)
    assert "pkgcfg_gone" not in loader.plugin_states(), "目录删掉后状态应移除"
    assert ToolRegistry.get("pkgcfg_tool_gone") is None, "工具应随卸载移除"


def test_scan_watch_recovers_from_broken_manifest(plugin_sandbox) -> None:
    """坏 manifest：loaded=False 且 error 以 manifest.json: 开头；修好后自动加载。"""
    root = plugin_sandbox
    pkg = root / "pkgcfg_broken"
    pkg.mkdir(parents=True)
    (pkg / "manifest.json").write_text("{ 这不是 JSON", encoding="utf-8")
    (pkg / "plugin.py").write_text(_tool_src("pkgcfg_tool_broken"), encoding="utf-8")

    loader._scan_watch(root)
    st = loader.plugin_states()["pkgcfg_broken"]
    assert not st["loaded"], st
    assert st["error"].startswith("ValueError: manifest.json: "), st["error"]
    assert ToolRegistry.get("pkgcfg_tool_broken") is None

    (pkg / "manifest.json").write_text(
        json.dumps({"name": "修好了"}, ensure_ascii=False), encoding="utf-8")
    loader._scan_watch(root)
    st = loader.plugin_states()["pkgcfg_broken"]
    assert st["loaded"] and st["error"] == "", st
    assert st["display_name"] == "修好了", st
    assert ToolRegistry.get("pkgcfg_tool_broken") is not None, "修好 manifest 后应自动加载"


# ==========================================================================
# 3) 同名冲突：目录包优先
# ==========================================================================


def test_package_wins_over_same_named_single_file(plugin_sandbox) -> None:
    """``x.py`` 与 ``x/`` 并存：目录包优先，单文件被跳过（不报错、不双载）。"""
    root = plugin_sandbox
    (root / "pkgcfg_dup.py").write_text(
        "PLUGIN_META = {'name': '单文件'}\n"
        "from backend.tools.base import ToolRegistry\n"
        "def register(ctx):\n"
        "    ToolRegistry.register_func(name='pkgcfg_tool_dup_file', description='单文件',\n"
        "        func=lambda **kw: 'file', is_async=False,\n"
        "        input_schema={'type': 'object', 'properties': {}})\n",
        encoding="utf-8")
    _write_package(root, "pkgcfg_dup", {"name": "目录包"},
                   {"plugin.py": _tool_src("pkgcfg_tool_dup_pkg")})

    found = loader._discover_plugins(root)
    assert found["pkgcfg_dup"].kind == "package", found

    assert loader.load_all_plugins(root) == ["pkgcfg_dup"]
    st = loader.plugin_states()["pkgcfg_dup"]
    assert st["kind"] == "package" and st["display_name"] == "目录包", st
    assert ToolRegistry.get("pkgcfg_tool_dup_pkg") is not None
    assert ToolRegistry.get("pkgcfg_tool_dup_file") is None, "同名单文件应被跳过"


# ==========================================================================
# 4) 管理 API：目录包的 enable / disable / reload / source
# ==========================================================================


def test_package_admin_api_endpoints(plugin_sandbox) -> None:
    """目录包走「启用 / 禁用 / 重载 / 源码」四个端点，全部 200。"""
    root = plugin_sandbox
    _write_package(root, "pkgcfg_api", {"name": "API 演示", "version": "3.1.0"},
                   {"plugin.py": "MARKER = 'PKG_ENTRY_MARKER'\n"
                                 + _tool_src("pkgcfg_tool_api")})
    client = _client()

    r = client.post("/api/plugins/pkgcfg_api/enable")
    assert r.status_code == 200 and r.json()["ok"], r.text
    assert r.json()["plugin"]["kind"] == "package"

    r = client.get("/api/plugins")
    assert r.status_code == 200
    plugins = {p["name"]: p for p in r.json()["plugins"]}
    assert "pkgcfg_api" in plugins and plugins["pkgcfg_api"]["loaded"], plugins.get("pkgcfg_api")

    # 源码：返回入口文件内容（目录包的 entry，不是 <name>.py）
    r = client.get("/api/plugins/pkgcfg_api/source")
    assert r.status_code == 200, r.text
    assert "PKG_ENTRY_MARKER" in r.json()["source"], r.json()["source"][:200]

    r = client.post("/api/plugins/pkgcfg_api/reload")
    assert r.status_code == 200 and r.json()["ok"], r.text

    r = client.post("/api/plugins/pkgcfg_api/disable")
    assert r.status_code == 200 and r.json()["ok"], r.text
    st = loader.plugin_states()["pkgcfg_api"]
    assert st["disabled"] and not st["loaded"], st
    assert st["kind"] == "package", "禁用后仍要如实标注来源形态"
    assert ToolRegistry.get("pkgcfg_tool_api") is None

    r = client.post("/api/plugins/pkgcfg_api/enable")
    assert r.status_code == 200 and r.json()["ok"], r.text
    assert ToolRegistry.get("pkgcfg_tool_api") is not None, "重新启用后工具应回来"

    # 不存在的插件：四个端点都 404
    assert client.post("/api/plugins/pkgcfg_nope/enable").status_code == 404
    assert client.post("/api/plugins/pkgcfg_nope/disable").status_code == 404
    assert client.post("/api/plugins/pkgcfg_nope/reload").status_code == 404
    assert client.get("/api/plugins/pkgcfg_nope/source").status_code == 404


# ==========================================================================
# 5) ctx.config
# ==========================================================================

#: 一份覆盖四种类型的 manifest（顺序即列表顺序，用例按此断言）
_CONFIG_MANIFEST = {
    "name": "配置演示",
    "version": "1.0.0",
    "config_schema": {
        "greeting": {"type": "string", "label": "问候语", "default": "hi"},
        "loud": {"type": "boolean", "default": False},
        "volume": {"type": "number", "default": 3, "min": 0, "max": 10, "step": 1},
        "mode": {"type": "select", "default": "calm", "options": ["calm", "party"]},
    },
}


def test_ctx_config_defaults_update_and_listener(plugin_sandbox) -> None:
    """无存值→manifest 默认值；PUT 后不重载即生效；on_change 被调用。"""
    root = plugin_sandbox
    _write_package(root, "pkgcfg_ctx", _CONFIG_MANIFEST, {"plugin.py": _CTX_SRC})
    assert loader.load_plugin(root / "pkgcfg_ctx") == "pkgcfg_ctx"
    ctx = sys.modules["plugin_pkgcfg_ctx"].CTX[0]

    st = loader.plugin_states()["pkgcfg_ctx"]
    assert [item["key"] for item in st["config_schema"]] == [
        "greeting", "loud", "volume", "mode"], st["config_schema"]
    assert st["config_schema"][3]["options"] == [
        {"value": "calm", "label": "calm"}, {"value": "party", "label": "party"}]

    assert ctx.config is ctx.config, "ctx.config 应惰性建一次并复用"
    assert ctx.config.get("greeting") == "hi"
    assert ctx.config.get("volume") == 3
    assert ctx.config.get("nope") is None
    assert ctx.config.get("nope", "fallback") == "fallback"
    assert ctx.config.all() == {
        "greeting": "hi", "loud": False, "volume": 3, "mode": "calm"}

    calls: list[dict] = []
    ctx.config.on_change(lambda values: calls.append(values))

    client = _client()
    url = "/api/plugins/pkgcfg_ctx/config"
    r = client.get(url)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["name"] == "pkgcfg_ctx"
    assert body["values"] == {"greeting": "hi", "loud": False, "volume": 3, "mode": "calm"}
    assert body["defaults"] == body["values"]

    r = client.put(url, json={"values": {"greeting": "hello", "loud": True}})
    assert r.status_code == 200, r.text
    assert r.json()["values"]["greeting"] == "hello"
    assert r.json()["defaults"]["greeting"] == "hi", "defaults 是声明默认值，不随写入变"

    # 无需重载：插件下一次读就是新值
    assert ctx.config.get("greeting") == "hello"
    assert ctx.config.get("loud") is True
    assert calls and calls[-1]["greeting"] == "hello", calls

    # 卸载：监听摘除，但磁盘上的配置值保留
    loader.unload_plugin("pkgcfg_ctx")
    assert plugctx._CONFIG_LISTENERS.get("pkgcfg_ctx") in (None, []), \
        "cleanup_plugin 应摘掉配置监听"
    saved = json.loads(Path(plugctx._CONFIG_FILE).read_text(encoding="utf-8"))
    assert saved["pkgcfg_ctx"]["greeting"] == "hello", "卸载不该删配置值"
    assert len(calls) == 1, "监听已摘除，后续写入不该再回调"


def test_disabled_plugin_config_is_still_reachable(plugin_sandbox) -> None:
    """禁用态的目录包仍能读写配置：schema 从磁盘 manifest 兜底取。"""
    root = plugin_sandbox
    _write_package(root, "pkgcfg_off", _CONFIG_MANIFEST, {"plugin.py": _CTX_SRC})
    client = _client()
    url = "/api/plugins/pkgcfg_off/config"

    assert client.post("/api/plugins/pkgcfg_off/disable").status_code == 200
    st = loader.plugin_states()["pkgcfg_off"]
    assert st["disabled"] and not st["loaded"], st

    r = client.get(url)
    assert r.status_code == 200, r.text
    assert [item["key"] for item in r.json()["config_schema"]] == [
        "greeting", "loud", "volume", "mode"]
    assert r.json()["values"]["greeting"] == "hi"

    r = client.put(url, json={"values": {"greeting": "disabled-edit"}})
    assert r.status_code == 200, r.text
    assert r.json()["values"]["greeting"] == "disabled-edit"

    # 重新启用后插件读到的就是禁用期间写的值
    assert client.post("/api/plugins/pkgcfg_off/enable").status_code == 200
    ctx = sys.modules["plugin_pkgcfg_off"].CTX[0]
    assert ctx.config.get("greeting") == "disabled-edit"


# ==========================================================================
# 6) 配置 API 校验
# ==========================================================================

_VALID_MANIFEST = {
    "name": "校验演示",
    "config_schema": {
        "enabled": {"type": "boolean", "default": True},
        "greeting": {"type": "string", "default": "hi", "max_length": 5},
        "ratio": {"type": "number", "default": 1.5, "min": 0, "max": 10},
        "mode": {"type": "select", "default": "a", "options": ["a", "b"]},
    },
}


def test_config_api_rejects_invalid_values(plugin_sandbox) -> None:
    """十类非法写入全部 400，且一次都不落盘。"""
    root = plugin_sandbox
    _write_package(root, "pkgcfg_valid", _VALID_MANIFEST, {"plugin.py": _CTX_SRC})
    client = _client()
    url = "/api/plugins/pkgcfg_valid/config"

    r = client.get(url)
    assert r.status_code == 200, r.text
    assert r.json()["values"] == {
        "enabled": True, "greeting": "hi", "ratio": 1.5, "mode": "a"}
    assert not Path(plugctx._CONFIG_FILE).exists(), "只读不该凭空写出配置文件"

    bad_values = [
        {"nope": 1},                          # 未知 key
        {"greeting": 123},                    # 类型错误（string ← int）
        {"enabled": "yes"},                   # 类型错误（boolean ← str）
        {"ratio": True},                      # bool 冒充 number
        {"ratio": 100},                       # 超 max
        {"ratio": -1},                        # 低于 min
        {"greeting": "太长了吧这个值"},        # 超 max_length=5
        {"mode": "z"},                        # select 越界
    ]
    for values in bad_values:
        r = client.put(url, json={"values": values})
        assert r.status_code == 400, f"{values} 应被拒绝，实际 {r.status_code}: {r.text}"
        assert r.json()["ok"] is False

    # NaN / Infinity 不是合法 JSON 字面量：直接发原始报文，确认服务端**确实**收到
    # 它们（httpx 的 json= 编码会不会拒绝 NaN 取决于实现，不能当下限用）
    for literal in ('{"values": {"ratio": NaN}}', '{"values": {"ratio": Infinity}}'):
        r = client.put(url, content=literal.encode("utf-8"),
                       headers={"Content-Type": "application/json"})
        assert r.status_code == 400, f"{literal} 应被拒绝，实际 {r.status_code}: {r.text}"
        assert r.json()["ok"] is False

    assert not Path(plugctx._CONFIG_FILE).exists(), "校验失败一次都不该写盘"

    # 合法写入：只改提交的两个键，其余保持默认
    r = client.put(url, json={"values": {"enabled": False, "mode": "b"}})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["values"] == {
        "enabled": False, "greeting": "hi", "ratio": 1.5, "mode": "b"}, body
    saved = json.loads(Path(plugctx._CONFIG_FILE).read_text(encoding="utf-8"))
    assert saved["pkgcfg_valid"] == {"enabled": False, "mode": "b"}, saved


def test_config_api_rejects_plugin_without_schema(plugin_sandbox) -> None:
    """没有声明 config_schema 的插件：GET 给空声明，PUT 直接 400。"""
    root = plugin_sandbox
    _write_package(root, "pkgcfg_noschema", {"name": "没有配置"}, {"plugin.py": _CTX_SRC})
    client = _client()
    url = "/api/plugins/pkgcfg_noschema/config"

    r = client.get(url)
    assert r.status_code == 200, r.text
    assert r.json()["config_schema"] == []
    assert r.json()["values"] == {}

    r = client.put(url, json={"values": {"x": 1}})
    assert r.status_code == 400, r.text
    assert "未声明可配置项" in r.json()["error"], r.text
    assert not Path(plugctx._CONFIG_FILE).exists()


def test_config_api_404_for_bad_or_missing_plugin(plugin_sandbox) -> None:
    """非法插件名与不存在的插件都返回 404（不是 400/500）。"""
    _ = plugin_sandbox
    client = _client()
    for name in ("pkgcfg_absent", "_hidden", "bad name"):
        encoded = name.replace(" ", "%20")
        r = client.get(f"/api/plugins/{encoded}/config")
        assert r.status_code == 404, f"{name}: {r.status_code} {r.text}"
        r = client.put(f"/api/plugins/{encoded}/config", json={"values": {}})
        assert r.status_code == 404, f"{name}: {r.status_code} {r.text}"
    assert not Path(plugctx._CONFIG_FILE).exists()


def test_validate_update_rejects_non_finite_numbers(plugin_sandbox) -> None:
    """NaN / Inf 在函数层就被拒——不依赖 HTTP 的 JSON 编码是否接受这些字面量。"""
    _ = plugin_sandbox
    schema = loader.normalize_config_schema(_VALID_MANIFEST)
    assert [item["key"] for item in schema] == ["enabled", "greeting", "ratio", "mode"]
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError):
            plugctx.validate_and_update_plugin_config("pkgcfg_num", schema, {"ratio": bad})
    assert not Path(plugctx._CONFIG_FILE).exists(), "非法数值不该写盘"

    values, defaults = plugctx.validate_and_update_plugin_config(
        "pkgcfg_num", schema, {"ratio": 2.5})
    assert values["ratio"] == 2.5 and defaults["ratio"] == 1.5
    assert values["greeting"] == "hi", "未提交的项保持默认值"


def test_config_schema_normalization_drops_bad_entries() -> None:
    """坏声明静默丢弃：非法 key / 未知 type / select 无 options / 默认值类型不符。"""
    meta = {"config_schema": [
        {"key": "good_bool", "type": "boolean", "default": "不是布尔"},
        {"key": "bad-key", "type": "boolean"},          # key 含非法字符
        {"key": "", "type": "string"},                  # 空 key
        {"key": "bad_type", "type": "datetime"},        # 未知类型
        {"key": "no_options", "type": "select"},        # select 没有 options
        {"key": "empty_options", "type": "select", "options": []},
        {"key": "pick", "type": "select", "default": "zzz", "options": ["a", "b"]},
        {"key": "text", "type": "string", "default": 5, "max_length": 0},
        {"key": "num", "type": "number", "default": float("nan"),
         "min": float("inf"), "max": 10},
        {"key": "mapping_form_ignored_by_list_branch"},
        "不是字典",
    ]}
    schema = loader.normalize_config_schema(meta)
    keys = [item["key"] for item in schema]
    assert keys == ["good_bool", "pick", "text", "num"], schema

    by_key = {item["key"]: item for item in schema}
    assert by_key["good_bool"]["default"] is False, "类型不符的 boolean 默认值回落 False"
    assert by_key["good_bool"]["label"] == "good_bool", "label 缺省用 key"
    assert by_key["good_bool"]["description"] == ""
    assert by_key["pick"]["default"] == "a", "select 默认值越界回落第一项"
    assert by_key["text"]["default"] == "", "类型不符的 string 默认值回落空串"
    assert "max_length" not in by_key["text"], "非正整数的 max_length 不该保留"
    assert by_key["num"]["default"] == 0, "NaN 默认值回落 0"
    assert "min" not in by_key["num"], "Inf 边界不该保留"
    assert by_key["num"]["max"] == 10

    # dict 写法：映射键即配置名，且 manifest 优先于代码内 meta
    mapping = {"config_schema": {"alpha": {"type": "boolean", "default": True},
                                 "beta": {"type": "string"}}}
    assert loader.normalize_config_schema(mapping) == [
        {"key": "alpha", "type": "boolean", "label": "alpha", "description": "",
         "default": True},
        {"key": "beta", "type": "string", "label": "beta", "description": "",
         "default": ""},
    ]
    # 非 dict / 非 list 的声明一律当没声明
    assert loader.normalize_config_schema({"config_schema": "oops"}) == []
    assert loader.normalize_config_schema({}) == []
    assert loader.normalize_config_schema(None) == []
