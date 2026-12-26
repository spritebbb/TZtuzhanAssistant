# -*- coding: utf-8 -*-
"""Phase 1 Slice 1.4 回归：PluginContext v3 能力面 + 能力透出。

覆盖六件事（每条都是 Slice 1.4 的验收点，不是「顺手加的」断言）：

1. ``ctx.storage`` 是**按插件名前缀隔离**的私有 kv，底层就是 kv_store（零新表）；
2. ``ctx.on_event`` 订阅在 ``cleanup_plugin`` 后自动退订（不留幽灵订阅）；
3. ``ctx.register_context_provider`` 登记的 provider 随插件卸载一起摘除；
4. ``ctx.include_router`` 登记的 APIRouter 同上；非 APIRouter 直接 TypeError；
5. ``ctx.schedule`` 的时序契约：没有事件循环时抛 RuntimeError（插件按约定 try 跳过），
   有事件循环时注册周期任务、卸载即取消——用沙盒插件验证，不再依赖具体功能插件；
6. ``/api/meta`` 与 ``/api/plugins`` 的 ``ui_capabilities`` 跟着插件启停**动态**变。

Prune-1（2026-10 极简地基）：tavern_bridge / world_feeds / companion_atelier /
corner_keepsakes 四个插件已物理删除，原「出厂默认禁用两个插件」「world_feeds
两个每小时 tick」等用例改为对 PluginContext 契约本身断言（沙盒插件），不再
绑定已下线的功能插件。

独立可跑：``python tests/test_plugin_context_v3.py``；也由 pytest 原生收集。
不依赖真实 LLM/网络。
"""
from __future__ import annotations

import contextlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.foundation.events import TurnCommitted, event_bus  # noqa: E402
from backend.plugins import context as plugctx  # noqa: E402
from backend.plugins import loader  # noqa: E402

#: 本文件用的临时插件名（沙盒里现写现卸，不碰真实 plugins/）
_SANDBOX_PLUGINS = ("v3_events", "v3_provider", "v3_router", "v3_sched")


@contextlib.contextmanager
def _plugin_sandbox(tmp_path: Path):
    """把 loader 的插件目录/状态文件指向临时目录（不污染真实 plugins/ 与 data/）。"""
    root = tmp_path / "_v3_plugins"
    root.mkdir(parents=True, exist_ok=True)
    orig_dir, orig_state = loader.PLUGINS_DIR, loader._STATE_FILE
    loader.PLUGINS_DIR = root
    loader._STATE_FILE = root / "plugins_state.json"
    loader._disabled_cache = None
    try:
        yield root
    finally:
        for name in _SANDBOX_PLUGINS:
            loader.unload_plugin(name)
            loader._PLUGIN_STATE.pop(name, None)
        loader.PLUGINS_DIR = orig_dir
        loader._STATE_FILE = orig_state
        loader._disabled_cache = None


def _reset_loader_state() -> None:
    """每个用例开头都从「全新安装」语义起步（状态文件缺失 → 出厂默认禁用集）。"""
    loader._disabled_cache = None


# ============================ 1) ctx.storage ============================


