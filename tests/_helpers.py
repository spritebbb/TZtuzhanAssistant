# -*- coding: utf-8 -*-
"""测试共享 helper：按后端 startup 的真实行为装载全部工具。

v2 起工具分两层：
- 内置（builtin）：仅 memory（记忆系统，用户要求保留内置）；
- 插件（plugins/）：三个目录包 + 三个单文件——
  ``workspace``（read_file/write_file/edit/list_dir/glob/grep/run）、
  ``todo``（todo_write/todo_read）、``web_search``（web_search/web_fetch），
  以及 ``subagent`` / ``skill`` / ``system``。

`load_all_tools()` = register_all() + 启用出厂默认禁用的插件 + load_all_plugins()。
与 app startup 的唯一差异就是这一句「启用默认禁用插件」：Phase 0 Slice 0.3 起
system（本机操控）出厂默认禁用，而测试要覆盖 system_info/screenshot 等工具，
所以显式启用（会写 plugins.json，故下面先把数据目录挪到临时目录）。

下划线开头：不被 pytest / suite_runner 当作测试收集。
"""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# 安全网：本模块会写入 plugins.json（启用默认禁用插件）。pytest 下 conftest 已经
# 把 TZTUZHAN_DATA_DIR 钉到一次性目录；但直接 `python tests/test_xxx.py` 跑脚本
# 时不走 conftest，这里补一次兜底，避免把状态写到真实 data/ 上。
if not os.environ.get("TZTUZHAN_DATA_DIR"):
    os.environ["TZTUZHAN_DATA_DIR"] = tempfile.mkdtemp(prefix="tztuzhan_helpers_")


def load_all_tools() -> list[str]:
    """装载内置工具 + 全部插件（含出厂默认禁用者），返回成功加载的插件名列表。"""
    from backend.plugins import loader
    from backend.tools.builtin.register_all import register_all

    register_all()
    for name in sorted(loader.DEFAULT_DISABLED_PLUGINS):
        loader.enable_plugin(name)
    return loader.load_all_plugins()
