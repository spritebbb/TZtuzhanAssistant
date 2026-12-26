# -*- coding: utf-8 -*-
"""``plugins/workspace/`` 目录包回归：7 个工具 + 安全闸门 + 自描述配置。

覆盖六组验收点（对应实现清单，不是顺手加的断言）：

1. **目录包加载/卸载**：``resolve_plugin_source("workspace")`` 解析成 package，
   入口是 ``plugin.py``；加载后工具齐、卸载后工具与模块缓存一起消失；
2. **owner 统一**：7 个工具的 owner 全是 ``workspace``（不再是 file_ops /
   file_edit / file_search / code_exec 四个名字）；
3. **read_file**：全文读取、1 起闭区间行号分页（带总行数）、二进制/非 UTF-8
   文件给出「无法按文本读取」而不是提示调用不存在的工具；
4. **write_file / edit / list_dir / glob / grep**：白名单越界一律拒绝、edit 的
   歧义保护、目录名带 ``/`` 后缀、grep 跳隐藏目录、搜索上限随配置变化；
5. **run 双模式**：shell/python 各自可跑、mode 自动推断与字段归一回退、
   ``enable_exec=False`` 整类拦截、AST 反射逃逸拒绝、危险命令拒绝、
   ``cwd`` 越界拒绝；
6. **``/api/plugins/workspace/config``**：GET 返回 6 项声明；PUT 非法值 400 且
   不落盘；PUT 合法值后工具行为立刻跟着变（不重载插件）。

全部用 ``sandbox`` / ``isolated_data_dir`` 隔离，不碰真实 ``plugins/`` 数据与
``data/``。命令执行只用 ``echo`` 这类无副作用命令。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.plugins import loader  # noqa: E402
from backend.tools.base import ToolRegistry  # noqa: E402

PLUGIN = "workspace"
TOOLS = {"read_file", "write_file", "edit", "list_dir", "glob", "grep", "run"}
CONFIG_KEYS = ["enable_exec", "command_timeout", "python_timeout",
               "max_output_chars", "max_read_chars", "max_search_results"]


# ==========================================================================
# 夹具
# ==========================================================================


@pytest.fixture()
def workspace(isolated_data_dir):
    """加载 plugins/workspace/ 并返回插件模块；收尾卸载（工具与模块缓存一并清）。"""
    source = loader.resolve_plugin_source(PLUGIN)
    assert source is not None, "plugins/workspace/ 应能被发现"
    assert loader.load_plugin(source) == PLUGIN, loader.plugin_states().get(PLUGIN)
    module = sys.modules[f"plugin_{PLUGIN}"]
    try:
        yield module
    finally:
        loader.unload_plugin(PLUGIN)


@pytest.fixture()
def sandbox():
    """项目内的一次性沙箱目录。

    为什么不用 ``tmp_path``：工具按 ``safety.check_path`` 只允许操作项目根与
    ``workspace/``，系统 TEMP 下的路径一律被拒——用 tmp_path 测出来的是
    「白名单生效」，不是「工具本身对不对」。目录建在 ``.tmp/`` 下，收尾自动删。
    """
    base = ROOT / ".tmp"
    base.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ws-plugin-", dir=base) as created:
        yield Path(created)


@pytest.fixture()
def client():
    """最小 app（只挂插件管理路由），不触发主应用 startup。"""
    from backend.api import plugins as plugins_api

    app = FastAPI()
    app.include_router(plugins_api.router)
    return TestClient(app)


def _put_config(client: TestClient, values: dict):
    return client.put(f"/api/plugins/{PLUGIN}/config", json={"values": values})


# ==========================================================================
# 1) 目录包加载 / 卸载
# ==========================================================================


def test_package_source_and_unload(workspace) -> None:
    """目录包来源正确，加载后 7 个工具在、卸载后连同模块缓存一起消失。"""
    source = loader.resolve_plugin_source(PLUGIN)
    assert source is not None and source.kind == "package"
    assert source.root.name == PLUGIN
    assert source.entry.name == "plugin.py"
    assert source.manifest is not None and source.manifest.name == "manifest.json"

    state = loader.plugin_states()[PLUGIN]
    assert state["kind"] == "package"
    assert state["loaded"] and not state["disabled"]
    assert state["display_name"] == "工作区工程与执行"
    assert set(state["tools"]) == TOOLS, state["tools"]
    assert [item["key"] for item in state["config_schema"]] == CONFIG_KEYS

    for name in TOOLS:
        assert ToolRegistry.get(name) is not None, f"{name} 应已注册"

    assert loader.unload_plugin(PLUGIN) is True
    for name in TOOLS:
        assert ToolRegistry.get(name) is None, f"{name} 应随卸载移除"
    assert f"plugin_{PLUGIN}" not in sys.modules
    assert f"plugin_{PLUGIN}._files" not in sys.modules, "包内子模块缓存也要清"
    assert f"plugin_{PLUGIN}._exec" not in sys.modules


def test_owner_unified(workspace) -> None:
    """7 个工具的 owner 统一为 ``workspace``（收编而不是并存）。"""
    owned = {tool.name: tool.owner for tool in ToolRegistry.list_tools()
             if tool.name in TOOLS}
    assert set(owned) == TOOLS, owned
    assert set(owned.values()) == {PLUGIN}, owned
    # 旧的四个插件名不该再出现在任何工具上
    legacy = {"file_ops", "file_edit", "file_search", "code_exec"}
    assert not [tool for tool in ToolRegistry.list_tools() if tool.owner in legacy]


def test_tool_security_levels(workspace) -> None:
    """确认级别不许降：写类 needs_confirm，run 是 run/high/需确认。"""
    run_spec = ToolRegistry.get("run")
    assert run_spec.category == "run" and run_spec.danger_level == "high"
    assert run_spec.needs_confirm is True
    for name in ("write_file", "edit"):
        spec = ToolRegistry.get(name)
        assert spec.category == "write" and spec.needs_confirm is True, name
    for name in ("read_file", "list_dir", "glob", "grep"):
        spec = ToolRegistry.get(name)
        assert spec.category == "read" and spec.needs_confirm is False, name


# ==========================================================================
# 2) read_file：全文 / 分页 / 二进制
# ==========================================================================


@pytest.mark.asyncio
async def test_read_file_full_and_paged(workspace, sandbox) -> None:
    """不传行号=全文；传行号=1 起闭区间带行号，并附总行数。"""
    target = Path(sandbox) / "sample.txt"
    target.write_text("\n".join(f"line-{index}" for index in range(1, 6)), encoding="utf-8")

    full = await workspace.read_file(str(target))
    assert "line-1" in full and "line-5" in full

    paged = await workspace.read_file(str(target), start_line=2, end_line=4)
    assert "line-1" not in paged and "line-5" not in paged, paged
    for index in (2, 3, 4):
        assert f"line-{index}" in paged, paged
    assert "共 5 行" in paged, paged

    # end_line 超界自动夹到文件末尾；start_line 超界给可读失败
    tail = await workspace.read_file(str(target), start_line=5, end_line=99)
    assert "line-5" in tail and "共 5 行" in tail, tail
    over = await workspace.read_file(str(target), start_line=99)
    assert "超出" in over, over


@pytest.mark.asyncio
async def test_read_file_rejects_binary(workspace, sandbox) -> None:
    """非 UTF-8 文件给出「无法按文本读取」，不再提示不存在的 read_file_binary。"""
    target = Path(sandbox) / "blob.bin"
    target.write_bytes(b"\xff\xfe\x00\x01binary\x80\x81")
    message = await workspace.read_file(str(target))
    assert "二进制或非 UTF-8" in message, message
    assert "read_file_binary" not in message, "不得再提示不存在的工具"


@pytest.mark.asyncio
async def test_read_file_truncates_by_config(workspace, client, sandbox) -> None:
    """``max_read_chars`` 生效：全文读取超限时保留头尾并给省略提示。"""
    target = Path(sandbox) / "long.txt"
    target.write_text("A" * 4000 + "MIDDLE" + "B" * 4000, encoding="utf-8")

    r = _put_config(client, {"max_read_chars": 2000})
    assert r.status_code == 200, r.text

    body = await workspace.read_file(str(target))
    assert "中间省略" in body, body[:200]
    assert len(body) < 8000, "截断后总长度应明显小于原文"


# ==========================================================================
# 3) write_file / edit / list_dir / glob / grep
# ==========================================================================


@pytest.mark.asyncio
async def test_write_and_edit(workspace, sandbox) -> None:
    """写入 → 精确替换；歧义匹配必须报错，replace_all 才放行。"""
    target = Path(sandbox) / "edit.txt"
    written = await workspace.write_file(str(target), "第一行\n第二行\n第三行")
    assert "已写入" in written and target.exists()

    ok = await workspace.edit(str(target), "第二行", "替换行")
    assert "已替换" in ok, ok
    assert "替换行" in target.read_text(encoding="utf-8")

    # 未命中
    missing = await workspace.edit(str(target), "根本不存在的行", "x")
    assert "未找到匹配" in missing, missing

    # 歧义：出现两次且未加 replace_all
    target.write_text("dup\ndup\n", encoding="utf-8")
    ambiguous = await workspace.edit(str(target), "dup", "x")
    assert "歧义" in ambiguous or "replace_all" in ambiguous, ambiguous
    assert target.read_text(encoding="utf-8") == "dup\ndup\n", "歧义时必须原文件不动"

    replaced = await workspace.edit(str(target), "dup", "x", replace_all=True)
    assert "已替换 2 处" in replaced, replaced


@pytest.mark.asyncio
async def test_path_whitelist(workspace, sandbox) -> None:
    """越界路径在写/读/列/搜四个口径上一律拒绝。"""
    outside = "C:\\Windows\\System32\\tz-workspace-test.txt"
    assert "不允许" in await workspace.write_file(outside, "x")
    assert "不允许" in await workspace.read_file(outside)
    assert "不允许" in await workspace.list_dir("C:\\Windows\\System32")
    assert "不允许" in await workspace.glob("*.dll", "C:\\Windows\\System32")
    assert "不允许" in await workspace.grep("x", "C:\\Windows\\System32")


@pytest.mark.asyncio
async def test_list_dir_and_glob(workspace, sandbox) -> None:
    """目录名带 ``/`` 后缀；glob 返回相对路径，无匹配有明确提示。"""
    root = Path(sandbox)
    (root / "sub").mkdir()
    (root / "a.txt").write_text("alpha", encoding="utf-8")

    listing = await workspace.list_dir(str(root))
    assert "sub/" in listing, listing
    assert "a.txt" in listing

    limited = await workspace.list_dir(str(root), max_entries=1)
    assert "已显示前 1 项" in limited, limited

    found = await workspace.glob("*.txt", str(root))
    assert "a.txt" in found, found
    assert str(root) not in found, "应返回相对路径"

    empty = await workspace.glob("*.nope", str(root))
    assert "无匹配" in empty, empty


@pytest.mark.asyncio
async def test_grep_skips_heavy_dirs_and_respects_limit(workspace, client, sandbox) -> None:
    """grep 跳过 node_modules 等目录；结果上限跟着 ``max_search_results`` 走。"""
    root = Path(sandbox)
    (root / "node_modules").mkdir()
    (root / "node_modules" / "dep.js").write_text("needle in dependency", encoding="utf-8")
    for index in range(12):
        (root / f"f{index:02d}.txt").write_text(f"needle {index}", encoding="utf-8")

    hit = await workspace.grep("needle", str(root))
    assert "dep.js" not in hit, "node_modules 应被跳过"

    assert _put_config(client, {"max_search_results": 10}).status_code == 200
    limited = await workspace.grep("needle", str(root))
    body_lines = [line for line in limited.splitlines() if "needle" in line]
    assert len(body_lines) == 10, limited
    assert "已达上限 10 条" in limited, limited

    # include 过滤
    filtered = await workspace.grep("needle", str(root), include=r".*\.js$")
    assert "无匹配" in filtered, filtered


# ==========================================================================
# 4) run：双模式 + 全部闸门
# ==========================================================================


@pytest.mark.asyncio
async def test_run_shell_and_python(workspace) -> None:
    """两种模式都能真跑；mode 省略时按参数自动推断。"""
    shell = await workspace.run(mode="shell", command="echo workspace-shell-ok")
    assert "workspace-shell-ok" in shell, shell

    py = await workspace.run(mode="python", code="print('workspace-python-ok')")
    assert "workspace-python-ok" in py, py

    inferred_py = await workspace.run(code="print(1 + 1)")
    assert "2" in inferred_py, inferred_py

    inferred_shell = await workspace.run(command="echo inferred-shell")
    assert "inferred-shell" in inferred_shell, inferred_shell

    # 字段放错：mode=python 却只给了 command（反之亦然）→ 宽容归一而不是硬失败
    fallback_py = await workspace.run(mode="python", command="print('fallback-py')")
    assert "fallback-py" in fallback_py, fallback_py
    fallback_shell = await workspace.run(mode="shell", code="echo fallback-shell")
    assert "fallback-shell" in fallback_shell, fallback_shell


@pytest.mark.asyncio
async def test_run_rejects_bad_input(workspace) -> None:
    """非法 mode / 全空参数都给出可读失败。"""
    bad_mode = await workspace.run(mode="ruby", command="echo hi")
    assert "不支持的 mode" in bad_mode, bad_mode
    empty = await workspace.run()
    assert "缺少" in empty, empty


@pytest.mark.asyncio
async def test_run_blocked_when_exec_disabled(workspace, client) -> None:
    """``enable_exec=False`` 时整类执行能力被拦，文件工具仍可用。"""
    assert _put_config(client, {"enable_exec": False}).status_code == 200

    shell = await workspace.run(mode="shell", command="echo nope")
    assert "已在插件配置中关闭" in shell, shell
    py = await workspace.run(mode="python", code="print(1)")
    assert "已在插件配置中关闭" in py, py

    # 闸门只关执行，不关文件读取
    still_ok = await workspace.read_file(str(Path(__file__).resolve()))
    assert "workspace" in still_ok or "插件" in still_ok

    assert _put_config(client, {"enable_exec": True}).status_code == 200
    assert "re-enabled" in await workspace.run(mode="shell", command="echo re-enabled")


@pytest.mark.asyncio
async def test_run_rejects_escape_and_danger(workspace) -> None:
    """AST 反射逃逸、危险模块导入、危险命令、越界 cwd 全部拒绝。"""
    escape = await workspace.run(mode="python", code="print([].__class__.__bases__)")
    assert "反射逃逸" in escape or "不允许" in escape, escape

    forbidden_module = await workspace.run(mode="python", code="import subprocess")
    assert "不允许使用 subprocess" in forbidden_module, forbidden_module

    dangerous = await workspace.run(mode="shell", command="format c: /q")
    assert "拒绝" in dangerous, dangerous

    bad_cwd_shell = await workspace.run(mode="shell", command="echo hi",
                                        cwd="C:\\Windows\\System32")
    assert "不允许" in bad_cwd_shell or "不在允许目录" in bad_cwd_shell, bad_cwd_shell

    # python 模式同样支持（并校验）cwd
    bad_cwd_py = await workspace.run(mode="python", code="print(1)",
                                     cwd="C:\\Windows\\System32")
    assert "不允许" in bad_cwd_py or "不在允许目录" in bad_cwd_py, bad_cwd_py


# ==========================================================================
# 5) 配置 API：/api/plugins/workspace/config
# ==========================================================================


def test_config_api_get_and_validate(workspace, client) -> None:
    """GET 返回六项声明与默认值；非法 PUT 一律 400 且不生效。"""
    url = f"/api/plugins/{PLUGIN}/config"
    r = client.get(url)
    assert r.status_code == 200, r.text
    body = r.json()
    assert [item["key"] for item in body["config_schema"]] == CONFIG_KEYS
    assert body["values"]["enable_exec"] is True
    assert body["values"]["command_timeout"] == 30
    assert body["values"]["max_search_results"] == 100

    bad_values = [
        {"nope": 1},                       # 未声明的键
        {"enable_exec": "yes"},             # 布尔位传字符串
        {"command_timeout": 1},             # 低于 min=5
        {"python_timeout": 9999},           # 高于 max=300
        {"max_output_chars": True},         # bool 冒充 number
    ]
    for values in bad_values:
        r = _put_config(client, values)
        assert r.status_code == 400, f"{values} 应被拒绝，实际 {r.status_code}: {r.text}"
        assert r.json()["ok"] is False

    # 被拒的写入一项都没生效
    after = client.get(url).json()["values"]
    assert after["command_timeout"] == 30, after
    assert after["python_timeout"] == 60, after


def test_config_change_takes_effect_without_reload(workspace, client) -> None:
    """PUT 之后不重载插件，下一次工具调用就用新值（配置实时读）。"""
    url = f"/api/plugins/{PLUGIN}/config"
    r = _put_config(client, {"max_search_results": 20, "command_timeout": 45})
    assert r.status_code == 200, r.text
    values = client.get(url).json()["values"]
    assert values["max_search_results"] == 20
    assert values["command_timeout"] == 45

    import plugin_workspace._common as common

    assert common.config_int("max_search_results") == 20
    assert common.config_int("command_timeout") == 45
    # 声明之外的键：读不到就用调用方给的默认值
    assert common.get_ctx() is not None, "register(ctx) 应把 ctx 注入 _common"