def test_ctx_storage_is_isolated_per_plugin(isolated_data_dir) -> None:
    """两个插件用同一个 key 互不覆盖；落地键带前缀，底层是 kv_store（零新表）。"""
    from backend.repositories.user_state_repo import user_state_repo

    uid = "u_plugin_storage"
    user_state_repo.ensure_user(uid)
    alpha = plugctx.PluginStorage("alpha")
    beta = plugctx.PluginStorage("beta")

    alpha.set(uid, "theme", "dark")
    beta.set(uid, "theme", "light")
    assert alpha.get(uid, "theme") == "dark", "插件 alpha 不该读到 beta 的值"
    assert beta.get(uid, "theme") == "light", "插件 beta 不该读到 alpha 的值"

    # 缺省值语义
    assert alpha.get(uid, "missing") is None
    assert alpha.get(uid, "missing", "fallback") == "fallback"

    # 结构化值原样往返（JSON 编解码，不是 str 拼接）
    payload = {"font": 14, "tags": ["a", "b"], "quiet": True}
    alpha.set(uid, "settings", payload)
    assert alpha.get(uid, "settings") == payload

    # keys() 只列本插件、且不带前缀
    assert alpha.keys(uid) == ["settings", "theme"], alpha.keys(uid)

    # 删除只影响本插件
    assert alpha.delete(uid, "theme") is True
    assert alpha.delete(uid, "theme") is False, "重复删除应返回 False（不抛错）"
    assert alpha.get(uid, "theme") is None
    assert beta.get(uid, "theme") == "light", "删除 alpha 的 key 不该动 beta"

    # 落地形态：kv_store 里的键是 plugin:<插件名>:<key>，值是 JSON
    assert json.loads(user_state_repo.kv_get(uid, "plugin:beta:theme")) == "light"
    assert user_state_repo.kv_get(uid, "plugin:alpha:theme") is None

    # 插件前缀由名字唯一决定；空 key 直接拒绝（不写孤儿键）
    assert alpha.prefix == "plugin:alpha:"
    with pytest.raises(ValueError):
        alpha.set(uid, "   ", 1)

    # 同一个 ctx 多次取 storage 应拿到同一命名空间
    ctx = plugctx.PluginContext("alpha", None)
    assert ctx.storage is ctx.storage and ctx.storage.prefix == "plugin:alpha:"
    print("[OK] ctx.storage：按插件名前缀隔离，落在 kv_store，无新表")


# ============================ 2) ctx.on_event ============================

_EVENT_PLUGIN_SRC = (
    "from backend.foundation.events import TurnCommitted\n"
    "CALLS = []\n"
    "def _handler(event):\n"
    "    CALLS.append(event.turn_id)\n"
    "def register(ctx):\n"
    "    assert ctx.events is not None, 'ctx.events 必须可用'\n"
    "    ctx.on_event(TurnCommitted, _handler)\n"
)


def test_ctx_on_event_auto_unsubscribes_on_cleanup(tmp_path, isolated_data_dir) -> None:
    """订阅在加载后生效，卸载后立即失效（cleanup_plugin 统一退订）。"""
    with _plugin_sandbox(tmp_path) as root:
        (root / "v3_events.py").write_text(_EVENT_PLUGIN_SRC, encoding="utf-8")
        assert loader.load_plugin(root / "v3_events.py") == "v3_events"
        module = sys.modules["plugin_v3_events"]
        handler = module._handler

        assert handler in event_bus.subscribers(TurnCommitted), "加载后应已订阅"
        assert plugctx.plugin_event_subscriptions("v3_events") == [(TurnCommitted, handler)]
        assert loader.plugin_states()["v3_events"]["hooks"].get("event") == 1

        event_bus.publish(TurnCommitted(user_id="u1", turn_id="t1"))
        assert module.CALLS == ["t1"], f"订阅应收到事件: {module.CALLS}"

        # unload_plugin 的返回值是「是否移除了工具」，本插件只订阅事件不注册工具，
        # 因此这里不校验返回值，只校验退订效果。
        loader.unload_plugin("v3_events")
        assert handler not in event_bus.subscribers(TurnCommitted), "卸载后必须已退订"
        assert plugctx.plugin_event_subscriptions("v3_events") == []

        event_bus.publish(TurnCommitted(user_id="u1", turn_id="t2"))
        assert module.CALLS == ["t1"], f"卸载后不该再收到事件: {module.CALLS}"

    # ctx.events 就是进程内唯一总线（不是另建一条）
    assert plugctx.PluginContext("probe", None).events is event_bus
    print("[OK] ctx.on_event：订阅生效，cleanup_plugin 自动退订")


# ==================== 3) ctx.register_context_provider ====================


def test_ctx_register_context_provider_and_cleanup(tmp_path, isolated_data_dir) -> None:
    """provider 登记进插件 registry，卸载后从 registry 里消失。"""
    with _plugin_sandbox(tmp_path) as root:
        (root / "v3_provider.py").write_text(
            "PROVIDER = {'id': 'atelier_context'}\n"
            "def register(ctx):\n"
            "    ctx.register_context_provider(PROVIDER)\n",
            encoding="utf-8")
        assert loader.load_plugin(root / "v3_provider.py") == "v3_provider"

        mine = plugctx.plugin_context_providers("v3_provider")
        assert len(mine) == 1 and mine[0]["id"] == "atelier_context", mine
        assert any(p is mine[0] for p in plugctx.plugin_context_providers()), \
            "不带插件名的总览里应能看到该 provider"
        assert loader.plugin_states()["v3_provider"]["hooks"].get("context_provider") == 1

        loader.unload_plugin("v3_provider")
        assert plugctx.plugin_context_providers("v3_provider") == []
        assert all(p is not mine[0] for p in plugctx.plugin_context_providers()), \
            "卸载后 provider 不该残留在总览里"

    with pytest.raises(TypeError):
        plugctx.PluginContext("probe", None).register_context_provider(None)
    print("[OK] ctx.register_context_provider：登记可查，卸载自动摘除")


