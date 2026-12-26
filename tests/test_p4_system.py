# -*- coding: utf-8 -*-
"""P4 本机操控验证：安全黑名单、沙箱、工具执行、白名单路径。"""
import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.plugins import loader
from backend.tools.base import ToolRegistry
from backend.tools.builtin.register_all import register_all
from backend.tools.safety import check_command, check_path, allowed_roots


@pytest.fixture(autouse=True)
def _ensure_tools(isolated_data_dir) -> None:
    """每个 test_* 用例都装载内置 + 全部插件工具。

    Slice 0.2 审查驳回 #3：工具装载原先只在 ``main()`` 里做，pytest 直接收集
    用例时 ``ToolRegistry`` 是空的（``run_python`` / ``system_info`` /
    ``screenshot`` 全部 not found）；xdist 下每个 worker 是独立进程，也不能
    指望别的用例先装好。故改成逐个用例的 autouse 夹具，且依赖
    ``isolated_data_dir``——先把数据目录搬到本用例的 tmp_path，再在它上面装载。

    Phase 0 Slice 0.3：system 插件出厂默认禁用（本机操控是可选能力面），本文件
    测的就是它的工具，故先 ``enable_plugin("system")`` 再全量装载。启用会写
    ``plugins.json``——落点是本用例的 tmp_path，不碰真实 data/。
    """
    register_all()
    assert loader.enable_plugin("system"), "system 插件应能被显式启用"
    loader.load_all_plugins()


async def test_safety_blacklist() -> None:
    """危险命令黑名单：直接拒绝，不弹确认。"""
    cases = [
        "format c:",
        "shutdown /s",
        "rd /s /q C:\\Windows",
        "rm -rf /",
        "taskkill /f /im explorer.exe",
        "powershell -enc ABC",
        "dir"  # 正常命令放行
    ]
    for cmd in cases:
        ok, err = check_command(cmd)
        if cmd == "dir":
            assert ok, f"dir 应放行: {err}"
        else:
            assert not ok, f"{cmd} 应被拒绝"
    print("[OK] 危险命令黑名单：6 条危险命令被拒，dir 放行")


async def test_python_sandbox() -> None:
    """run(python) 沙箱：拒绝危险模块。"""
    r = await ToolRegistry.execute("run", {"mode": "python", "code": "import os\nprint('x')"})
    assert r.ok is False or "不允许" in (r.error or r.output), f"应拒绝 os 模块: {r}"
    # 正常代码
    r2 = await ToolRegistry.execute("run", {"mode": "python", "code": "print(1+1)"})
    assert "2" in r2.output, f"应输出 2: {r2.output}"
    print("[OK] Python 沙箱：拒绝 os，正常执行 1+1=2")


async def test_system_info() -> None:
    r = await ToolRegistry.execute("system_info", {})
    assert "系统" in r.output
    print("[OK] system_info 返回:", r.output.splitlines()[0])


async def test_screenshot() -> None:
    r = await ToolRegistry.execute("screenshot", {})
    if r.ok:
        assert r.output.startswith("screenshots/"), r.output
        print("[OK] 截图保存:", r.output)
    else:
        # 无交互桌面的 CI/服务进程无法抓屏是预期的环境限制；验证工具返回
        # 显式、安全的失败而不是抛出未处理异常。桌面环境仍走上方成功断言。
        assert r.error, "无桌面时截图工具应给出明确失败原因"
        print("[SKIP] 当前运行环境无可抓取桌面:", r.error)


async def test_path_whitelist() -> None:
    roots = allowed_roots()
    print("   允许根目录:", [str(r) for r in roots])
    # 项目内路径应允许
    ok, err = check_path(str(Path(__file__).resolve()))
    assert ok, f"项目内路径应允许: {err}"
    # 系统目录应拒绝
    ok2, err2 = check_path("C:\\Windows\\System32")
    assert not ok2, "系统目录应被拒绝"
    print("[OK] 路径白名单：项目内允许，系统目录拒绝")


async def main() -> None:
    from tests._helpers import load_all_tools

    load_all_tools()
    await test_safety_blacklist()
    await test_python_sandbox()
    await test_system_info()
    await test_screenshot()
    await test_path_whitelist()
    print("\n=== P4 本机操控: 5 项全部通过 ===")


if __name__ == "__main__":
    asyncio.run(main())
