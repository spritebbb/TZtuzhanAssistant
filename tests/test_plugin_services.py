# -*- coding: utf-8 -*-
"""Part 2A 回归：插件间 Service 依赖。

覆盖十条验收点（每条对应实现清单里的一条，不是顺手加的断言）：

1. **拓扑加载**：提供方名字字母序在后（``zz_provider`` provides ``demo.echo``，
   ``aa_consumer`` requires 它）也能两者都加载，consumer 内 ``ctx.service()`` 可调用；
2. **缺依赖**：``requires`` 无人提供 → consumer ``loaded=False``、error 含
   ``缺少依赖服务: demo.missing``，且**模块代码一行都没执行**（哨兵文件不存在）；
3. **成环**：``a ↔ b`` 互相依赖 → 两者 error 含 ``循环依赖``，工具一个都不注册；
4. **同名服务**：两个插件 provide 同一个服务 → 后加载者失败、错误文案点明提供方，
   且它注册的工具已被回滚；
5. **声明与实现不一致**：manifest 声明 ``provides`` 但 ``register()`` 没调用
   ``ctx.provide`` → 加载失败并给出可读原因；
6. **级联下线 / 恢复**：禁用提供方 → 消费方 ``loaded=False``、error 含 ``已下线``、
   工具从 ``ToolRegistry`` 移除；``enable_plugin(提供方)`` → 消费方自动恢复；
7. **卸载清理**：``unload_plugin`` 后服务不再可查；``cleanup_all_plugins()`` 清空
   整个服务注册表；
8. **default 语义**：``ctx.service("x", None)`` 返回 ``None``；无默认值抛
   :class:`ServiceUnavailable`；
9. **非法服务名**：manifest 里写坏 → 错误以 ``manifest.json:`` 开头；
10. **状态透出**：``plugin_states()`` 的 ``provides`` / ``requires`` 与实现一致。

全部用 ``tmp_path`` 隔离 ``PLUGINS_DIR`` / 插件状态文件 / 插件配置，不碰真实
``plugins/`` 与 ``data/``。不依赖真实 LLM/网络。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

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
    """把插件目录 / 状态文件 / 配置路径与内存状态整体搬到 tmp_path。

    内存侧一并清空并快照还原：``_PLUGIN_STATE`` 留着别的用例加载过的真实插件时，
    一次 ``_discover_plugins`` + 依赖排序就会把它们的依赖解出来（跨用例假红）；
    ``_SERVICES`` 是进程级全局表，不隔离的话「服务已被 X 提供」会跨用例串味。
    """
    root = Path(tmp_path) / "services_plugins"
    root.mkdir(parents=True, exist_ok=True)
    saved_dir, saved_state_file = loader.PLUGINS_DIR, loader._STATE_FILE
    saved_config_file = plugctx._CONFIG_FILE
    saved_states = dict(loader._PLUGIN_STATE)
    saved_services = dict(plugctx._SERVICES)
    loader.PLUGINS_DIR = root
    loader._STATE_FILE = root / "plugins_state.json"
    plugctx._CONFIG_FILE = root / "plugin_configs.json"
    loader._disabled_cache = None
    loader._PLUGIN_STATE.clear()
    plugctx._SERVICES.clear()
    try:
        yield root
    finally:
        for name in list(loader._PLUGIN_STATE):
            loader.unload_plugin(name)
        loader._PLUGIN_STATE.clear()
        loader._PLUGIN_STATE.update(saved_states)
        plugctx._SERVICES.clear()
        plugctx._SERVICES.update(saved_services)
        loader.PLUGINS_DIR = saved_dir
        loader._STATE_FILE = saved_state_file
        plugctx._CONFIG_FILE = saved_config_file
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


def _provider_src(tool: str, service: str = "demo.echo") -> str:
    """提供方：``ctx.provide`` + 注册一个工具（工具用于验证卸载/回滚）。"""
    return (
        "from backend.tools.base import ToolRegistry\n"
        "class Echo:\n"
        "    def __call__(self, text):\n"
        "        return 'echo:' + str(text)\n"
        "def register(ctx):\n"
        "    ctx.provide('%s', Echo())\n"
        "    ToolRegistry.register_func(name='%s', description='提供方工具',\n"
        "        func=lambda **kw: 'ok', is_async=False,\n"
        "        input_schema={'type': 'object', 'properties': {}})\n" % (service, tool)
    )


def _consumer_src(tool: str, service: str = "demo.echo",
                  marker: str = "consumer_executed.txt") -> str:
    """消费方：模块顶层写哨兵文件（证明「模块代码有没有被执行」）+ 一个工具。

    工具里**每次都调用** ``ctx.service()``——这正是文档约定的用法：绝不能把
    实现在模块级缓存下来（提供方重载后旧引用会失效）。
    """
    return (
        "from pathlib import Path\n"
        "from backend.tools.base import ToolRegistry\n"
        "Path(__file__).with_name('%s').write_text('executed', encoding='utf-8')\n"
        "def register(ctx):\n"
        "    def _call(**kw):\n"
        "        return ctx.service('%s')(kw.get('text', 'hi'))\n"
        "    ToolRegistry.register_func(name='%s', description='消费方工具',\n"
        "        func=_call, is_async=False,\n"
        "        input_schema={'type': 'object', 'properties': {}})\n" % (marker, service, tool)
    )


def _write_pair(root: Path) -> None:
    """标准的「提供方 zz_provider + 消费方 aa_consumer」一对插件包。"""
    _write_package(root, "zz_provider",
                   {"name": "提供方", "provides": ["demo.echo"]},
                   {"plugin.py": _provider_src("p2a_provider_tool")})
    _write_package(root, "aa_consumer",
                   {"name": "消费方", "requires": ["demo.echo"]},
                   {"plugin.py": _consumer_src("p2a_consumer_tool")})


# ==========================================================================
# 1) 拓扑加载：提供方字母序在后也能先加载
# ==========================================================================


def test_dependency_order_loads_provider_before_consumer(plugin_sandbox) -> None:
    """``zz_provider`` 提供 ``demo.echo``，``aa_consumer`` 依赖它 → 两者都加载。"""
    root = plugin_sandbox
    _write_pair(root)

    loaded = loader.load_all_plugins(root)
    assert loaded == ["zz_provider", "aa_consumer"], \
        f"拓扑顺序应是提供方在前（不能按名字字母序）: {loaded}"

    states = loader.plugin_states()
    assert states["zz_provider"]["loaded"] and not states["zz_provider"]["error"], states
    assert states["aa_consumer"]["loaded"] and not states["aa_consumer"]["error"], states
    assert (root / "aa_consumer" / "consumer_executed.txt").exists(), \
        "消费方成功加载时，模块代码当然执行过"

    # 消费方真的能取到服务（且每次用时再取，不是缓存的旧引用）
    tool = ToolRegistry.get("p2a_consumer_tool")
    assert tool is not None, "消费方工具应已注册"
    assert tool.func(text="hi") == "echo:hi", tool.func(text="hi")

    assert plugctx.service_registry() == {"demo.echo": "zz_provider"}
    assert plugctx.service_provider("demo.echo") == "zz_provider"
    assert plugctx.plugin_provided_services("zz_provider") == ["demo.echo"]
    assert plugctx.plugin_provided_services("aa_consumer") == []


# ==========================================================================
# 2) 缺依赖：不执行模块代码
# ==========================================================================


def test_missing_required_service_skips_module_execution(plugin_sandbox) -> None:
    """``requires`` 无人提供 → loaded=False + 可读原因，且模块代码没执行过。"""
    root = plugin_sandbox
    _write_package(root, "p2a_orphan",
                   {"name": "孤儿消费方", "requires": ["demo.missing"]},
                   {"plugin.py": _consumer_src("p2a_orphan_tool", service="demo.missing",
                                               marker="orphan_executed.txt")})

    assert loader.load_all_plugins(root) == [], \
        f"依赖缺失的插件不该算加载成功: {loader.plugin_states()}"

    st = loader.plugin_states()["p2a_orphan"]
    assert not st["loaded"], st
    assert "缺少依赖服务: demo.missing" in st["error"], st["error"]
    assert st["requires"] == ["demo.missing"], st
    # 关键断言：模块代码一行都没执行（顶层哨兵文件不存在）
    assert not (root / "p2a_orphan" / "orphan_executed.txt").exists(), \
        "依赖不满足时不该执行插件模块代码"
    assert ToolRegistry.get("p2a_orphan_tool") is None
    assert "plugin_p2a_orphan" not in sys.modules, "连模块都不该进 sys.modules"


def test_disabled_provider_blocks_consumer_statically(plugin_sandbox) -> None:
    """提供方被禁用 → 预判失败文案要点明「提供方 X 已禁用」。"""
    root = plugin_sandbox
    _write_pair(root)
    assert loader.set_disabled("zz_provider", True)

    assert loader.load_all_plugins(root) == []
    st = loader.plugin_states()["aa_consumer"]
    assert not st["loaded"], st
    assert "缺少依赖服务: demo.echo" in st["error"], st["error"]
    assert "zz_provider" in st["error"] and "已禁用" in st["error"], st["error"]
    assert not (root / "aa_consumer" / "consumer_executed.txt").exists()


# ==========================================================================
# 3) 循环依赖
# ==========================================================================


def test_cycle_is_reported_and_nothing_loads(plugin_sandbox) -> None:
    """``a ↔ b`` 互相依赖 → 两者都失败且文案含「循环依赖」，工具一个都不注册。"""
    root = plugin_sandbox
    _write_package(root, "p2a_cyc_a",
                   {"name": "环 A", "provides": ["cyc.a"], "requires": ["cyc.b"]},
                   {"plugin.py": _provider_src("p2a_cyc_a_tool", service="cyc.a")})
    _write_package(root, "p2a_cyc_b",
                   {"name": "环 B", "provides": ["cyc.b"], "requires": ["cyc.a"]},
                   {"plugin.py": _provider_src("p2a_cyc_b_tool", service="cyc.b")})

    assert loader.load_all_plugins(root) == []
    states = loader.plugin_states()
    for name in ("p2a_cyc_a", "p2a_cyc_b"):
        assert not states[name]["loaded"], states[name]
        assert "循环依赖" in states[name]["error"], states[name]["error"]
    assert ToolRegistry.get("p2a_cyc_a_tool") is None
    assert ToolRegistry.get("p2a_cyc_b_tool") is None
    assert plugctx.service_registry() == {}, "成环的插件不该有机会注册服务"


# ==========================================================================
# 4) 同名服务：后加载者失败 + 工具回滚
# ==========================================================================


def test_duplicate_service_registration_fails_and_rolls_back(plugin_sandbox) -> None:
    """两个插件 provide 同一服务 → 后者失败，错误点明提供方，工具已回滚。"""
    root = plugin_sandbox
    _write_package(root, "p2a_dup_a",
                   {"name": "重复服务 A", "provides": ["dup.svc"]},
                   {"plugin.py": _provider_src("p2a_dup_a_tool", service="dup.svc")})
    _write_package(root, "p2a_dup_b",
                   {"name": "重复服务 B", "provides": ["dup.svc"]},
                   {"plugin.py": _provider_src("p2a_dup_b_tool", service="dup.svc")})

    loaded = loader.load_all_plugins(root)
    assert loaded == ["p2a_dup_a"], f"先加载者成功、后加载者失败: {loaded}"

    st = loader.plugin_states()["p2a_dup_b"]
    assert not st["loaded"], st
    assert "已由插件 p2a_dup_a 提供" in st["error"], st["error"]
    # 失败者注册过的工具必须被回滚（不许半注册残留）
    assert ToolRegistry.get("p2a_dup_b_tool") is None, "失败插件注册的工具应已回滚"
    assert ToolRegistry.get("p2a_dup_a_tool") is not None, "成功插件的工具不该被误删"
    assert plugctx.service_registry() == {"dup.svc": "p2a_dup_a"}


# ==========================================================================
# 5) 声明了 provides 却没调用 ctx.provide
# ==========================================================================


def test_declared_provides_without_registration_fails(plugin_sandbox) -> None:
    """manifest 声明 provides 但 register() 未 provide → 加载失败并说明原因。"""
    root = plugin_sandbox
    _write_package(root, "p2a_liar",
                   {"name": "空头承诺", "provides": ["demo.promised"]},
                   {"plugin.py": "PLUGIN_META = {'name': '空头承诺'}\n"
                                 "def register(ctx):\n"
                                 "    return None\n"})

    assert loader.load_plugin(root / "p2a_liar") is None
    st = loader.plugin_states()["p2a_liar"]
    assert not st["loaded"], st
    assert "声明 provides demo.promised" in st["error"], st["error"]
    assert "未调用 ctx.provide" in st["error"], st["error"]
    assert plugctx.service_registry() == {}


# ==========================================================================
# 6) 级联下线 + 级联恢复
# ==========================================================================


def test_disable_provider_cascades_and_enable_restores(plugin_sandbox) -> None:
    """禁用提供方 → 消费方级联下线；重新启用提供方 → 消费方自动回来。"""
    root = plugin_sandbox
    _write_pair(root)
    assert loader.load_all_plugins(root) == ["zz_provider", "aa_consumer"]
    assert ToolRegistry.get("p2a_consumer_tool") is not None

    assert loader.set_disabled("zz_provider", True)

    states = loader.plugin_states()
    assert states["zz_provider"]["disabled"] and not states["zz_provider"]["loaded"], states
    consumer = states["aa_consumer"]
    assert not consumer["loaded"], consumer
    assert "已下线" in consumer["error"], consumer["error"]
    assert "zz_provider" in consumer["error"], consumer["error"]
    assert not consumer["disabled"], "级联下线是「依赖没了」，不是用户禁用"
    assert ToolRegistry.get("p2a_consumer_tool") is None, "消费方工具应随级联下线移除"
    assert plugctx.service_registry() == {}
    # 禁用状态只写 plugins.json 的 disabled 列表（出厂默认的 system 也在里头，
    # 那是 _load_disabled 的既有语义），不该把级联下线的消费方也写进去
    saved = json.loads(loader._STATE_FILE.read_text(encoding="utf-8"))
    assert "zz_provider" in saved["disabled"], saved
    assert "aa_consumer" not in saved["disabled"], saved

    assert loader.enable_plugin("zz_provider"), \
        f"提供方应可重新启用: {loader.plugin_states().get('zz_provider')}"
    states = loader.plugin_states()
    assert states["zz_provider"]["loaded"], states["zz_provider"]
    assert states["aa_consumer"]["loaded"], \
        f"提供方就绪后消费方应自动恢复: {states['aa_consumer']}"
    assert states["aa_consumer"]["error"] == "", states["aa_consumer"]
    assert ToolRegistry.get("p2a_consumer_tool") is not None, "恢复后工具应回来"
    assert ToolRegistry.get("p2a_consumer_tool").func(text="yo") == "echo:yo"


# ==========================================================================
# 7) 卸载清理
# ==========================================================================


def test_unload_revokes_services_and_cleanup_all_clears(plugin_sandbox) -> None:
    """``unload_plugin`` 撤销服务；``cleanup_all_plugins()`` 清空整张服务表。"""
    root = plugin_sandbox
    _write_pair(root)
    assert loader.load_all_plugins(root) == ["zz_provider", "aa_consumer"]
    assert plugctx.service_provider("demo.echo") == "zz_provider"

    loader.unload_plugin("zz_provider")
    assert "demo.echo" not in plugctx.service_registry(), plugctx.service_registry()
    assert plugctx.service_provider("demo.echo") is None
    assert plugctx.plugin_provided_services("zz_provider") == []

    # 装回来 → 再全清：cleanup_all_plugins 连「只在服务表里出现过」的插件也要收
    assert loader.load_plugin(root / "zz_provider") == "zz_provider"
    assert plugctx.service_provider("demo.echo") == "zz_provider"
    cleaned = plugctx.cleanup_all_plugins()
    assert "zz_provider" in cleaned, cleaned
    assert plugctx._SERVICES == {}, f"cleanup_all_plugins 应清空服务表: {plugctx._SERVICES}"
    assert plugctx.service_registry() == {}
    assert plugctx.service_provider("demo.echo") is None


# ==========================================================================
# 8) default 语义 / 服务名非法
# ==========================================================================


def test_service_default_and_unavailable(plugin_sandbox) -> None:
    """``ctx.service(name, None)`` 返回 None；不给默认值则抛 ServiceUnavailable。"""
    _ = plugin_sandbox
    ctx = plugctx.PluginContext("probe", None)

    assert ctx.service("demo.absent", None) is None, "显式 default=None 必须原样返回"
    assert ctx.service("demo.absent", "fallback") == "fallback"
    with pytest.raises(plugctx.ServiceUnavailable) as exc:
        ctx.service("demo.absent")
    assert "服务不可用: demo.absent" in str(exc.value), str(exc.value)
    # ServiceUnavailable 是 LookupError 的子类：调用方想一网打尽也有抓手
    assert isinstance(exc.value, LookupError)

    # 注册后即可取到；同插件重复 provide 同名是覆盖，不是冲突
    ctx.provide("demo.echo", lambda text: "v1:" + text)
    assert ctx.service("demo.echo")("a") == "v1:a"
    ctx.provide("demo.echo", lambda text: "v2:" + text)
    assert ctx.service("demo.echo")("a") == "v2:a"

    # 别家想抢同一个名字 → ValueError（点明现有提供方）
    other = plugctx.PluginContext("intruder", None)
    with pytest.raises(ValueError) as conflict:
        other.provide("demo.echo", lambda text: "x")
    assert "已由插件 probe 提供" in str(conflict.value), str(conflict.value)

    # 非法服务名 / None 实现
    for bad in ("", "Demo.Echo", "demo..echo", "1demo", "demo-echo", "a" * 65):
        with pytest.raises(ValueError):
            ctx.provide(bad, lambda: None)
    with pytest.raises(TypeError):
        ctx.provide("demo.none", None)
    assert plugctx.validate_service_name("demo.echo") == "demo.echo"
    assert plugctx.SERVICE_NAME_RE.pattern == r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$"


def test_manifest_with_invalid_service_name_is_rejected(plugin_sandbox) -> None:
    """manifest 里的服务名写坏 → 错误以 ``manifest.json:`` 开头。"""
    root = plugin_sandbox
    _write_package(root, "p2a_badname",
                   {"name": "坏服务名", "provides": ["Demo Echo"]},
                   {"plugin.py": "def register(ctx):\n    return None\n"})

    assert loader.load_plugin(root / "p2a_badname") is None
    st = loader.plugin_states()["p2a_badname"]
    assert not st["loaded"], st
    assert st["error"].startswith("ValueError: manifest.json: "), st["error"]
    assert "provides" in st["error"], st["error"]

    # 非数组声明同样被拒
    _write_package(root, "p2a_badtype",
                   {"name": "坏类型", "requires": "demo.echo"},
                   {"plugin.py": "def register(ctx):\n    return None\n"})
    assert loader.load_plugin(root / "p2a_badtype") is None
    st = loader.plugin_states()["p2a_badtype"]
    assert st["error"].startswith("ValueError: manifest.json: "), st["error"]


# ==========================================================================
# 9) plugin_states 透出 provides / requires
# ==========================================================================


def test_plugin_states_expose_service_declarations(plugin_sandbox) -> None:
    """``plugin_states()`` 每项都带 ``provides`` / ``requires`` 快照。"""
    root = plugin_sandbox
    _write_pair(root)
    assert loader.load_all_plugins(root) == ["zz_provider", "aa_consumer"]

    states = loader.plugin_states()
    assert states["zz_provider"]["provides"] == ["demo.echo"], states["zz_provider"]
    assert states["zz_provider"]["requires"] == [], states["zz_provider"]
    assert states["aa_consumer"]["provides"] == [], states["aa_consumer"]
    assert states["aa_consumer"]["requires"] == ["demo.echo"], states["aa_consumer"]
    # 计数同样记在 hooks 里（管理面板可见「这个插件注册过几个服务」）
    assert states["zz_provider"]["hooks"].get("service") == 1, states["zz_provider"]["hooks"]

    # 快照是副本：改它不影响真实状态
    states["zz_provider"]["provides"].append("demo.fake")
    assert loader.plugin_states()["zz_provider"]["provides"] == ["demo.echo"]
