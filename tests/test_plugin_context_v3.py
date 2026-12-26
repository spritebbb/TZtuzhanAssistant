# -*- coding: utf-8 -*-
"""Phase 1 Slice 1.4 回归：PluginContext v3 能力面 + 5 个功能插件 + 能力透出。

覆盖七件事（每条都是 Slice 1.4 的验收点，不是「顺手加的」断言）：

1. ``ctx.storage`` 是**按插件名前缀隔离**的私有 kv，底层就是 kv_store（零新表）；
2. ``ctx.on_event`` 订阅在 ``cleanup_plugin`` 后自动退订（不留幽灵订阅）；
3. ``ctx.register_context_provider`` 登记的 provider 随插件卸载一起摘除；
4. ``ctx.include_router`` 登记的 APIRouter 同上；非 APIRouter 直接 TypeError；
5. 出厂默认禁用含 ``tavern_bridge`` / ``world_feeds``，``world_feeds`` 在没有
   事件循环时只跳过定时任务注册、不抛错；
6. ``/api/meta`` 与 ``/api/plugins`` 的 ``ui_capabilities`` 跟着插件启停**动态**变；
7. ``backend/app.py`` 不再自己拉起事件感/兴趣源后台循环（生命周期已归插件）。

独立可跑：``python tests/test_plugin_context_v3.py``；也由 pytest 原生收集。
不依赖真实 LLM/网络（world_feeds 的 tick 在无用户时零动作）。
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
_SANDBOX_PLUGINS = ("v3_events", "v3_provider", "v3_router")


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


# =================== 5) 默认禁用 / 无循环时优雅跳过 ===================


def test_tavern_bridge_and_world_feeds_disabled_by_default(isolated_data_dir) -> None:
    """出厂默认禁用三个插件；两个新插件连能力都不该点亮。"""
    _reset_loader_state()
    assert loader.DEFAULT_DISABLED_PLUGINS == frozenset(
        {"system", "tavern_bridge", "world_feeds"})
    assert not loader._STATE_FILE.exists(), f"全新数据目录不该有状态文件: {loader._STATE_FILE}"

    loaded = loader.load_all_plugins()
    assert "tavern_bridge" not in loaded, f"tavern_bridge 应默认禁用: {loaded}"
    assert "world_feeds" not in loaded, f"world_feeds 应默认禁用: {loaded}"
    for name in ("companion_atelier", "corner_keepsakes", "desktop_sensory_voice"):
        assert name in loaded, f"默认启用插件应加载成功: {name} / {loader.plugin_states().get(name)}"
        assert loader.is_plugin_enabled(name)

    assert loader.is_plugin_enabled("tavern_bridge") is False
    assert loader.is_plugin_enabled("world_feeds") is False
    assert loader.has_capability("tavern") is False
    assert loader.has_capability("news_digest") is False
    assert loader.has_capability("companion_atelier") is True
    assert loader.has_capability("") is False and loader.has_capability(None) is False
    print("[OK] 默认禁用 tavern_bridge/world_feeds；能力面未点亮")


def test_world_feeds_skips_scheduling_without_running_loop(isolated_data_dir) -> None:
    """同步上下文（无事件循环）加载：只跳过调度，不抛错，路由照常登记。"""
    _reset_loader_state()
    # xdist 同一 worker 里，前一个用例可能留下没被取消的定时任务（异步用例在
    # 上一个事件循环里注册的）。先按插件名清干净，否则下面的
    # ``_SCHED_TASKS`` 断言会读到「别人的」任务而假失败。
    plugctx.cleanup_plugin("world_feeds")
    assert loader.set_disabled("world_feeds", False), "先摘掉禁用标记才能加载"
    name = loader.load_plugin(loader.PLUGINS_DIR / "world_feeds.py")
    assert name == "world_feeds", f"world_feeds 应加载成功: {loader.plugin_states().get('world_feeds')}"

    assert plugctx._SCHED_TASKS.get("world_feeds", []) == [], \
        "没有事件循环时不该注册定时任务"
    assert loader.plugin_states()["world_feeds"]["tasks"] == []
    assert plugctx.dispatch_route("world_feeds", "GET", "/status") is not None, \
        "状态路由不受事件循环影响，应照常登记"
    assert loader.has_capability("world_feeds") is True

    loader.unload_plugin("world_feeds")
    print("[OK] world_feeds：无事件循环时优雅跳过调度")


async def test_world_feeds_schedules_inside_running_loop(isolated_data_dir) -> None:
    """异步上下文加载：两个每小时 tick 都注册，卸载时一起取消。"""
    _reset_loader_state()
    assert loader.set_disabled("world_feeds", False)
    name = loader.load_plugin(loader.PLUGINS_DIR / "world_feeds.py")
    assert name == "world_feeds", f"world_feeds 应加载成功: {loader.plugin_states().get('world_feeds')}"

    task_names = [tn for tn, _ in plugctx._SCHED_TASKS.get("world_feeds", [])]
    assert "world-feeds-news" in task_names, task_names
    assert "world-feeds-interest" in task_names, task_names
    assert sorted(loader.plugin_states()["world_feeds"]["tasks"]) == [
        "world-feeds-interest", "world-feeds-news"]

    loader.unload_plugin("world_feeds")
    assert plugctx._SCHED_TASKS.get("world_feeds", []) == [], "卸载应取消两个 tick"
    print("[OK] world_feeds：有事件循环时注册两个每小时 tick，卸载即取消")


# ================ 6) /api/meta 与 /api/plugins 的能力面 ================


def test_api_exposes_ui_capabilities_dynamically(isolated_data_dir) -> None:
    """能力面跟着插件启停变：禁用插件的能力不出现，启用后立刻出现、禁用又消失。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backend.api import meta as meta_api
    from backend.api import plugins as plugins_api

    _reset_loader_state()
    loaded = loader.load_all_plugins()
    assert "companion_atelier" in loaded, f"companion_atelier 应加载: {loaded}"

    app = FastAPI()
    app.include_router(meta_api.router)
    app.include_router(plugins_api.router)
    with TestClient(app) as client:
        caps = client.get("/api/meta").json()["ui_capabilities"]
        assert isinstance(caps, list) and caps, f"/api/meta 应带 ui_capabilities: {caps}"
        assert caps == sorted(set(caps)), f"能力清单应去重且有序: {caps}"
        assert {"companion_atelier", "corner_keepsakes", "desktop_sensory_voice"} <= set(caps)
        assert {"cowriting", "colists", "reading_map", "artifacts", "local_tts"} <= set(caps)
        # 默认禁用的两个插件不得贡献能力
        assert "tavern" not in caps and "tavern_bridge" not in caps
        assert "world_feeds" not in caps and "news_digest" not in caps

        # /api/plugins 同口径：顶层清单一致 + 每个插件带自己的声明
        data = client.get("/api/plugins").json()
        assert data["ui_capabilities"] == caps, "两个端点的能力清单必须同源"
        per_plugin = {p["name"]: p["ui_capabilities"] for p in data["plugins"]}
        assert per_plugin["companion_atelier"] == [
            "colists", "companion_atelier", "cowriting", "observations", "reading_map"]
        assert per_plugin["corner_keepsakes"] == [
            "artifacts", "corner_keepsakes", "future_letters", "relationship_snapshots"]
        assert per_plugin["desktop_sensory_voice"] == [
            "desktop_awareness", "desktop_sensory_voice", "local_tts"]
        assert not (per_plugin.get("tavern_bridge") or []), "禁用插件不该声明点亮的入口"
        assert not (per_plugin.get("world_feeds") or [])

        # 启用 tavern_bridge → 能力立刻出现
        assert loader.enable_plugin("tavern_bridge"), \
            f"tavern_bridge 应可显式启用: {loader.plugin_states().get('tavern_bridge')}"
        caps_enabled = client.get("/api/meta").json()["ui_capabilities"]
        assert {"tavern_bridge", "tavern"} <= set(caps_enabled)
        assert loader.has_capability("tavern") is True

        # 再禁用 → 能力立刻消失，回到启用前的清单
        assert loader.set_disabled("tavern_bridge", True)
        caps_disabled = client.get("/api/meta").json()["ui_capabilities"]
        assert "tavern" not in caps_disabled and "tavern_bridge" not in caps_disabled
        assert caps_disabled == caps, f"禁用后应回到启用前清单: {caps_disabled} vs {caps}"
    print("[OK] /api/meta + /api/plugins：ui_capabilities 随插件启停动态变化")


