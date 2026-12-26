# -*- coding: utf-8 -*-
"""P6 端到端 smoke test：启动 FastAPI 应用，验证关键路由真实可响应。"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from backend.app import app


def main() -> None:
    # Phase 0 Slice 0.3：system 插件（本机操控）出厂默认禁用，本 smoke 按
    # 「全量能力面」口径验证（工具数 ≥26、/mcp/call system_info），故启动前
    # 显式启用。启用写的是本用例隔离数据目录里的 plugins.json，不碰真实 data/。
    from backend.plugins import loader

    assert loader.enable_plugin("system"), \
        f"system 插件应能被启用: {loader.plugin_states().get('system')}"

    client = TestClient(app)
    # 触发 startup（register_all + confirm hook 注册）
    with client:
        # 1) health
        r = client.get("/api/health")
        assert r.status_code == 200, f"health: {r.status_code}"
        print(f"[OK] /api/health: {r.json()}")

        # 2) meta 含完整工具清单
        r = client.get("/api/meta")
        d = r.json()
        assert d["ok"] and "tool_list" in d, "meta 应含 tool_list"
        n = len(d["tool_list"])
        # Prune-1（2026-10 极简地基）：删掉 6 个插件（tavern_bridge / world_feeds /
        # companion_atelier / corner_keepsakes / currency / watch）后实测 32 个工具，
        # 下限按实测值往下留一格——低于它就是「插件整片没加载上」。
        # 目录包化（dsh 范式）：6 个 todo_* 收成 todo_write/todo_read（-4）、
        # run_command + run_python 合并成 run（-1），实测 28 → 下限同步下调到 26。
        assert n >= 26, f"工具数应≥26: {n}"
        # Phase 1 Slice 1.4：界面能力面随插件透出；Prune-1 + Prune-Voice 后只剩桌面感知
        # 这一组能力面（companion_atelier / corner_keepsakes 两个插件已删）。
        caps = d.get("ui_capabilities")
        assert isinstance(caps, list) and caps, f"meta 应带 ui_capabilities: {caps}"
        assert {"desktop_awareness", "desktop_sensory_voice"} <= set(caps), \
            f"保留插件的能力应已点亮: {caps}"
        print(f"[OK] /api/meta: {n} 个工具元数据 + {len(caps)} 项界面能力")

        # 3) MCP /mcp/tools 含安全元数据（external 桥已删，代表换 agent_run）
        r = client.get("/mcp/tools")
        d = r.json()
        tools = d["result"]["tools"]
        agent = next((t for t in tools if t["name"] == "agent_run"), None)
        assert agent and agent["needsConfirm"] is True
        assert not any(t["name"] in ("codex_run", "dsh_run") for t in tools)
        print(f"[OK] /mcp/tools: {len(tools)} 个工具，含完整安全元数据")

        # 4) MCP 调用只读工具（system_info）
        r = client.post("/mcp/call", json={"name": "system_info", "arguments": {}})
        d = r.json()
        assert not d["result"]["isError"], f"system_info 应成功: {d}"
        print(f"[OK] /mcp/call system_info: {d['result']['content'][0]['text'][:40]!r}")

        # 5) 会话路由（单一会话模式：读取固定会话 'current'）
        r = client.get("/api/sessions/current")
        assert r.status_code == 200, f"/api/sessions/current: {r.status_code}"
        print(f"[OK] /api/sessions/current: {r.status_code}")

        # 6) 确认接口（无 request_id 应 400）
        r = client.post("/api/confirm", data={})
        assert r.status_code == 400
        r2 = client.get("/api/confirm/pending")
        assert r2.json()["ok"]
        print("[OK] /api/confirm 路由 + pending 计数")

        # 7) 远程任务路由按需注册：未配 AGENT_REMOTE_TOKEN → 404（不挂载）；
        #    配了 token → 空 task 应 400（参数校验）
        from backend.core.config import config as _cfg
        r = client.post("/api/remote/task", data={})
        if _cfg.agent_remote_token:
            assert r.status_code == 400
            print("[OK] /api/remote/task 路由（token 已配置）")
        else:
            # 未挂载时 POST 落到前端静态 catch-all → 405；两者都算「端点不存在」
            assert r.status_code in (404, 405), \
                f"未配 token 时 /api/remote/* 应按需不注册(404/405)，实得 {r.status_code}"
            print("[OK] /api/remote/task 未挂载（按需注册，未配 token）")

    print("\n=== P6 端到端 smoke: 7 项全部通过 ===")


def test_main() -> None:
    """原生入口：启动应用 + 7 条关键路由端到端 smoke 一次跑完。"""
    main()


if __name__ == "__main__":
    main()