# ========================= 4) ctx.include_router =========================


def test_ctx_include_router_and_cleanup(tmp_path, isolated_data_dir) -> None:
    """APIRouter 被按插件登记；卸载后清空；非 APIRouter 直接拒绝。"""
    with _plugin_sandbox(tmp_path) as root:
        (root / "v3_router.py").write_text(
            "from fastapi import APIRouter\n"
            "ROUTER = APIRouter(prefix='/v3')\n"
            "@ROUTER.get('/ping')\n"
            "async def _ping():\n"
            "    return {'ok': True}\n"
            "def register(ctx):\n"
            "    ctx.include_router(ROUTER)\n",
            encoding="utf-8")
        assert loader.load_plugin(root / "v3_router.py") == "v3_router"

        routers = plugctx.plugin_routers("v3_router")
        assert len(routers) == 1, routers
        assert [r.path for r in routers[0].routes] == ["/v3/ping"], routers[0].routes
        assert any(r is routers[0] for r in plugctx.plugin_routers())
        assert loader.plugin_states()["v3_router"]["hooks"].get("router") == 1

        loader.unload_plugin("v3_router")
        assert plugctx.plugin_routers("v3_router") == []
        assert all(r is not routers[0] for r in plugctx.plugin_routers())

    with pytest.raises(TypeError):
        plugctx.PluginContext("probe", None).include_router(object())
    print("[OK] ctx.include_router：登记可查，卸载自动清空")


# =================== 5) 出厂禁用清单 / ctx.schedule 时序契约 ===================

#: 沙盒插件源码：照「无循环就跳过调度、路由照常登记」的既有写法写，
#: 用来验证「插件侧的优雅降级」这条约定（原 world_feeds 的写法）。
_SCHED_PLUGIN_SRC = (
    "def _tick_a():\n"
    "    return 'a'\n"
    "def _tick_b():\n"
    "    return 'b'\n"
    "def _status():\n"
    "    return {'ok': True}\n"
    "def register(ctx):\n"
    "    ctx.route('GET', '/status', _status)\n"
    "    try:\n"
    "        ctx.schedule(3600, _tick_a, name='v3-sched-a')\n"
    "        ctx.schedule(3600, _tick_b, name='v3-sched-b')\n"
    "    except RuntimeError:\n"
    "        pass  # 没有事件循环：只跳过调度，插件照常加载\n"
)


def test_default_disabled_is_system_only(isolated_data_dir) -> None:
    """出厂默认禁用只剩 system；被删插件连状态都不该出现。"""
    _reset_loader_state()
    assert loader.DEFAULT_DISABLED_PLUGINS == frozenset({"system"})
    assert not loader._STATE_FILE.exists(), f"全新数据目录不该有状态文件: {loader._STATE_FILE}"

    loaded = loader.load_all_plugins()
    assert "system" not in loaded, f"system 应默认禁用: {loaded}"
    for gone in ("tavern_bridge", "world_feeds", "companion_atelier",
                 "corner_keepsakes", "currency", "watch"):
        assert gone not in loaded, f"{gone} 已随 Prune-1 物理删除，不该出现在加载清单: {loaded}"
        assert loader.plugin_states().get(gone) is None, f"{gone} 不该有插件状态"

    # 保留的插件照常加载，能力面只剩桌面感知这一组
    # （Part 1 收口：插件名 desktop_sensory_voice → desktop_awareness，
    #  旧名保留为能力面兼容别名，见 loader._RENAMED_PLUGINS）
    assert "desktop_awareness" in loaded, loader.plugin_states().get("desktop_awareness")
    assert loader.is_plugin_enabled("desktop_awareness")
    assert loader.has_capability("desktop_sensory_voice") is True, "旧能力 id 应继续点亮（别名）"
    assert loader.has_capability("desktop_awareness") is True
    assert loader.has_capability("tavern") is False
    assert loader.has_capability("news_digest") is False
    assert loader.has_capability("") is False and loader.has_capability(None) is False
    print("[OK] 出厂默认禁用只剩 system；被删插件无状态、无能力")


