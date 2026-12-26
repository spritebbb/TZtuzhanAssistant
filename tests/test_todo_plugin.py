# -*- coding: utf-8 -*-
"""``plugins/todo/`` 目录包回归：todo_write / todo_read + 存储真相源不变。

覆盖六组验收点（对应实现清单）：

1. **目录包加载/卸载**：``resolve_plugin_source("todo")`` 是 package，两个工具
   owner 都是 ``todo``，卸载后工具消失；
2. **todo_write 原子替换**：本次数组即全部待办（旧条目整体消失、新条目带新 id），
   返回值是**落库之后**重新查出来的清单 + 状态计数；
3. **single_in_progress**：默认同一时刻只许 1 项进行中，配置关掉后放行；
4. **max_items 上限**：超过配置上限整批拒绝（一条都不落库）；
5. **todo_read**：中英文状态别名与 ``phase`` 过滤（旧 bug：中文状态被当非法值丢弃）；
6. **真相源仍在 ``ops_repo`` / ``tasks`` 表**：``phase="agent"`` 的
   ``[Agent任务]`` 行被 ``preserve_agent`` 保护；``update_task`` 对不存在的 id
   返回 ``False``；``/api/plugins/todo/config`` 校验无效写入。

全部用 ``isolated_data_dir`` 隔离（每个用例一份金模板 bot.db），不碰真实数据。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.core import userdb  # noqa: E402
from backend.core.current_user import current_user_id  # noqa: E402
from backend.plugins import loader  # noqa: E402
from backend.tools.base import ToolRegistry  # noqa: E402

PLUGIN = "todo"
TOOLS = {"todo_write", "todo_read"}
UID = "todo-plugin-test-user"


# ==========================================================================
# 夹具
# ==========================================================================


@pytest.fixture()
def todo(isolated_data_dir):
    """加载 plugins/todo/ 并绑定测试用户身份；收尾卸载。"""
    source = loader.resolve_plugin_source(PLUGIN)
    assert source is not None, "plugins/todo/ 应能被发现"
    assert loader.load_plugin(source) == PLUGIN, loader.plugin_states().get(PLUGIN)
    module = sys.modules[f"plugin_{PLUGIN}"]
    userdb.db.ensure_user(UID)
    token = current_user_id.set(UID)
    try:
        yield module
    finally:
        current_user_id.reset(token)
        loader.unload_plugin(PLUGIN)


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


def test_package_source_and_unload(todo) -> None:
    """目录包来源正确、两个工具 owner=todo、卸载后工具消失。"""
    source = loader.resolve_plugin_source(PLUGIN)
    assert source is not None and source.kind == "package"
    assert source.entry.name == "plugin.py"

    state = loader.plugin_states()[PLUGIN]
    assert state["kind"] == "package"
    assert state["loaded"] and not state["disabled"]
    assert state["display_name"] == "任务规划 (TODO)"
    assert state["version"] == "2.0.0"
    assert set(state["tools"]) == TOOLS, state["tools"]
    assert [item["key"] for item in state["config_schema"]] == [
        "default_priority", "max_items", "single_in_progress"]

    for name in TOOLS:
        spec = ToolRegistry.get(name)
        assert spec is not None and spec.owner == PLUGIN, name
    # 写类需确认、读类不需要（安全级别不许降）
    assert ToolRegistry.get("todo_write").category == "write"
    assert ToolRegistry.get("todo_write").needs_confirm is True
    assert ToolRegistry.get("todo_read").category == "read"
    assert ToolRegistry.get("todo_read").needs_confirm is False

    assert loader.unload_plugin(PLUGIN) is True
    assert ToolRegistry.get("todo_write") is None
    assert ToolRegistry.get("todo_read") is None
    assert f"plugin_{PLUGIN}" not in sys.modules


# ==========================================================================
# 2) todo_write：原子替换 + 返回最新清单
# ==========================================================================


@pytest.mark.asyncio
async def test_todo_write_replaces_and_returns_latest(todo) -> None:
    """写入即全量：旧条目消失、新条目落库带 id，返回的是落库后的最新清单。"""
    first = await todo.todo_write([
        {"content": "旧任务 A", "status": "pending"},
        {"content": "旧任务 B", "status": "completed"},
    ])
    assert "已写入 2 项待办" in first, first
    assert "旧任务 A" in first and "旧任务 B" in first
    assert "共 2 项" in first, "应附状态计数摘要"
    rows = userdb.db.list_tasks(UID)
    assert len(rows) == 2
    completed = [row for row in rows if row["content"] == "旧任务 B"][0]
    assert completed["status"] == "completed"
    assert completed["completed_at"], "completed 任务要自动填 completed_at"

    second = await todo.todo_write([{"content": "新任务 C", "status": "in_progress"}])
    assert "新任务 C" in second
    assert "旧任务 A" not in second and "旧任务 B" not in second, "整体替换要清掉旧条目"
    rows = userdb.db.list_tasks(UID)
    assert [row["content"] for row in rows] == ["新任务 C"]

    # 清空：空数组 = 清空清单
    cleared = await todo.todo_write([])
    assert "已清空" in cleared, cleared
    assert userdb.db.list_tasks(UID) == []


@pytest.mark.asyncio
async def test_todo_write_status_and_priority_normalization(todo) -> None:
    """中文状态别名归一、blocked_reason 自动置 blocked、非法优先级回落默认值。"""
    result = await todo.todo_write([
        {"content": "中文进行中", "status": "进行中"},
        {"content": "中文已完成", "status": "已完成"},
        {"content": "有原因没状态", "blocked_reason": "等接口"},
        {"content": "自定义优先级", "priority": "p0"},
        {"content": "非法优先级", "priority": "P9"},
    ])
    assert "共 5 项" in result, result
    rows = {row["content"]: row for row in userdb.db.list_tasks(UID)}
    assert rows["中文进行中"]["status"] == "in_progress"
    assert rows["中文已完成"]["status"] == "completed"
    assert rows["有原因没状态"]["status"] == "blocked"
    assert rows["有原因没状态"]["blocked_reason"] == "等接口"
    assert rows["自定义优先级"]["priority"] == "P0"
    assert rows["非法优先级"]["priority"] == "P1", "非法优先级回落配置默认值 P1"


@pytest.mark.asyncio
async def test_todo_write_validates_items(todo) -> None:
    """非法入参一律失败且一条都不落库。"""
    assert "必须是数组" in await todo.todo_write("不是数组")
    assert "不是对象" in await todo.todo_write(["不是字典"])
    assert "缺少非空 content" in await todo.todo_write([{"content": "   "}])
    assert "过长" in await todo.todo_write([{"content": "长" * 501}])
    bad_status = await todo.todo_write([{"content": "x", "status": "搞定了"}])
    assert "状态不支持" in bad_status, bad_status
    assert userdb.db.list_tasks(UID) == [], "校验失败不该写入任何行"


# ==========================================================================
# 3) single_in_progress / max_items 配置
# ==========================================================================


@pytest.mark.asyncio
async def test_single_in_progress_enforced_then_relaxed(todo, client) -> None:
    """默认只许 1 项 in_progress；配置关掉后放行。"""
    two_running = [
        {"content": "进行中 1", "status": "in_progress"},
        {"content": "进行中 2", "status": "in_progress"},
    ]
    blocked = await todo.todo_write(two_running)
    assert "最多只能有 1 项 in_progress" in blocked, blocked
    assert userdb.db.list_tasks(UID) == [], "被拒的写入不该落库"

    r = _put_config(client, {"single_in_progress": False})
    assert r.status_code == 200, r.text
    allowed = await todo.todo_write(two_running)
    assert "已写入 2 项待办" in allowed, allowed
    assert sorted(row["status"] for row in userdb.db.list_tasks(UID)) == [
        "in_progress", "in_progress"]


@pytest.mark.asyncio
async def test_max_items_limit(todo, client) -> None:
    """超过 ``max_items`` 整批拒绝（默认 50，改成 10 后 11 条即失败）。"""
    assert _put_config(client, {"max_items": 10}).status_code == 200
    eleven = [{"content": f"任务 {index}"} for index in range(11)]
    over = await todo.todo_write(eleven)
    assert "上限 10" in over, over
    assert userdb.db.list_tasks(UID) == []

    ok = await todo.todo_write(eleven[:10])
    assert "已写入 10 项待办" in ok, ok


# ==========================================================================
# 4) todo_read：中英文状态 + phase 过滤
# ==========================================================================


@pytest.mark.asyncio
async def test_todo_read_status_alias_and_phase(todo) -> None:
    """中文/英文状态都能筛出来（旧 bug 是中文映射成中文后被当非法值丢弃）。"""
    await todo.todo_write([
        {"content": "进行中的事", "status": "in_progress"},
        {"content": "待办的事", "status": "pending"},
        {"content": "完成的事", "status": "completed"},
        {"content": "受阻的事", "blocked_reason": "缺权限"},
        {"content": "v3 阶段待办", "status": "pending", "phase": "v3"},
    ])

    everything = await todo.todo_read()
    assert "共 5 项" in everything

    for alias, expect, absent in (
        ("进行中", "进行中的事", "待办的事"),
        ("in_progress", "进行中的事", "待办的事"),
        ("待处理", "待办的事", "进行中的事"),
        ("已完成", "完成的事", "待办的事"),
        ("done", "完成的事", "待办的事"),
        ("受阻", "受阻的事", "待办的事"),
        ("阻塞", "受阻的事", "待办的事"),
    ):
        body = await todo.todo_read(status=alias)
        assert expect in body, f"status={alias} 应筛出「{expect}」: {body}"
        assert absent not in body, f"status={alias} 不该包含「{absent}」: {body}"

    # 非法/自然语言状态：按「不过滤」处理，返回全部（比查成空清单有用）
    natural = await todo.todo_read(status="帮我看看我的待办")
    assert "共 5 项" in natural, natural

    by_phase = await todo.todo_read(phase="v3")
    assert "v3 阶段待办" in by_phase
    assert "待办的事" not in by_phase and "进行中的事" not in by_phase, by_phase
    assert "⟨v3⟩" in by_phase, "清单应标注阶段"

    empty = await todo.todo_read(status="blocked", phase="v9")
    assert "暂无任务" in empty and "阶段: v9" in empty, empty


# ==========================================================================
# 5) 存储真相源：ops_repo / tasks 表
# ==========================================================================


@pytest.mark.asyncio
async def test_preserve_agent_tasks(todo) -> None:
    """``preserve_agent`` 保护 turn_effects 建的 phase="agent" 行。"""
    userdb.db.create_task(UID, "[Agent任务] 分几步做竞品分析", priority="P1", phase="agent")
    agent_rows = [row for row in userdb.db.list_tasks(UID) if row["phase"] == "agent"]
    assert len(agent_rows) == 1

    await todo.todo_write([{"content": "普通待办", "status": "pending"}])
    rows = userdb.db.list_tasks(UID)
    contents = {row["content"] for row in rows}
    assert "普通待办" in contents
    assert "[Agent任务] 分几步做竞品分析" in contents, "Agent 任务不该被 TODO 重写抹掉"
    assert len([row for row in rows if row["phase"] == "agent"]) == 1

    # 二次写入同样保留（不是「第一次碰巧没删」）
    await todo.todo_write([{"content": "普通待办 2", "status": "pending"}])
    rows = userdb.db.list_tasks(UID)
    assert len([row for row in rows if row["phase"] == "agent"]) == 1
    assert {row["content"] for row in rows} == {"[Agent任务] 分几步做竞品分析", "普通待办 2"}


def test_replace_tasks_preserve_agent_flag(todo) -> None:
    """显式 ``preserve_agent=False``（或条目自己带 phase=agent）时不做保护。"""
    userdb.db.create_task(UID, "[Agent任务] 会被清掉", priority="P1", phase="agent")
    latest = userdb.db.replace_tasks(UID, [{"content": "只留我"}], preserve_agent=False)
    assert [row["content"] for row in latest] == ["只留我"]

    userdb.db.create_task(UID, "[Agent任务] 也会被清掉", priority="P1", phase="agent")
    latest = userdb.db.replace_tasks(
        UID, [{"content": "写入 agent 行", "phase": "agent"}], preserve_agent=True)
    contents = sorted(row["content"] for row in latest)
    assert contents == ["写入 agent 行"], "条目自带 agent 时走「全删再写」分支"


def test_update_task_missing_id_returns_false(todo) -> None:
    """不存在的 task_id 必须返回 False（旧实现无条件 True，假报成功）。"""
    assert userdb.db.update_task(UID, 999_999, content="改不存在的任务") is False
    # 存在的那行仍然可以正常更新
    task_id = userdb.db.create_task(UID, "可更新的任务")
    assert userdb.db.update_task(UID, task_id, content="改过了") is True
    assert userdb.db.get_task(UID, task_id)["content"] == "改过了"
    # 没有任何可更新字段时也为 False
    assert userdb.db.update_task(UID, task_id) is False


# ==========================================================================
# 6) 配置 API：/api/plugins/todo/config
# ==========================================================================


def test_config_api_get_and_validate(todo, client) -> None:
    """GET 三项声明；非法 PUT 一律 400 且不生效。"""
    url = f"/api/plugins/{PLUGIN}/config"
    r = client.get(url)
    assert r.status_code == 200, r.text
    body = r.json()
    assert [item["key"] for item in body["config_schema"]] == [
        "default_priority", "max_items", "single_in_progress"]
    assert body["values"] == {
        "default_priority": "P1", "max_items": 50, "single_in_progress": True}
    priority_options = body["config_schema"][0]["options"]
    assert [option["value"] for option in priority_options] == ["P0", "P1", "P2", "P3"]

    bad_values = [
        {"nope": 1},                       # 未声明的键
        {"default_priority": "P9"},         # select 越界
        {"max_items": 5},                   # 低于 min=10
        {"max_items": 999},                 # 高于 max=200
        {"single_in_progress": "yes"},      # 布尔位传字符串
    ]
    for values in bad_values:
        r = _put_config(client, values)
        assert r.status_code == 400, f"{values} 应被拒绝，实际 {r.status_code}: {r.text}"
        assert r.json()["ok"] is False

    assert client.get(url).json()["values"] == {
        "default_priority": "P1", "max_items": 50, "single_in_progress": True}


@pytest.mark.asyncio
async def test_default_priority_config_takes_effect(todo, client) -> None:
    """改 ``default_priority`` 后不重载插件，下一次 todo_write 就用新默认值。"""
    assert _put_config(client, {"default_priority": "P2"}).status_code == 200
    await todo.todo_write([{"content": "没有指定优先级的任务"}])
    rows = userdb.db.list_tasks(UID)
    assert rows[0]["priority"] == "P2", rows


# ==========================================================================
# 7) Part 2B：管理面板「当前待办」（只读快照，与工具同一份数据）
# ==========================================================================


@pytest.mark.asyncio
async def test_panel_current_todos(todo) -> None:
    """``render_panel("todo", "current")`` 读到的就是刚写进去的那份清单。

    重点不是「渲染出来有字」，而是**同一份数据**：面板走的是 ``todo_read`` 用的
    那条 ``userdb.db.list_tasks``，所以写入 → 面板看到，中间没有第二条查询路径。
    """
    from backend.plugins.context import render_panel

    await todo.todo_write([
        {"content": "面板里的待办", "status": "in_progress", "priority": "P0"},
        {"content": "已完成的事", "status": "completed"},
    ])
    payload = await render_panel(PLUGIN, "current")
    assert payload is not None, "todo 应登记了 current 面板"
    assert payload["ok"] is True, payload
    assert payload["kind"] == "list"
    assert payload["error"] == ""
    # 清单本身在 items 里（title=内容、subtitle=中文状态、meta=优先级）
    assert [item["title"] for item in payload["items"]] == ["面板里的待办", "已完成的事"]
    assert payload["items"][0]["subtitle"] == "进行中"
    assert payload["items"][0]["meta"] == "P0"
    assert payload["items"][1]["subtitle"] == "已完成"
    # 状态快照里也能看到这块面板（管理面板据此画按钮）
    assert loader.plugin_states()[PLUGIN]["panels"] == [
        {"id": "current", "title": "当前待办", "kind": "list"}]