# ============ 7) app.py 不再硬编码事件感/兴趣源后台循环 ============


def test_app_startup_no_longer_spawns_news_and_feed_loops() -> None:
    """两个常驻循环已移交 world_feeds 插件：app.py 里不该再有它们的调用。"""
    source = (ROOT / "backend" / "app.py").read_text(encoding="utf-8")
    assert "news_loop" not in source, "app.py 不该再直接引用事件感循环"
    assert "feed_loop" not in source, "app.py 不该再引用兴趣源循环"

    # 循环本身没被删——能力是「搬进插件」，不是「删掉功能」
    from backend.core.interest_feed import feed_loop
    from backend.core.news_digest import news_loop

    assert callable(news_loop) and callable(feed_loop)

    # 插件侧确实持有这两个 tick
    plugin_source = (ROOT / "plugins" / "world_feeds.py").read_text(encoding="utf-8")
    assert "news_tick" in plugin_source and "interest_tick" in plugin_source
    assert "ctx.schedule" in plugin_source
    print("[OK] app.py 已移除硬编码循环；world_feeds 插件接管")


if __name__ == "__main__":  # pragma: no cover - 手工单跑入口
    import tempfile

    tmp = Path(tempfile.mkdtemp(prefix="tz_v3_"))
    for fn in (test_app_startup_no_longer_spawns_news_and_feed_loops,):
        fn()
    print(f"\n=== PluginContext v3：手工单跑通过（仅无 DB 依赖项，tmp={tmp}）===")
