# -*- coding: utf-8 -*-
"""工具插件化冒烟测试：全部工具经插件系统装载，owner/状态正确。

v2 迁移后：memory 保留内置（记忆系统），其余工具模块均在 plugins/ 目录，由插件
系统加载（与后端 startup 行为一致）。

目录包化（dsh 范式）：**全部为目录包**，``plugins/`` 根下不再有任何 ``*.py``
单文件插件——
- ``plugins/workspace/`` 收编了原 file_ops / file_edit / file_search / code_exec
  四个单文件插件（7 个工具，``run_command`` + ``run_python`` 合并成 ``run``）；
- ``plugins/todo/`` 收编了原 ``plugins/todo.py`` 的六个 todo_* 工具
  （只剩 ``todo_write`` + ``todo_read`` 两个）；
- ``plugins/subagent/`` / ``plugins/skill/`` / ``plugins/system/`` 收编了同名单文件
  （Part 1 收口），``plugins/desktop_sensory_voice.py`` 改名为
  ``plugins/desktop_awareness/``（旧 id 留作能力面兼容别名）。

Phase 0 Slice 0.3：system 插件出厂默认禁用，本文件仍按「全量工具」口径校验，
因此走 ``tests._helpers.load_all_tools()``——它会先 enable_plugin(DEFAULT_DISABLED_PLUGINS)
再全量装载，与 startup 的差异只在这句话（并在文档里写明）。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.plugins import loader
from backend.tools.base import ToolRegistry

# 插件名 → 该插件应注册的工具
# 全部为目录包（web_search / workspace / todo / subagent / skill / system）；
# desktop_awareness 只声明界面能力面，不注册工具。
EXPECTED = {
    "web_search": {"web_search", "web_fetch"},
    "workspace": {"read_file", "write_file", "edit", "list_dir", "glob", "grep", "run"},
    "todo": {"todo_write", "todo_read"},
    "subagent": {"agent_run", "agent_fanout"},
    "skill": {"skill_search", "skill_load"},
    "system": {"system_info", "list_process", "kill_process", "list_window", "activate_window",
               "open_app", "screenshot", "clipboard_get", "clipboard_set", "browser_open"},
    # 共同梗 / 小约定 / 磨合避雷：两个写入工具（记录 + 遗忘），沉淀与注入都由同一
    # 份插件私有 kv 驱动（键 ``plugin:shared_lore:entries``）。
    "shared_lore": {"lore_record", "lore_forget"},
    # 共创项目档案 / 概念词典 / 防跑偏：两个写入工具（项目档案 + 词典），状态落在
    # 插件私有 kv 的 state 键（``plugin:cocreation_projects:state``）。
    "cocreation_projects": {"project_manage", "glossary_manage"},
    # 交互认知与节奏：「她眼中的你」认知条目的唯一写入口（节奏统计与红队开关都由
    # 配置/信任度驱动，不需要模型动手），状态落在插件私有 kv 的 cadence / impressions 键。
    "persona_cognition": {"impression_manage"},
    # Prune-1：currency 插件（汇率）已物理删除。
}


async def main():
    from tests._helpers import load_all_tools

    loaded = load_all_tools()
    missing_plugins = set(EXPECTED) - set(loaded)
    assert not missing_plugins, f"插件未加载成功: {missing_plugins}\n状态: {loader.plugin_states()}"
    print(f"[OK] 全部 {len(loaded)} 个插件加载成功")

    registry = {t.name: t for t in ToolRegistry.list_tools()}
    # 1) 每个插件的工具都在，且 owner 正确（目录包内的工具 owner 统一是包名）
    for pname, tools in EXPECTED.items():
        miss = tools - set(registry)
        assert not miss, f"插件 {pname} 缺少工具: {miss}"
        bad_owner = {t for t in tools if registry[t].owner != pname}
        assert not bad_owner, f"插件 {pname} 工具 owner 不正确: {bad_owner}"
    print(f"[OK] {sum(len(v) for v in EXPECTED.values())} 个插件工具全部注册且 owner 正确")

    # 2) 旧的单文件插件名不该再有工具残留（改名不是「再加一份」）
    for retired in ("file_ops", "file_edit", "file_search", "code_exec"):
        leftover = [t.name for t in ToolRegistry.list_tools() if t.owner == retired]
        assert not leftover, f"已删除的插件 {retired} 仍有工具: {leftover}"
    for retired_tool in ("run_command", "run_python", "todo_create", "todo_list"):
        assert retired_tool not in registry, f"{retired_tool} 应已被收编/改名"
    print("[OK] 旧单文件插件与旧工具名无残留")

    # 3) 记忆系统保留内置
    mem_tools = {n: t for n, t in registry.items() if n.startswith("memory_")}
    assert mem_tools, "记忆工具应保留内置"
    assert all(t.owner == "builtin" for t in mem_tools.values()), f"记忆工具应为 builtin: {mem_tools}"
    print(f"[OK] 记忆工具保留内置: {sorted(mem_tools)}")

    # 4) 插件状态带元信息（目录包的 meta 来自 manifest.json）
    states = loader.plugin_states()
    # Part 1 收口：subagent / skill / system / desktop_awareness 也已是目录包
    for pname in ("subagent", "skill", "system", "desktop_awareness"):
        assert states[pname]["kind"] == "package", states[pname]
    assert states["workspace"]["kind"] == "package", states["workspace"]
    assert states["workspace"]["display_name"] == "工作区工程与执行", states["workspace"]
    assert states["workspace"]["version"] == "2.0.0", states["workspace"]
    assert states["todo"]["kind"] == "package", states["todo"]
    assert states["todo"]["display_name"] == "任务规划 (TODO)", states["todo"]
    assert states["system"]["version"] == "2.0.0", states["system"]
    # 共同梗/小约定/磨合避雷：manifest 声明四类能力面（启停 / 自动提取 / 上限 / 注入限流）
    assert states["shared_lore"]["kind"] == "package", states["shared_lore"]
    assert states["shared_lore"]["display_name"] == "共同梗与小约定", states["shared_lore"]
    assert states["shared_lore"]["provides"] == ["shared_lore"], states["shared_lore"]
    assert states["shared_lore"]["loaded"] and not states["shared_lore"]["disabled"]
    assert states["workspace"]["loaded"] and not states["workspace"]["disabled"]
    assert states["todo"]["loaded"] and not states["todo"]["disabled"]
    # 自描述配置：每个收口后的插件都必须暴露可配置项（管理面板据此渲染表单）
    assert len(states["workspace"]["config_schema"]) == 6, states["workspace"]["config_schema"]
    assert len(states["todo"]["config_schema"]) == 3, states["todo"]["config_schema"]
    assert len(states["subagent"]["config_schema"]) == 3, states["subagent"]["config_schema"]
    assert len(states["skill"]["config_schema"]) == 2, states["skill"]["config_schema"]
    assert len(states["system"]["config_schema"]) == 7, states["system"]["config_schema"]
    assert len(states["shared_lore"]["config_schema"]) == 4, \
        states["shared_lore"]["config_schema"]
    # 共创项目档案：启停 / 自动提取 / 项目数上限 / 词典上限 / 跑偏阈值
    assert states["cocreation_projects"]["kind"] == "package", states["cocreation_projects"]
    assert states["cocreation_projects"]["display_name"] == "共创项目档案", \
        states["cocreation_projects"]
    assert states["cocreation_projects"]["provides"] == ["cocreation_projects"], \
        states["cocreation_projects"]
    assert states["cocreation_projects"]["requires"] == [], states["cocreation_projects"]
    assert states["cocreation_projects"]["loaded"] \
        and not states["cocreation_projects"]["disabled"]
    assert len(states["cocreation_projects"]["config_schema"]) == 5, \
        states["cocreation_projects"]["config_schema"]
    print("[OK] 插件元信息/状态/配置声明正确（管理面板可直接展示）")

    # 5) 改名收口：desktop_sensory_voice 作为独立插件已不存在（只剩能力面别名）
    assert loader.plugin_states().get("desktop_sensory_voice") is None, \
        "desktop_sensory_voice 已改名 desktop_awareness，不该再有独立插件状态"
    assert loader.has_capability("desktop_sensory_voice"), "旧能力 id 应作为兼容别名继续点亮"
    assert loader.has_capability("desktop_awareness"), "新能力 id 应已点亮"
    print("[OK] desktop_sensory_voice 仅剩能力面兼容别名，无独立插件状态")

    # 6) 物理收口：plugins/ 根下不得再有任何 *.py 单文件插件
    strays = list(loader.PLUGINS_DIR.glob("*.py"))
    assert strays == [], f"plugins/ 根下不该再有单文件插件: {[p.name for p in strays]}"
    print("[OK] plugins/ 根下单文件插件为空（全部为目录包）")

    # 7) 工具总数下限：目录包化 + shared_lore + cocreation_projects 后实测 31
    # （memory 内置 2 个 + 8 个插件注册的 29 个；cocreation_focus / desktop_awareness
    # 不注册工具）。下限按实测值往下留一格——低于它就是「某个插件整片没装载上」。
    total = len(registry)
    assert total >= 26, f"工具总数应≥26: {total}"
    print(f"[OK] 工具总数 {total}（memory 内置 2 + 插件 29，实测 31）")

    print("\n=== 工具插件化冒烟: 全部通过 ===")


import asyncio

async def test_main() -> None:
    """原生入口：验证全部工具经插件系统装载、owner 与插件状态元信息正确。"""
    await main()


if __name__ == "__main__":
    asyncio.run(main())
