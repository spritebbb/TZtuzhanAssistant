# -*- coding: utf-8 -*-
"""核心工具集成测试（真实文件/命令操作，非 mock）。

覆盖：``plugins/workspace/`` 目录包里的全部 7 个工具——read_file / write_file /
edit / list_dir / glob / grep / run（shell 与 python 双模式）。
测试在项目临时目录中进行，运行后自动清理。

v2：工具已插件化——通过插件系统加载后直接取包内实现函数。目录包化之后
（file_ops / file_edit / file_search / code_exec → 一个 ``plugins/workspace/``），
插件名从四个变成一个：``loader.resolve_plugin_source("workspace")`` 解析目录包，
``import plugin_workspace`` 拿到的模块上 re-export 了全部工具函数。
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import asyncio
import importlib

from backend.plugins import loader
from backend.tools.builtin.register_all import register_all


def _plugin(name: str):
    """解析插件来源（目录包或单文件）、加载并返回模块 ``plugin_<name>``。"""
    register_all()
    source = loader.resolve_plugin_source(name)
    if source is None:
        raise RuntimeError(f"插件来源不存在: {name}")
    if loader.load_plugin(source) is None:
        raise RuntimeError(f"插件加载失败: {name} -> {loader.plugin_states().get(name)}")
    return importlib.import_module(f"plugin_{name}")


_workspace = _plugin("workspace")

write_file = _workspace.write_file
read_file = _workspace.read_file
list_dir = _workspace.list_dir
edit_file = _workspace.edit
grep_text = _workspace.grep
search_files = _workspace.glob
run_tool = _workspace.run

from backend.tools.safety import check_command, check_cwd

_TEST_WORKSPACE = Path(__file__).resolve().parents[1] / ".tmp"
_TEST_WORKSPACE.mkdir(exist_ok=True)
_TEST_DIRECTORY = tempfile.TemporaryDirectory(prefix="tools-integration-", dir=_TEST_WORKSPACE)


def _ensure_temp() -> Path:
    # 工具只允许工作区内路径；数据隔离目录可能位于系统 TEMP，不能复用。
    p = Path(_TEST_DIRECTORY.name)
    p.mkdir(parents=True, exist_ok=True)
    return p


async def test_file_ops():
    """文件读写 / 列表操作（真实目录）。"""
    tmp = _ensure_temp()
    f = tmp / "hello.txt"

    # 写
    r = await write_file(path=str(f), content="Hello World\n第二行\n第三行")
    assert "已写入" in r, f"写文件返回异常: {r}"
    assert f.exists()

    # 读（全文）
    r = await read_file(str(f))
    assert "Hello World" in r
    assert "第二行" in r

    # 读（行号分页：1 起、闭区间）
    r = await read_file(str(f), start_line=2, end_line=3)
    assert "第二行" in r and "第三行" in r, f"分页读取异常: {r}"
    assert "Hello World" not in r, f"第 1 行不该出现在 2-3 行分页里: {r}"
    assert "共 3 行" in r, f"分页结果应附总行数: {r}"

    # 路径安全：拒绝越界
    bad = "C:\\Windows\\System32\\test.txt"
    r = await write_file(path=bad, content="x")
    assert "不允许" in r, f"越界写入应拒绝: {r}"

    # 列表
    r = await list_dir(str(tmp))
    assert "hello.txt" in r

    # 清理
    f.unlink(missing_ok=True)
    print("[OK] 文件读写/分页/列表/越界拦截")


async def test_file_edit():
    """文件编辑（替换 / 行级操作）。"""
    tmp = _ensure_temp()
    f = tmp / "edit.txt"
    f.write_text("第一行\n第二行\n第三行", encoding="utf-8")

    # 替换
    r = await edit_file(path=str(f), old_string="第二行", new_string="替换行")
    assert "成功" in r or "已" in r, f"编辑返回异常: {r}"
    assert "替换行" in f.read_text(encoding="utf-8")

    # 行级调整
    r = await edit_file(path=str(f), old_string="第一行", new_string="开头行")
    assert "成功" in r or "已" in r
    content = f.read_text(encoding="utf-8")
    assert content.startswith("开头行"), f"编辑后内容异常: {content}"

    f.unlink(missing_ok=True)
    print("[OK] 文件编辑（替换/行级）")


async def test_file_search():
    """文件搜索 / 文本 grep。"""
    tmp = _ensure_temp()
    # 创建多个搜索文件
    (tmp / "alpha.txt").write_text("apple banana cherry", encoding="utf-8")
    (tmp / "beta.txt").write_text("banana durian", encoding="utf-8")
    (tmp / "gamma.txt").write_text("cherry elderberry", encoding="utf-8")

    # grep_text: 搜索关键词（限定在临时目录）
    r = await grep_text(pattern="banana", path=str(tmp))
    assert "alpha.txt" in r, f"grep 未找到 alpha.txt: {r}"
    assert "beta.txt" in r
    assert "gamma.txt" not in r, "gamma 不应包含 banana"

    # search_files: 按通配符
    r = await search_files(pattern="*.txt", path=str(tmp))
    assert "alpha.txt" in r
    assert "gamma.txt" in r

    # 清理
    for p in tmp.glob("*.txt"):
        p.unlink(missing_ok=True)
    print("[OK] 文件搜索（grep/通配符）")


async def test_run_shell():
    """run 的 shell 模式 + 安全拦截。"""
    # 安全命令（Windows: echo 是 cmd 内建，工具内部走 cmd /c）
    r = await run_tool(mode="shell", command="echo hello from tuzhan")
    assert "hello from tuzhan" in r, f"命令执行失败: {r}"

    # 普通命令（不带 mode 时自动推断为 shell）
    r = await run_tool(command="echo auto inferred shell")
    assert "auto inferred shell" in r, f"自动推断 shell 失败: {r}"

    # CWD 安全检测
    ok, err = check_cwd("D:\\Windows\\System32")
    assert ok is False, f"CWD 检测应拒绝系统目录: {err}"
    assert "不允许" in err or "不" in err, f"CWD 拒绝理由异常: {err}"

    # 拦截格式化命令
    ok, err = check_command("format c: /q")
    assert ok is False, "format c: 应被拦截"
    ok, err = check_command("shutdown /s /t 0")
    assert ok is False, "shutdown 应被拦截"
    ok, err = check_command("dir")
    assert ok is True, "dir 不应被拦截"

    # 经工具走一遍黑名单（不是只测 safety 函数）
    r = await run_tool(mode="shell", command="format c: /q")
    assert "拒绝" in r, f"危险命令应被工具拒绝: {r}"

    print("[OK] run(shell) + 安全拦截")


async def test_run_python():
    """run 的 python 模式（表达式 / 变量 / 空输入 / 危险模块）。"""
    # 简单表达式（代码执行捕获 stdout，需要用 print 输出）
    r = await run_tool(mode="python", code="print(2 + 3 * 4)")
    assert "14" in r, f"代码执行失败: {r}"

    # 变量
    r = await run_tool(mode="python", code="x = 10; y = 20; print(x + y)")
    assert "30" in r

    # 不带 mode：只给 code → 自动推断为 python
    r = await run_tool(code="print('inferred python')")
    assert "inferred python" in r, f"自动推断 python 失败: {r}"

    # 空输入
    r = await run_tool(mode="python", code="")
    assert "缺少" in r or "no" in r.lower() or not r

    # 危险模块拒绝（AST 静态扫描）
    r = await run_tool(mode="python", code="import os\nprint('x')")
    assert "不允许" in r, f"应拒绝 os 模块: {r}"

    print("[OK] run(python)（表达式/变量/空输入/危险模块）")


async def main():
    await test_file_ops()
    await test_file_edit()
    await test_file_search()
    await test_run_shell()
    await test_run_python()
    print("\n=== 工作区插件集成测试: 5 项全部通过 ===")


if __name__ == "__main__":
    asyncio.run(main())