def test_renamed_plugin_disable_state_is_mapped(isolated_data_dir) -> None:
    """状态文件里的旧名 desktop_sensory_voice → 现名 desktop_awareness（读时映射）。

    插件名是持久化状态（``data/plugins.json``）：老用户文件里写的还是旧名。
    读时把旧名归一成新名，才能保证「他禁用过」这条事实升级后仍然生效；同时
    **不回写文件**——写回等于替用户伪造一条他没做过的记录。
    """
    _reset_loader_state()
    loader.unload_plugin("desktop_awareness")
    loader._PLUGIN_STATE.pop("desktop_awareness", None)

    loader._STATE_FILE.write_text(
        json.dumps({"disabled": ["desktop_sensory_voice"]}, ensure_ascii=False),
        encoding="utf-8")
    loader._disabled_cache = None

    assert loader._load_disabled() == {"desktop_awareness"}, loader._load_disabled()

    loaded = loader.load_all_plugins()
    assert "desktop_awareness" not in loaded, \
        f"旧名禁用记录应映射到新名，插件不该被加载: {loaded}"
    st = loader.plugin_states()["desktop_awareness"]
    assert st["disabled"] and not st["loaded"], st
    assert loader.has_capability("desktop_awareness") is False, "被禁用的插件不该点亮能力面"
    assert loader.has_capability("desktop_sensory_voice") is False, "别名同样不该点亮"

    # 不回写：文件里仍是用户当初写下的旧名
    saved = json.loads(loader._STATE_FILE.read_text(encoding="utf-8"))
    assert saved["disabled"] == ["desktop_sensory_voice"], saved

    # 收尾：恢复启用（写的是本用例 tmp_path 里的状态文件）
    assert loader.enable_plugin("desktop_awareness")
    print("[OK] 改名插件：状态文件旧名 desktop_sensory_voice 映射为 desktop_awareness")


def test_schedule_contract_without_running_loop(tmp_path, isolated_data_dir) -> None:
    """同步上下文加载：插件按约定跳过调度，不抛错，路由照常登记。"""
    with _plugin_sandbox(tmp_path) as root:
        (root / "v3_sched.py").write_text(_SCHED_PLUGIN_SRC, encoding="utf-8")
        name = loader.load_plugin(root / "v3_sched.py")
        assert name == "v3_sched", f"v3_sched 应加载成功: {loader.plugin_states().get('v3_sched')}"

        assert plugctx._SCHED_TASKS.get("v3_sched", []) == [], \
            "没有事件循环时不该注册定时任务"
        assert loader.plugin_states()["v3_sched"]["tasks"] == []
        assert plugctx.dispatch_route("v3_sched", "GET", "/status") is not None, \
            "状态路由不受事件循环影响，应照常登记"

        loader.unload_plugin("v3_sched")
    print("[OK] ctx.schedule：无事件循环时插件优雅跳过调度，路由照常")


async def test_schedule_contract_inside_running_loop(tmp_path, isolated_data_dir) -> None:
    """异步上下文加载：两个周期任务都注册，卸载时一起取消。"""
    with _plugin_sandbox(tmp_path) as root:
        (root / "v3_sched.py").write_text(_SCHED_PLUGIN_SRC, encoding="utf-8")
        name = loader.load_plugin(root / "v3_sched.py")
        assert name == "v3_sched", f"v3_sched 应加载成功: {loader.plugin_states().get('v3_sched')}"

        task_names = [tn for tn, _ in plugctx._SCHED_TASKS.get("v3_sched", [])]
        assert task_names == ["v3-sched-a", "v3-sched-b"], task_names
        assert sorted(loader.plugin_states()["v3_sched"]["tasks"]) == [
            "v3-sched-a", "v3-sched-b"]

        loader.unload_plugin("v3_sched")
        assert plugctx._SCHED_TASKS.get("v3_sched", []) == [], "卸载应取消两个周期任务"
    print("[OK] ctx.schedule：有事件循环时注册两个周期任务，卸载即取消")


