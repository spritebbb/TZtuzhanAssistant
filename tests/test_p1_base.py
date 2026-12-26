# -*- coding: utf-8 -*-
"""P1 基础改动验证：工具注册/类别/压缩/确认钩子。

``run_command`` / ``run_python`` 已在目录包化时合并成统一的 ``run``
（plugins/workspace），所以这里验证的是 ``run`` 的类别与确认语义——它们必须
逐字保持：category="run" / danger_level="high" / needs_confirm=True。
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.tools.base import ToolRegistry, compress_text
from tests._helpers import load_all_tools


async def main() -> None:
    load_all_tools()
    tools = ToolRegistry.list()
    print("tools:", len(tools))
    rc = ToolRegistry.get("run")
    assert rc is not None, "run 工具应已注册（plugins/workspace）"
    assert rc.category == "run", rc.category
    assert rc.danger_level == "high", rc.danger_level
    assert rc.needs_confirm is True, rc.needs_confirm
    print("run category/danger/confirm:", rc.category, rc.danger_level, rc.needs_confirm)
    print("compress:", compress_text("a" * 100, 20))

    # 确认钩子：deny 场景
    async def deny_hook(name, args, spec, ctx):
        return "deny"

    ToolRegistry.set_confirm_hook(deny_hook)
    r = await ToolRegistry.execute("run", {"mode": "shell", "command": "echo hi"})
    print("deny -> ok:", r.ok, "confirmed:", r.confirmed, "error:", r.error)
    assert r.ok is False and r.confirmed == "deny"

    # 确认钩子：allow 场景
    async def allow_hook(name, args, spec, ctx):
        return "allow"

    ToolRegistry.set_confirm_hook(allow_hook)
    r = await ToolRegistry.execute("run", {"mode": "shell", "command": "echo hi"})
    print("allow -> ok:", r.ok, "confirmed:", r.confirmed, "output:", r.output.strip())
    assert r.ok is True and r.confirmed == "allow"
    assert "hi" in r.output

    ToolRegistry.set_confirm_hook(None)


async def test_main() -> None:
    """原生入口：验证工具注册、类别、压缩与确认钩子的 P1 基础改动。"""
    await main()


if __name__ == "__main__":
    asyncio.run(main())
