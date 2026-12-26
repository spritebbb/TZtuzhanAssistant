# -*- coding: utf-8 -*-
"""P5 验证：MCP 元数据 / remote 路由。

v3（2026-09-30）：codex_run / dsh_run 外部 Agent 桥已按用户拍板删除
（external 插件整体移除），本文件只保留 MCP 元数据与 remote 路由验证。
"""
import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.plugins import loader
from backend.tools.base import ToolRegistry
from backend.tools.builtin.register_all import register_all


def _load_all_tools() -> None:
    """memory 内置 + 全部插件加载（与后端 startup 行为一致，另启用默认禁用者）。

    Phase 0 Slice 0.3：system 插件出厂默认禁用；本文件的工具数断言（≥32）与
    agent_run 元数据检查都按「全量工具」口径，故显式启用后再装。
    """
    register_all()
    assert loader.enable_plugin("system"), "system 插件应能被显式启用"
    loaded = loader.load_all_plugins()
    assert "subagent" in loaded, f"subagent 插件应加载成功: {loader.plugin_states().get('subagent')}"


@pytest.fixture(autouse=True)
def _ensure_tools(isolated_data_dir) -> None:
    """每个 test_* 用例前按后端 startup 行为装载全部工具。

    Slice 0.2 审查驳回 #3：``_load_all_tools()`` 原先只在 ``main()`` 里调用，
    pytest 收集时注册表是空的，``test_mcp_metadata`` 的工具数断言（≥32）必红；
    xdist 各 worker 独立进程，只能每用例自己装。依赖 ``isolated_data_dir``
    保证先切到本用例的 tmp_path 数据目录再装载。
    """
    _load_all_tools()


async def test_mcp_metadata() -> None:
    """MCP /tools 返回完整安全元数据。"""
    tools = ToolRegistry.list()
    assert len(tools) >= 32, f"工具数应≥32: {len(tools)}"
    has_meta = all(
        hasattr(t, "category") and hasattr(t, "danger_level")
        and hasattr(t, "needs_confirm") and hasattr(t, "max_output_chars")
        for t in tools
    )
    assert has_meta, "所有工具应有完整元数据"
    # 外部类工具的代表换成 subagent 插件的 agent_run（external 桥已删）
    agent = next(t for t in tools if t.name == "agent_run")
    assert agent.category == "external" and agent.needs_confirm
    assert not any(t.name in ("codex_run", "dsh_run") for t in tools), \
        "外部桥工具应已从注册表消失"
    print(f"[OK] MCP 元数据：{len(tools)} 工具，agent_run 为 external+confirm，桥工具已移除")


async def test_remote_api() -> None:
    """/api/remote/task 按需注册：未配 token 不挂载（404），路由模块本身存在。"""
    from backend.api import remote
    from backend.core.config import config as _cfg
    assert remote.router is not None
    paths = {getattr(r, "path", "") for r in _app_routes()}
    if _cfg.agent_remote_token:
        assert "/api/remote/task" in paths, "配了 token 应挂载 /api/remote/task"
        print("[OK] /api/remote/task 已挂载（token 已配置）")
    else:
        assert "/api/remote/task" not in paths, \
            "未配 AGENT_REMOTE_TOKEN 时不应挂载 /api/remote/*（按需注册）"
        print("[OK] /api/remote/task 未挂载（未配 token，按需注册）")


def _app_routes() -> list:
    """惰性构建 app 拿路由表（隔离数据目录避免碰真机锁定态）。"""
    import os
    import tempfile

    os.environ.setdefault("TZTUZHAN_DATA_DIR", tempfile.mkdtemp(prefix="tz_p5_routes_"))
    from backend.app import app
    return list(app.routes)


async def main() -> None:
    _load_all_tools()
    await test_mcp_metadata()
    await test_remote_api()
    print("\n=== P5（MCP 元数据/remote）: 2 项全部通过 ===")


if __name__ == "__main__":
    asyncio.run(main())