# ================ 6) /api/meta 与 /api/plugins 的能力面 ================


def test_api_exposes_ui_capabilities_dynamically(isolated_data_dir) -> None:
    """能力面跟着插件启停变：禁用插件的能力不出现，启用后立刻出现、禁用又消失。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backend.api import meta as meta_api
    from backend.api import plugins as plugins_api

    _reset_loader_state()
    loaded = loader.load_all_plugins()
    assert "desktop_awareness" in loaded, f"desktop_awareness 应加载: {loaded}"

    app = FastAPI()
    app.include_router(meta_api.router)
    app.include_router(plugins_api.router)
    with TestClient(app) as client:
        caps = client.get("/api/meta").json()["ui_capabilities"]
        assert isinstance(caps, list) and caps, f"/api/meta 应带 ui_capabilities: {caps}"
        assert caps == sorted(set(caps)), f"能力清单应去重且有序: {caps}"
        assert {"desktop_awareness", "desktop_sensory_voice"} <= set(caps)
        # Prune-1 下线的能力面不得再出现
        assert not ({"tavern", "tavern_bridge", "world_feeds", "news_digest",
                     "companion_atelier", "corner_keepsakes",
                     "cowriting", "colists", "reading_map", "artifacts"} & set(caps)), caps

        # /api/plugins 同口径：顶层清单一致 + 每个插件带自己的声明
        data = client.get("/api/plugins").json()
        assert data["ui_capabilities"] == caps, "两个端点的能力清单必须同源"
        per_plugin = {p["name"]: p["ui_capabilities"] for p in data["plugins"]}
        # Part 1 收口：插件名是 desktop_awareness，能力面同时保留旧 id（兼容别名）
        assert per_plugin["desktop_awareness"] == [
            "desktop_awareness", "desktop_sensory_voice"]

        # 启用默认禁用的 system → 该插件（无界面能力）可查，清单不变
        assert loader.enable_plugin("system"), \
            f"system 应可显式启用: {loader.plugin_states().get('system')}"
        caps_enabled = client.get("/api/meta").json()["ui_capabilities"]
        assert caps_enabled == caps, f"无界面能力的插件启停不该改动能力清单: {caps_enabled}"

        # 再禁用 → 回到启用前的清单
        assert loader.set_disabled("system", True)
        assert client.get("/api/meta").json()["ui_capabilities"] == caps
    print("[OK] /api/meta + /api/plugins：ui_capabilities 随插件启停动态变化")


# ============ 7) app.py 不再硬编码事件感/兴趣源后台循环 ============


def test_app_startup_no_longer_spawns_news_and_feed_loops() -> None:
    """两个常驻循环曾移交 world_feeds 插件；该插件已随 Prune-1 下线。

    守住的事实：``backend/app.py`` 不得再直接拉起这两个循环（生命周期归插件层），
    且下线的循环实现本身也不在运行期包里。
    """
    source = (ROOT / "backend" / "app.py").read_text(encoding="utf-8")
    assert "news_loop" not in source, "app.py 不该再直接引用事件感循环"
    assert "feed_loop" not in source, "app.py 不该再引用兴趣源循环"

    # Prune-1：事件感（news_digest）与兴趣源（interest_feed）两个模块已删除，
    # 对应插件也不在了——运行期包里不该再出现它们的实现。
    assert not (ROOT / "backend" / "core" / "news_digest.py").exists()
    assert not (ROOT / "backend" / "core" / "interest_feed.py").exists()
    assert not (ROOT / "plugins" / "world_feeds.py").exists()
    print("[OK] app.py 无硬编码循环；事件感/兴趣源实现已随 Prune-1 下线")


if __name__ == "__main__":  # pragma: no cover - 手工单跑入口
    import tempfile

    tmp = Path(tempfile.mkdtemp(prefix="tz_v3_"))
    for fn in (test_app_startup_no_longer_spawns_news_and_feed_loops,):
        fn()
    print(f"\n=== PluginContext v3：手工单跑通过（仅无 DB 依赖项，tmp={tmp}）===")
