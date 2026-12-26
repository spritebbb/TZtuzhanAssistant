# -*- coding: utf-8 -*-
"""Batch 4.1 回归：工具免确认尊重、事实删除联动共梗、红队/专注冲突消解与插件路由挂载顺序。"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

from fastapi import APIRouter
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.core import fact_lifecycle  # noqa: E402
from backend.core.current_user import current_user_id  # noqa: E402
from backend.core.userdb import db  # noqa: E402
from backend.foundation.events import UserResetRequested, event_bus  # noqa: E402
from backend.plugins import context as plugctx  # noqa: E402
from backend.plugins import loader  # noqa: E402
from backend.storage.db_gateway import gateway  # noqa: E402
from backend.tools.base import CATEGORY_WRITE, FunctionTool, ToolRegistry  # noqa: E402

UID = "u_batch4_gov"


async def _write_noop(x: str = "ok") -> str:
    return f"wrote:{x}"


def test_write_tool_respects_explicit_needs_confirm_false_and_defaults_true() -> None:
    t_exempt = FunctionTool(
        name="_probe_write_exempt",
        description="exempt write",
        func=_write_noop,
        category=CATEGORY_WRITE,
        needs_confirm=False,
    )
    t_default = FunctionTool(
        name="_probe_write_default",
        description="default write",
        func=_write_noop,
        category=CATEGORY_WRITE,
    )
    assert t_exempt.needs_confirm is False
    assert t_default.needs_confirm is True

    hook_calls: list[str] = []

    async def deny_hook(name: str, args: dict, spec, ctx: dict) -> str:
        hook_calls.append(name)
        return "deny"

    old_hook = ToolRegistry._confirm_hook
    ToolRegistry.register(t_exempt)
    ToolRegistry.register(t_default)
    ToolRegistry.set_confirm_hook(deny_hook)
    try:
        res_exempt = asyncio.run(ToolRegistry.execute("_probe_write_exempt", {"x": "1"}))
        assert res_exempt.ok is True and res_exempt.output == "wrote:1"
        assert res_exempt.confirmed == "auto"
        assert "_probe_write_exempt" not in hook_calls

        res_default = asyncio.run(ToolRegistry.execute("_probe_write_default", {"x": "2"}))
        assert res_default.ok is False
        assert res_default.confirmed == "deny"
        assert "_probe_write_default" in hook_calls
    finally:
        ToolRegistry.set_confirm_hook(old_hook)
        ToolRegistry._tools.pop("_probe_write_exempt", None)
        ToolRegistry._tools.pop("_probe_write_default", None)


def test_delete_fact_publishes_fact_mutated_and_prunes_shared_lore() -> None:
    loader._disabled_cache = None
    assert loader.load_plugin(ROOT / "plugins" / "shared_lore") == "shared_lore"
    try:
        svc = plugctx.PluginContext("probe_b4", None).service("shared_lore")
        svc.record_entry(UID, "agreement", "以后每周五看电影", "用户约定以后每周五看电影", "周五,电影")
        assert len(svc.list_entries(UID)) == 1

        db.ensure_user(UID)
        with gateway.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO facts (user_id, content, ts, confidence) VALUES (?, ?, ?, 1.0)",
                (UID, "用户约定以后每周五看电影", "2026-11-28T10:00:00"),
            )
            fact_id = int(cur.lastrowid)

        assert fact_lifecycle.delete_fact_everywhere(UID, fact_id) is True
        assert svc.list_entries(UID) == []
    finally:
        loader.unload_plugin("shared_lore")


def test_persona_cognition_suppresses_casual_contrarian_and_focus_cadence_and_clears_on_reset() -> None:
    loader._disabled_cache = None
    assert loader.load_plugin(ROOT / "plugins" / "cocreation_focus") == "cocreation_focus"
    assert loader.load_plugin(ROOT / "plugins" / "persona_cognition") == "persona_cognition"
    try:
        probe = plugctx.PluginContext("probe_b4_cog", None)
        focus_svc = probe.service("cocreation_focus")
        cog_providers = plugctx.plugin_context_providers("persona_cognition")
        cog_provider = cog_providers[0]

        import plugin_persona_cognition as cog_mod
        import plugin_cocreation_focus as focus_mod

        plugctx.validate_and_update_plugin_config(
            "persona_cognition",
            loader.get_plugin_config_schema("persona_cognition"),
            {"contrarian_mode": "always", "adaptive_cadence": True},
        )
        for text in ("嗯", "好的", "行", "可以", "嗯嗯", "对", "知道了", "就这样"):
            cog_mod._handle_turn(
                SimpleNamespace(user_id=UID, turn_id="t", text=text, reply="ok", mock=False)
            )

        casual_out = cog_provider.provide(UID, "晚安，睡了")
        assert isinstance(casual_out, str)
        assert "反讨好红队" not in casual_out
        assert "【节奏】" in casual_out

        proposal_out = cog_provider.provide(UID, "帮我看看这个方案有没有问题")
        assert isinstance(proposal_out, str)
        assert "反讨好红队" in proposal_out

        # 进入共创专注态后，persona_cognition 退让节奏提示由 cocreation_focus 接管
        focus_mod._handle_turn(
            SimpleNamespace(user_id=UID, turn_id="tf", text="进入专注一起写方案", reply="好", mock=False)
        )
        assert focus_svc.is_active(UID) is True
        while_focus = cog_provider.provide(UID, "帮我看看这个方案有没有问题")
        assert isinstance(while_focus, str)
        assert "反讨好红队" in while_focus
        assert "【节奏】" not in while_focus

        event_bus.publish(UserResetRequested(user_id=UID, scope="user"))
        assert focus_svc.is_active(UID) is False
        assert cog_mod._load_cadence(cog_mod._CTX, UID)["window"] == []
    finally:
        loader.unload_plugin("persona_cognition")
        loader.unload_plugin("cocreation_focus")


def test_plugin_routers_mounted_before_spa_catchall(monkeypatch) -> None:
    import backend.app as app_mod

    probe_router = APIRouter()

    @probe_router.get("/api/probe-plugin-route")
    def _probe_endpoint():
        return {"ok": True, "source": "plugin"}

    ctx = plugctx.PluginContext("probe_router_plugin", None)
    ctx.include_router(probe_router)

    # 不触发真实目录扫描与长驻后台循环，仅验证 startup 挂载顺序
    monkeypatch.setattr("backend.plugins.load_all_plugins", lambda: ["probe_router_plugin"])

    async def _noop_coro(*_a, **_kw):
        return None

    async def _noop_watch():
        return None

    monkeypatch.setattr("backend.plugins.watch_plugins", _noop_watch)
    monkeypatch.setattr(app_mod, "maintenance_loop", _noop_watch)
    monkeypatch.setattr(app_mod, "checkpoint_all", lambda: None)

    app = app_mod.create_app()
    if not any(getattr(r, "name", None) == "frontend" for r in app.router.routes):
        @app.get("/{full_path:path}", name="frontend")
        def _spa_fallback(full_path: str):
            return {"spa": full_path}

    try:
        with TestClient(app) as client:
            resp = client.get("/api/probe-plugin-route")
            assert resp.status_code == 200, resp.text
            assert resp.json() == {"ok": True, "source": "plugin"}
            route_names = [getattr(r, "name", None) for r in app.router.routes]
            assert route_names[-1] == "frontend"
    finally:
        plugctx.cleanup_plugin("probe_router_plugin")
