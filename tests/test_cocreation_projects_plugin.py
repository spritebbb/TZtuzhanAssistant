# -*- coding: utf-8 -*-
"""共创项目档案 & 概念词典 & 防跑偏守护插件的回归（``plugins/cocreation_projects/``）。

七组验收点，每组对应实现清单里的一条（不是顺手加的断言）：

1. **目录包能装能配**：以 ``kind == "package"`` 加载、``provides ==
   ["cocreation_projects"]``、``requires`` 为空、五项 ``config_schema`` 齐备，
   ``/api/plugins/cocreation_projects/config`` 读写走 schema 校验；
2. **``project_manage`` 生命周期**：``create`` / ``switch`` / ``add_decision`` /
   ``add_rejected`` / ``add_question`` / ``resolve_question`` / ``archive``，
   以及超 ``max_projects`` 时淘汰「非活跃且最旧」的项目；
3. **``glossary_manage``**：增删改查、别名、同一词去重更新、超
   ``max_glossary_items`` 按更新时间淘汰最旧词条；
4. **Service 只读查询**：``ctx.service("cocreation_projects")`` 四个方法可调用，
   **不声明 requires**——禁用 ``cocreation_focus`` 之后本插件仍然正常加载；
5. **``on_after_turn`` + ``context_provider``**：无活跃项目 / 零命中返回 ``None``
   （零额外 token）、命中概念词典精准注入原意、连续跑偏达阈值触发守护提醒、
   回正或 ``reset_drift`` 清零、``ephemeral=True`` 不注入、``mock`` 轮不沉淀；
6. **面板**：``render_panel("cocreation_projects", "overview")`` 返回 ``list``
   形态、``ok=True`` 且无 ``error``，展示目标 / 拍板 / 词典 / 跑偏状态；
7. **卸载即摘干净**：``unload_plugin`` / ``cleanup_plugin`` 之后工具、钩子、
   provider、面板、服务全不剩，而**档案数据仍然留在 kv 里**（卸载是「关掉插件」，
   不是「清空档案」）。

不依赖真实 LLM / 网络 / 向量库；数据目录由 ``isolated_data_dir``（autouse）隔离，
插件注册面由 ``cleanup_plugin`` 在用例收尾时摘净。
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.core import userdb  # noqa: E402
from backend.core.current_user import current_user_id  # noqa: E402
from backend.orchestration.context_assembler import UnifiedContextAssembler  # noqa: E402
from backend.plugins import context as plugctx  # noqa: E402
from backend.plugins import loader  # noqa: E402
from backend.repositories.user_state_repo import user_state_repo  # noqa: E402
from backend.tools.base import ToolRegistry  # noqa: E402

PLUGIN_NAME = "cocreation_projects"
PLUGIN_DIR = ROOT / "plugins" / PLUGIN_NAME
MODULE_NAME = f"plugin_{PLUGIN_NAME}"
UID = "u_cocreation_projects"
OTHER_UID = "u_cocreation_projects_other"

#: 落地键（插件私有 kv 的命名空间必须真的长这样——本插件不许碰核心表）。
STORAGE_KEY = "plugin:cocreation_projects:state"

#: 固定基准时刻：淘汰顺序与 ``updated_at`` 断言都相对它算，避免跑在零点附近抖动。
BASE_TIME = datetime(2026, 5, 1, 10, 0, 0)

#: 三类线索各自的典型用户话（实现清单里点名的那几句）。
DRIFT_TEXT = "先不管原来的设定，出差分线"
RECENTER_TEXT = "回到原定目标，我们收一收"


# --------------------------------------------------------------------------- #
# 夹具 / 小工具
# --------------------------------------------------------------------------- #


def _client() -> TestClient:
    """最小 app（只挂插件管理路由），不触发主应用 startup。"""
    from backend.api import plugins as plugins_api

    app = FastAPI()
    app.include_router(plugins_api.router)
    return TestClient(app)


def _set_config(**values) -> dict:
    """经管理 API 写配置（走真实的 schema 校验路径），返回写入后的全量值。"""
    r = _client().put(f"/api/plugins/{PLUGIN_NAME}/config", json={"values": values})
    assert r.status_code == 200, f"{values} 应写入成功：{r.status_code} {r.text}"
    return r.json()["values"]


@pytest.fixture()
def projects():
    """加载真实目录包 ``plugins/cocreation_projects/``，并钉住用户与可控时钟。

    收尾无论成败都摘干净：本插件会登记 after_turn 钩子、语境 provider、面板与服务，
    留着会污染同 worker 的后续用例（多派发一条钩子、服务名被占）。
    """
    # 同 worker 里别的用例可能已装载过它：先摘干净再装，避免「服务已由 X 提供」。
    if PLUGIN_NAME in loader.plugin_states():
        loader.unload_plugin(PLUGIN_NAME)
    loader._PLUGIN_STATE.pop(PLUGIN_NAME, None)
    loader._disabled_cache = None
    assert loader.load_plugin(PLUGIN_DIR) == PLUGIN_NAME, \
        f"目录包应能加载: {loader.plugin_states().get(PLUGIN_NAME)}"
    module = sys.modules[MODULE_NAME]

    # 递增假时钟：同一秒内连写多条时「谁最旧」无法确定性复现，插件把「现在」
    # 收敛在 ``_now`` 就是为了让这类断言可复现。
    clock = SimpleNamespace(now=BASE_TIME)
    original_now = module._now
    module._now = lambda: clock.now

    userdb.db.ensure_user(UID)
    token = current_user_id.set(UID)
    hooks = list(plugctx._AFTER_TURN_HOOKS.get(PLUGIN_NAME, []))
    providers = plugctx.plugin_context_providers(PLUGIN_NAME)
    assert len(hooks) == 1, f"应登记 1 个 after_turn 钩子: {hooks}"
    assert len(providers) == 1, f"应登记 1 个语境 provider: {providers}"
    try:
        yield SimpleNamespace(
            module=module,
            ctx=module._CTX,
            clock=clock,
            hooks=hooks,
            provider=providers[0],
            service=plugctx.PluginContext("probe_consumer", None).service(PLUGIN_NAME),
        )
    finally:
        current_user_id.reset(token)
        module._now = original_now
        plugctx.cleanup_plugin(PLUGIN_NAME)
        loader.unload_plugin(PLUGIN_NAME)
        loader._PLUGIN_STATE.pop(PLUGIN_NAME, None)


async def _run_tool(tool_name: str, /, **args):
    """按工具注册表执行一次工具（走真实的 ``FunctionTool.execute`` 路径）。

    ``tool_name`` 是位置专用参数：本插件的工具本身就有一个 ``name`` 参数，
    普通关键字参数会和它撞名。
    """
    tool = ToolRegistry.get(tool_name)
    assert tool is not None, f"工具未注册: {tool_name}"
    return await tool.execute(args)


def _turn(projects, text: str, *, user_id: str = UID,
          mock: bool = False, tick: bool = True) -> None:
    """跑一轮 after_turn（等价于「这一轮真的提交完了」）。"""
    if tick:  # 让每条记录的 ``at`` / ``updated_at`` 都不同，排序断言才有意义
        projects.clock.now = projects.clock.now + timedelta(seconds=1)
    summary = plugctx.TurnSummary(
        user_id=user_id,
        turn_id="t_cocreation_projects",
        text=text,
        reply="（回复）",
        persona_name="菟菚",
        committed_at=projects.clock.now.isoformat(),
        mock=mock,
    )
    for hook in projects.hooks:
        hook(summary)


def _state(projects, user_id: str = UID) -> dict:
    """插件落地状态（直接读插件私有 kv，验证的是磁盘形态而不是内存副本）。"""
    return dict(projects.ctx.storage.get(user_id, "state", {}) or {})


def _active(projects, user_id: str = UID) -> dict:
    state = _state(projects, user_id)
    project_id = state.get("active_project_id") or ""
    return dict((state.get("projects") or {}).get(project_id) or {})


# --------------------------------------------------------------------------- #
# 1) 目录包加载 + 配置 API
# --------------------------------------------------------------------------- #


def test_package_loads_as_package_and_config_api(projects) -> None:
    """``kind == "package"``、provides / 钩子 / 面板登记齐全；配置读写走 schema 校验。"""
    st = loader.plugin_states()[PLUGIN_NAME]
    assert st["kind"] == "package", st
    assert st["loaded"] and not st["error"], st
    assert st["display_name"] == "共创项目档案", st
    assert st["version"] == "1.0.0", st
    assert st["author"] == "tuzhan", st
    assert st["provides"] == ["cocreation_projects"], st
    assert st["requires"] == [], "本插件不许声明 requires（避免级联下线 cocreation_focus）"
    assert sorted(st["tools"]) == ["glossary_manage", "project_manage"], st["tools"]
    assert st["hooks"].get("after_turn") == 1 and st["hooks"].get("context_provider") == 1, st
    assert st["hooks"].get("service") == 1 and st["hooks"].get("panel") == 1, st
    assert [panel["id"] for panel in st["panels"]] == ["overview"], st["panels"]

    client = _client()
    url = f"/api/plugins/{PLUGIN_NAME}/config"
    r = client.get(url)
    assert r.status_code == 200, r.text
    body = r.json()
    schema = body["config_schema"]
    assert [item["key"] for item in schema] == [
        "enabled", "auto_extract", "max_projects", "max_glossary_items",
        "drift_threshold"], schema
    assert [item["label"] for item in schema] == [
        "启用共创项目档案与防跑偏", "轮后自动识别拍板设定与跑偏信号",
        "最多保留项目数", "单项目最多词典词条数",
        "防跑偏连续偏离提醒阈值（轮）"], schema
    assert [item["type"] for item in schema] == [
        "boolean", "boolean", "number", "number", "number"], schema
    assert body["values"] == {
        "enabled": True, "auto_extract": True, "max_projects": 20,
        "max_glossary_items": 100, "drift_threshold": 3}, body["values"]
    assert body["defaults"] == body["values"]
    # 数值项边界必须与实现清单一致（min/max/step 直接决定管理面板控件的范围）
    numbers = {item["key"]: item for item in schema if item["type"] == "number"}
    assert (numbers["max_projects"]["min"], numbers["max_projects"]["max"],
            numbers["max_projects"]["step"]) == (5, 50, 5), numbers["max_projects"]
    assert (numbers["max_glossary_items"]["min"], numbers["max_glossary_items"]["max"],
            numbers["max_glossary_items"]["step"]) == (20, 300, 10), \
        numbers["max_glossary_items"]
    assert (numbers["drift_threshold"]["min"], numbers["drift_threshold"]["max"],
            numbers["drift_threshold"]["step"]) == (2, 8, 1), numbers["drift_threshold"]

    # 合法写入立刻生效（config 实时读盘，不重载插件）
    assert _set_config(max_projects=10, drift_threshold=2) == {
        "enabled": True, "auto_extract": True, "max_projects": 10,
        "max_glossary_items": 100, "drift_threshold": 2}
    assert projects.ctx.config.get("max_projects") == 10
    assert projects.ctx.config.get("drift_threshold") == 2

    # 非法值被 schema 拦下，且不写半份配置
    for bad in ({"max_projects": 4}, {"max_projects": 55},
                {"max_glossary_items": 10}, {"max_glossary_items": 310},
                {"drift_threshold": 1}, {"drift_threshold": 9},
                {"enabled": "yes"}, {"nope": 1}):
        resp = client.put(url, json={"values": bad})
        assert resp.status_code == 400, f"{bad} 应被拒绝：{resp.status_code} {resp.text}"
    assert projects.ctx.config.get("max_projects") == 10, "被拒绝的写入不该生效"


# --------------------------------------------------------------------------- #
# 2) project_manage 生命周期 + 容量淘汰
# --------------------------------------------------------------------------- #


async def test_project_manage_lifecycle(projects) -> None:
    """create / switch / 拍板 / 否决 / 待定 / 解决 / 收档 / 超上限淘汰。"""
    # 2.1) 工具注册参数（实现清单逐项要求）
    for name in ("project_manage", "glossary_manage"):
        tool = ToolRegistry.get(name)
        assert tool is not None, name
        assert tool.owner == PLUGIN_NAME, (name, tool.owner)
        assert tool.category == "write", (name, tool.category)
        assert tool.danger_level == "normal", (name, tool.danger_level)
        assert tool.needs_confirm is False, (name, tool.needs_confirm)
        assert tool.input_schema.get("type") == "object", (name, tool.input_schema)

    # 2.2) 非法 action / 缺必填参数一律 tool_failure（不是异常、不是「静默成功」）
    r = await _run_tool("project_manage", action="nope")
    assert not r.ok and "action" in r.error, r.error
    r = await _run_tool("project_manage", action="create", name="只有名字")
    assert not r.ok and "goal" in r.error, r.error
    r = await _run_tool("project_manage", action="create", goal="只有目标")
    assert not r.ok and "name" in r.error, r.error
    assert _state(projects) == {}, "非法调用不该写档案"

    # 2.3) create：新建并设为活跃
    r = await _run_tool("project_manage", action="create",
                        name="阿菟成长手账", goal="把成长线写成三十章的第一人称手账")
    assert r.ok, r.error
    assert "阿菟成长手账" in r.output and "当前活跃" in r.output, r.output
    project = _active(projects)
    assert project["name"] == "阿菟成长手账", project
    assert project["goal"] == "把成长线写成三十章的第一人称手账", project
    assert len(project["id"]) == 8, project
    assert "成长" in project["keywords"], project["keywords"]
    assert project["drift_streak"] == 0 and project["last_drift_reason"] == "", project
    assert project["decisions"] == [] and project["glossary"] == [], project
    # 数据真的落在插件私有 kv 的 state 键上（按 user_id 隔离）
    assert projects.ctx.storage.full_key("state") == STORAGE_KEY
    assert user_state_repo.kv_get(UID, STORAGE_KEY), "档案应写进 plugin:cocreation_projects:state"
    assert user_state_repo.kv_get(OTHER_UID, STORAGE_KEY) is None, "别的用户不该看到档案"
    first_id = project["id"]

    # 2.4) 第二个项目 + 按 id / 按名字切换
    r = await _run_tool("project_manage", action="create",
                        name="雨天短篇", goal="写一个只在下雨天发生的短篇")
    assert r.ok, r.error
    second_id = _active(projects)["id"]
    r = await _run_tool("project_manage", action="switch", project_id=first_id)
    assert r.ok and _active(projects)["id"] == first_id, r.output
    r = await _run_tool("project_manage", action="switch", name="雨天短篇")
    assert r.ok and _active(projects)["id"] == second_id, r.output
    r = await _run_tool("project_manage", action="switch", name="不存在的项目")
    assert not r.ok and "没找到" in r.error, r.error
    # 切回第一个项目继续做后续断言
    assert (await _run_tool("project_manage", action="switch", name="阿菟成长手账")).ok

    # 2.5) 拍板 / 否决 / 待定（item 必填）
    r = await _run_tool("project_manage", action="add_decision",
                        item="第一人称视角不换", reason="用户拍的")
    assert r.ok and "第一人称视角不换" in r.output, r.output
    r = await _run_tool("project_manage", action="add_rejected", item="改成第三人称全知视角")
    assert r.ok and "改成第三人称全知视角" in r.output, r.output
    r = await _run_tool("project_manage", action="add_question", item="每章要不要附日期")
    assert r.ok, r.error
    for action in ("add_decision", "add_rejected", "add_question"):
        bad = await _run_tool("project_manage", action=action)
        assert not bad.ok and "item" in bad.error, (action, bad.error)

    project = _active(projects)
    assert [entry["text"] for entry in project["decisions"]] == ["第一人称视角不换"], project
    assert project["decisions"][0]["reason"] == "用户拍的", project["decisions"]
    assert [entry["text"] for entry in project["rejected"]] == ["改成第三人称全知视角"], project
    questions = project["open_questions"]
    assert [entry["text"] for entry in questions] == ["每章要不要附日期"], questions
    assert len(questions[0]["id"]) == 8 and questions[0]["resolved_at"] == "", questions

    # 2.6) 拍板/待定去重：同一句话再说一次不堆第二条
    await _run_tool("project_manage", action="add_decision", item="第一人称视角不换")
    await _run_tool("project_manage", action="add_question", item="每章要不要附日期")
    project = _active(projects)
    assert len(project["decisions"]) == 1, project["decisions"]
    assert len(project["open_questions"]) == 1, project["open_questions"]

    # 2.7) resolve_question：按 id 与按文字片段两条路
    r = await _run_tool("project_manage", action="resolve_question", item=questions[0]["id"])
    assert r.ok and "还剩 0 条待定" in r.output, r.output
    project = _active(projects)
    assert project["open_questions"][0]["resolved_at"], project["open_questions"]
    assert not projects.module._open_questions(project), "已解决的不该再算待定"
    r = await _run_tool("project_manage", action="resolve_question", item="不存在的问题")
    assert not r.ok and "没有匹配" in r.error, r.error

    await _run_tool("project_manage", action="add_question", item="标题用不用副标题")
    r = await _run_tool("project_manage", action="resolve_question", item="副标题")
    assert r.ok, r.error
    assert not projects.module._open_questions(_active(projects))

    # 2.8) list / get
    r = await _run_tool("project_manage", action="list")
    assert r.ok and "共 2 个" in r.output and "[活跃]" in r.output, r.output
    r = await _run_tool("project_manage", action="get")
    assert r.ok and "阿菟成长手账" in r.output and "已拍板：第一人称视角不换" in r.output, r.output
    r = await _run_tool("project_manage", action="get", project_id=second_id)
    assert r.ok and "雨天短篇" in r.output, r.output

    # 2.9) archive：收起当前活跃项目、清空 active_project_id，档案本身保留
    r = await _run_tool("project_manage", action="archive")
    assert r.ok and "已收起" in r.output, r.output
    assert _state(projects)["active_project_id"] == "", _state(projects)
    assert len(_state(projects)["projects"]) == 2, "收档不等于删项目"
    r = await _run_tool("project_manage", action="get")
    assert not r.ok and "活跃项目" in r.error, r.error
    r = await _run_tool("project_manage", action="get", project_id=first_id)
    assert r.ok and "第一人称视角不换" in r.output, "收档后档案内容应原样还在"
    # 无活跃项目时依赖「当前项目」的 action 一律失败
    for action in ("add_decision", "add_rejected", "add_question",
                   "resolve_question", "archive", "reset_drift"):
        bad = await _run_tool("project_manage", action=action, item="x")
        assert not bad.ok and "活跃项目" in bad.error, (action, bad.error)

    # 2.10) 超 max_projects（=5）淘汰「非活跃且最旧」的项目
    _set_config(max_projects=5)
    for index in range(1, 7):
        projects.clock.now = projects.clock.now + timedelta(seconds=1)
        await _run_tool("project_manage", action="create",
                        name=f"项目{index:02d}", goal=f"第 {index} 个目标")
    state = _state(projects)
    names = [record["name"] for record in state["projects"].values()]
    assert len(names) == 5, names
    assert "阿菟成长手账" not in names and "雨天短篇" not in names, names
    assert "项目01" not in names, names
    assert names[-1] == "项目06", names
    assert state["active_project_id"], "活跃项目必须存在（不能被淘汰成空指针）"
    assert _active(projects)["name"] == "项目06", _active(projects)


# --------------------------------------------------------------------------- #
# 3) glossary_manage：增删改查 / 别名 / 去重 / 淘汰
# --------------------------------------------------------------------------- #


async def test_glossary_manage_crud_dedupe_and_eviction(projects) -> None:
    """词典五条路径 + 未激活项目拒绝 + 超 max_glossary_items 淘汰最旧词条。"""
    # 3.1) 没有活跃项目：任何 action 都是 tool_failure
    for action in ("upsert", "remove", "list"):
        r = await _run_tool("glossary_manage", action=action,
                            term="星光协议", definition="随便写")
        assert not r.ok and "活跃项目" in r.error, (action, r.error)
    r = await _run_tool("glossary_manage", action="nope")
    assert not r.ok and "action" in r.error, r.error

    await _run_tool("project_manage", action="create",
                    name="星海长篇", goal="写一部设定很硬的星海长篇")

    # 3.2) upsert 收录 + 别名（逗号/顿号/空格分隔）
    r = await _run_tool("glossary_manage", action="upsert", term="星光协议",
                        definition="每晚十点前互道晚安，不许熬夜赶稿",
                        aliases="星光约定， Star Pact 那条约定")
    assert r.ok and "星光协议" in r.output, r.output
    glossary = _active(projects)["glossary"]
    assert len(glossary) == 1, glossary
    entry = glossary[0]
    assert entry["term"] == "星光协议", entry
    assert entry["definition"] == "每晚十点前互道晚安，不许熬夜赶稿", entry
    assert entry["aliases"] == ["星光约定", "Star", "Pact", "那条约定"], entry["aliases"]
    assert entry["updated_at"], entry

    # 3.3) 同 term（大小写/空白归一）是更新而不是新增
    projects.clock.now = projects.clock.now + timedelta(minutes=5)
    r = await _run_tool("glossary_manage", action="upsert", term=" 星光协议 ",
                        definition="每晚十点前互道晚安（改口：十一点前也行）")
    assert r.ok, r.error
    glossary = _active(projects)["glossary"]
    assert len(glossary) == 1, glossary
    assert glossary[0]["definition"] == "每晚十点前互道晚安（改口：十一点前也行）", glossary[0]
    assert glossary[0]["aliases"] == ["星光约定", "Star", "Pact", "那条约定"], \
        "没给新别名时不该清空旧别名"
    assert glossary[0]["updated_at"] > entry["updated_at"], glossary[0]

    # 3.4) list 回执包含词条与别名
    r = await _run_tool("glossary_manage", action="list")
    assert r.ok and "星光协议" in r.output and "别名" in r.output, r.output

    # 3.5) 别名命中：service / provider 都能认出别名
    hits = projects.service.match_glossary(UID, "今晚还按 Star 来吗")
    assert [item["term"] for item in hits] == ["星光协议"], hits
    assert projects.service.match_glossary(UID, "今天天气不错") == [], "零命中应返回空列表"

    # 3.6) remove：删得掉、删不到时失败、参数缺失时失败
    assert (await _run_tool("glossary_manage", action="upsert", term="底色",
                            definition="偏冷灰的低饱和")).ok
    r = await _run_tool("glossary_manage", action="remove", term="底色")
    assert r.ok and "底色" in r.output, r.output
    assert [item["term"] for item in _active(projects)["glossary"]] == ["星光协议"]
    r = await _run_tool("glossary_manage", action="remove", term="底色")
    assert not r.ok and "没有" in r.error, r.error
    r = await _run_tool("glossary_manage", action="remove")
    assert not r.ok and "term" in r.error, r.error
    r = await _run_tool("glossary_manage", action="upsert", term="空释义")
    assert not r.ok and "definition" in r.error, r.error

    # 3.7) 超 max_glossary_items（=20）按 updated_at 淘汰最旧词条
    _set_config(max_glossary_items=20)
    for index in range(1, 22):
        projects.clock.now = projects.clock.now + timedelta(seconds=1)
        r = await _run_tool("glossary_manage", action="upsert",
                            term=f"术语{index:02d}", definition=f"第 {index} 个词的意思")
        assert r.ok, (index, r.error)
    glossary = _active(projects)["glossary"]
    assert len(glossary) == 20, f"应被压到上限 20 条：{len(glossary)}"
    terms = [item["term"] for item in glossary]
    # 最旧的两条（早期收录的「星光协议」与最早的「术语01」）先被淘汰
    assert "星光协议" not in terms and "术语01" not in terms, terms
    assert "术语02" in terms and "术语21" in terms, terms


# --------------------------------------------------------------------------- #
# 4) Service 只读查询 + 不依赖 cocreation_focus
# --------------------------------------------------------------------------- #


async def test_service_readonly_and_independent_from_cocreation_focus(projects) -> None:
    """``ctx.service`` 四个只读方法可用；禁用 ``cocreation_focus`` 后本插件照样加载。"""
    await _run_tool("project_manage", action="create",
                    name="雨夜长篇", goal="写一个雨夜相遇的长篇")
    await _run_tool("project_manage", action="add_decision", item="不开车，只走路")
    await _run_tool("glossary_manage", action="upsert", term="雨线",
                    definition="只在雨夜推进的那条感情线", aliases="雨天线")

    service = projects.service
    assert isinstance(service, projects.module.CocreationProjectsService), service
    assert plugctx.service_registry().get(PLUGIN_NAME) == PLUGIN_NAME, \
        plugctx.service_registry()
    assert plugctx.service_provider(PLUGIN_NAME) == PLUGIN_NAME
    assert plugctx.plugin_provided_services(PLUGIN_NAME) == [PLUGIN_NAME]

    # 4.1) 四个方法都在且是结构化返回（不是字符串回执）
    active = service.get_active_project(UID)
    assert active["name"] == "雨夜长篇" and active["goal"] == "写一个雨夜相遇的长篇", active
    projects_list = service.list_projects(UID)
    assert len(projects_list) == 1 and projects_list[0]["active"] is True, projects_list
    assert projects_list[0]["decisions"] == 1 and projects_list[0]["glossary"] == 1, \
        projects_list[0]
    hits = service.match_glossary(UID, "这条雨天线要不要提前？")
    assert [item["term"] for item in hits] == ["雨线"], hits
    drift = service.get_drift_status(UID)
    assert drift == {"active": True, "streak": 0, "reason": "",
                     "threshold": 3, "drifting": False}, drift

    # 4.2) 只读语义：服务没有写入口，且返回的是拷贝
    for forbidden in ("record", "create_project", "add_decision", "set_project"):
        assert not hasattr(service, forbidden), forbidden
    active["goal"] = "被外部改掉了"
    assert service.get_active_project(UID)["goal"] == "写一个雨夜相遇的长篇", "服务返回拷贝"

    # 4.3) 其它用户互不可见
    assert service.get_active_project(OTHER_UID) is None
    assert service.list_projects(OTHER_UID) == []
    assert service.get_drift_status(OTHER_UID)["active"] is False

    # 4.4) 不依赖 cocreation_focus：manifest 无 requires，禁用后仍能加载并对外提供
    source = loader.resolve_plugin_source(PLUGIN_NAME)
    assert source is not None and loader._declared_requires(source) == [], \
        "本插件不许声明 requires"

    assert loader.set_disabled("cocreation_focus", True) is True
    try:
        assert "cocreation_focus" in loader._load_disabled(), loader._load_disabled()
        assert PLUGIN_NAME not in loader._load_disabled(), "本插件不该被连带禁用"
        loader.unload_plugin(PLUGIN_NAME)
        assert loader.load_plugin(PLUGIN_DIR) == PLUGIN_NAME, \
            f"禁用 cocreation_focus 后本插件必须照样加载: " \
            f"{loader.plugin_states().get(PLUGIN_NAME)}"
        st = loader.plugin_states()[PLUGIN_NAME]
        assert st["loaded"] and not st["error"], st
        assert st["requires"] == [], st
        # 重新加载后仍是同一份数据（模块级 _CTX 换了新对象，档案不变）
        reloaded = plugctx.PluginContext("probe_consumer", None).service(PLUGIN_NAME)
        assert reloaded.get_active_project(UID)["name"] == "雨夜长篇"
        assert ToolRegistry.get("project_manage").owner == PLUGIN_NAME
        assert len(plugctx.plugin_context_providers(PLUGIN_NAME)) == 1
    finally:
        loader.set_disabled("cocreation_focus", False)


# --------------------------------------------------------------------------- #
# 5) on_after_turn + context_provider
# --------------------------------------------------------------------------- #


async def test_after_turn_and_context_provider(projects) -> None:
    """无项目/零命中 → None；词典精准注入；跑偏达阈值提醒；回正与 reset 清零。"""
    provider = projects.provider

    # 5.1) 还没有活跃项目：任何输入都不出声（零额外 token），钩子也不写任何东西
    assert provider.provide(UID, DRIFT_TEXT) is None
    _turn(projects, DRIFT_TEXT)
    assert _state(projects) == {}, "无活跃项目时不该沉淀"

    await _run_tool("project_manage", action="create",
                    name="星海长篇", goal="写一部把星海写实的硬设定长篇")
    await _run_tool("glossary_manage", action="upsert", term="星光协议",
                    definition="每晚十点前互道晚安，不许熬夜赶稿",
                    aliases="星光约定")

    # 5.2) 有条目但这一轮什么都没命中 → 仍然 None
    assert provider.provide(UID, "今天工作好累啊") is None
    assert provider.provide(UID, "") is None, "空文本不该扫一遍档案"
    assert provider.provide(UID, "   ") is None

    # 5.3) 命中概念词典：精准注入当初那个意思（吃书防线）
    hint = provider.provide(UID, "今晚还按星光约定来吗")
    assert isinstance(hint, str) and hint.strip(), hint
    assert "星光协议" in hint and "每晚十点前互道晚安，不许熬夜赶稿" in hint, hint
    assert "硬设定长篇" not in hint, "没命中项目线索时不该把整个档案塞进来"
    assert "upsert" not in hint and "glossary" not in hint, "提示里不许出现内部字段名"

    # 5.4) 命中项目名 / 关键词 / 设定类词：注入目标与最近拍板/否决/待定
    await _run_tool("project_manage", action="add_decision", item="不用魔法，全用硬科幻道具")
    await _run_tool("project_manage", action="add_rejected", item="加入超能力主角")
    await _run_tool("project_manage", action="add_question", item="时间线要不要跨代")
    archive_hint = provider.provide(UID, "星海长篇的设定现在怎么样")
    assert archive_hint and "写一部把星海写实的硬设定长篇" in archive_hint, archive_hint
    assert "不用魔法，全用硬科幻道具" in archive_hint, archive_hint
    assert "加入超能力主角" in archive_hint, archive_hint
    assert "时间线要不要跨代" in archive_hint, archive_hint

    # 5.5) 轮后拍板 / 否决沉淀（明确线索词）+ 同一句不堆第二条
    _turn(projects, "世界观就这么定了，双星系统")
    _turn(projects, "否决这个：让主角失忆")
    project = _active(projects)
    assert "世界观就这么定了，双星系统" in [e["text"] for e in project["decisions"]], project
    assert "否决这个：让主角失忆" in [e["text"] for e in project["rejected"]], project
    _turn(projects, "世界观就这么定了，双星系统")
    assert len(_active(projects)["decisions"]) == 2, _active(projects)["decisions"]

    # 5.6) mock 轮 / auto_extract=False / enabled=False 三条闸门都跳过
    before = _active(projects)["drift_streak"]
    _turn(projects, DRIFT_TEXT, mock=True)
    assert _active(projects)["drift_streak"] == before, "mock 轮不该沉淀"
    _set_config(auto_extract=False)
    _turn(projects, DRIFT_TEXT)
    assert _active(projects)["drift_streak"] == before, "auto_extract=False 不该沉淀"
    _set_config(auto_extract=True, enabled=False)
    _turn(projects, DRIFT_TEXT)
    assert _active(projects)["drift_streak"] == before, "enabled=False 不该沉淀"
    assert provider.provide(UID, "星海长篇的设定现在怎么样") is None, "禁用后 provider 也不出声"
    _set_config(enabled=True)

    # 5.7) 连续跑偏达 drift_threshold（=3）→ 守护提醒；未达阈值时不出声
    _set_config(drift_threshold=3)
    _turn(projects, "先不管原来的设定，出差分线")
    assert provider.provide(UID, "嗯") is None, "1 轮还没到阈值，不该花 token"
    _turn(projects, "顺便再加个新线：反派视角")
    assert provider.provide(UID, "嗯") is None, "2 轮还没到阈值"
    _turn(projects, "干脆重写成三部曲")
    status = projects.service.get_drift_status(UID)
    assert status["streak"] == 3 and status["drifting"] is True, status
    assert status["reason"] == "干脆重写成三部曲", status
    guard = provider.provide(UID, "嗯")
    assert guard and "连续 3 轮偏离" in guard, guard
    assert "写一部把星海写实的硬设定长篇" in guard, "提醒里要给出原定目标"
    assert "project_manage" in guard, "提醒里要给出确认改向的出口"

    # 5.8) 命中项目线索 / 词典词条（未命中跑偏线索）→ 每轮回落一格
    _turn(projects, "星海长篇的主线还是得收一收")
    assert _active(projects)["drift_streak"] == 2, _active(projects)["drift_streak"]
    _turn(projects, "星光协议这条别忘")
    assert _active(projects)["drift_streak"] == 1, _active(projects)["drift_streak"]

    # 5.9) 回正线索 → 直接清零
    _turn(projects, RECENTER_TEXT)
    assert _active(projects)["drift_streak"] == 0, _active(projects)["drift_streak"]
    assert _active(projects)["last_drift_reason"] == ""
    assert provider.provide(UID, "嗯") is None

    # 5.10) reset_drift 工具也能清零
    _turn(projects, "突发奇想换个方向：写成剧本")
    assert _active(projects)["drift_streak"] == 1
    r = await _run_tool("project_manage", action="reset_drift")
    assert r.ok and "清零" in r.output, r.output
    assert _active(projects)["drift_streak"] == 0

    # 5.11) 按 user_id 隔离：别的用户命中不了这份档案
    assert provider.provide(OTHER_UID, "星海长篇的设定现在怎么样") is None

    # 5.12) 接进真实 L3 装配：非临时轮注入一条 system，临时轮一律不接
    assembler = UnifiedContextAssembler()
    providers = plugctx.plugin_context_providers(PLUGIN_NAME)
    turn = SimpleNamespace(user_id=UID, text="星海长篇的设定现在怎么样",
                           ephemeral=False, plugin_providers=providers, messages=[])
    assembler._inject_plugin_provider_context(turn)
    assert len(turn.messages) == 1 and turn.messages[0]["role"] == "system", turn.messages
    assert "星海长篇" in turn.messages[0]["content"], turn.messages

    ephemeral_turn = SimpleNamespace(
        user_id=UID, text="星海长篇的设定现在怎么样", ephemeral=True,
        plugin_providers=assembler._plugin_context_providers(ephemeral=True), messages=[])
    assert ephemeral_turn.plugin_providers == [], "临时轮不该拿到任何 provider"
    assembler._inject_plugin_provider_context(ephemeral_turn)
    assert ephemeral_turn.messages == [], "临时轮不该注入插件语境"

    # 5.13) 钩子内部异常绝不冒泡（旁路不许拖垮已经提交的轮次）
    original_save = projects.module._save_state
    projects.module._save_state = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
    try:
        _turn(projects, "先不管原来的设定，再开一条线")  # 不应抛异常
    finally:
        projects.module._save_state = original_save


# --------------------------------------------------------------------------- #
# 6) 管理面板
# --------------------------------------------------------------------------- #


async def test_render_panel_shows_archive_glossary_and_drift(projects) -> None:
    """``render_panel`` 返回 list 形态、无 error，展示目标/拍板/词典/跑偏状态。"""
    spec = plugctx.panel_specs(PLUGIN_NAME)
    assert len(spec) == 1 and spec[0].id == "overview", spec
    assert spec[0].kind == "list" and spec[0].title == "共创项目与词典", spec
    assert spec[0].description == "当前活跃共创项目档案、概念词典与防跑偏状态", spec

    # 6.1) 空档案也是一块「正常但空」的面板（不是 error）
    empty = await plugctx.render_panel(PLUGIN_NAME, "overview")
    assert empty is not None, "面板应已登记"
    assert empty["ok"] is True and empty["error"] == "", empty
    assert empty["kind"] == "list" and len(empty["items"]) == 1, empty
    assert "还没有进行中的共创项目" in empty["items"][0]["title"], empty["items"]

    await _run_tool("project_manage", action="create",
                    name="星海长篇", goal="写一部把星海写实的硬设定长篇")
    await _run_tool("project_manage", action="add_decision", item="不用魔法，全用硬科幻道具")
    await _run_tool("project_manage", action="add_question", item="时间线要不要跨代")
    await _run_tool("glossary_manage", action="upsert", term="星光协议",
                    definition="每晚十点前互道晚安", aliases="星光约定")

    payload = await plugctx.render_panel(PLUGIN_NAME, "overview")
    assert payload["ok"] is True and payload["error"] == "", payload
    assert payload["kind"] == "list", payload
    titles = [item["title"] for item in payload["items"]]
    assert any("目标「星海长篇」" in title for title in titles), titles
    assert any("已拍板：不用魔法" in title for title in titles), titles
    assert any("待定：时间线要不要跨代" in title for title in titles), titles
    assert any("词典·星光协议" in title for title in titles), titles
    assert any("跑偏守护" in title for title in titles), titles
    goal_item = next(item for item in payload["items"] if "目标「星海长篇」" in item["title"])
    assert goal_item["subtitle"] == "写一部把星海写实的硬设定长篇", goal_item
    glossary_item = next(item for item in payload["items"] if "词典·星光协议" in item["title"])
    assert glossary_item["subtitle"] == "每晚十点前互道晚安", glossary_item

    # 6.2) 面板只读当前用户（别人的档案不该串进来）
    userdb.db.ensure_user(OTHER_UID)
    other_token = current_user_id.set(OTHER_UID)
    try:
        created = await _run_tool("project_manage", action="create",
                                  name="别人的项目", goal="不该出现在这块面板里")
        assert created.ok, created.error
    finally:
        current_user_id.reset(other_token)
    payload = await plugctx.render_panel(PLUGIN_NAME, "overview")
    assert all("别人的项目" not in item["title"] for item in payload["items"]), payload["items"]
    assert any("目标「星海长篇」" in item["title"] for item in payload["items"]), payload["items"]

    # 6.3) 未登记的面板 id → None（不是 500）
    assert await plugctx.render_panel(PLUGIN_NAME, "nope") is None


# --------------------------------------------------------------------------- #
# 7) 卸载清理
# --------------------------------------------------------------------------- #


async def test_unload_removes_every_capability_but_keeps_archive() -> None:
    """``unload_plugin`` 之后工具/钩子/provider/面板/服务全摘掉，档案数据保留。"""
    if PLUGIN_NAME in loader.plugin_states():
        loader.unload_plugin(PLUGIN_NAME)
    loader._PLUGIN_STATE.pop(PLUGIN_NAME, None)
    loader._disabled_cache = None
    assert loader.load_plugin(PLUGIN_DIR) == PLUGIN_NAME, \
        loader.plugin_states().get(PLUGIN_NAME)

    userdb.db.ensure_user(UID)
    token = current_user_id.set(UID)
    try:
        await _run_tool("project_manage", action="create",
                        name="卸载前的项目", goal="这条要留下来")
        provider = plugctx.plugin_context_providers(PLUGIN_NAME)[0]
        assert ToolRegistry.get("project_manage") is not None
        assert ToolRegistry.get("glossary_manage") is not None
        assert plugctx._AFTER_TURN_HOOKS.get(PLUGIN_NAME)
        assert plugctx.panel_specs(PLUGIN_NAME)
        assert PLUGIN_NAME in plugctx.service_registry()
    finally:
        current_user_id.reset(token)

    assert loader.unload_plugin(PLUGIN_NAME) is True
    # 直接调用清理入口也必须幂等（重复卸载/重复清理不该抛错）
    assert plugctx.cleanup_plugin(PLUGIN_NAME) == []

    assert ToolRegistry.get("project_manage") is None, "工具应被移除"
    assert ToolRegistry.get("glossary_manage") is None, "工具应被移除"
    assert plugctx._AFTER_TURN_HOOKS.get(PLUGIN_NAME) is None, "after_turn 钩子应被移除"
    assert plugctx._BEFORE_TOOL_HOOKS.get(PLUGIN_NAME) is None
    assert plugctx._AFTER_TOOL_HOOKS.get(PLUGIN_NAME) is None
    assert plugctx.plugin_context_providers(PLUGIN_NAME) == [], "语境 provider 应被移除"
    assert all(item is not provider for item in plugctx.plugin_context_providers()), \
        "总览里也不该残留"
    assert plugctx.panel_specs(PLUGIN_NAME) == [], "面板应被移除"
    assert PLUGIN_NAME not in plugctx.service_registry(), "服务应被撤销"
    assert plugctx.plugin_provided_services(PLUGIN_NAME) == []
    assert MODULE_NAME not in sys.modules, "卸载要清掉插件模块缓存"
    assert PLUGIN_NAME not in loader.plugin_states(), "卸载后不该有插件状态"

    # 档案保留：卸载是「关掉插件」，不是「清空档案」——重新启用后项目还在。
    assert user_state_repo.kv_get(UID, STORAGE_KEY), "用户档案不该随卸载消失"
    assert loader.load_plugin(PLUGIN_DIR) == PLUGIN_NAME
    try:
        restored = plugctx.PluginContext("probe_consumer", None).service(PLUGIN_NAME)
        active = restored.get_active_project(UID)
        assert active is not None and active["name"] == "卸载前的项目", active
        assert active["goal"] == "这条要留下来", active
    finally:
        plugctx.cleanup_plugin(PLUGIN_NAME)
        loader.unload_plugin(PLUGIN_NAME)
        loader._PLUGIN_STATE.pop(PLUGIN_NAME, None)


if __name__ == "__main__":  # pragma: no cover - 手工单跑入口
    print("请用 pytest 运行：python -m pytest tests/test_cocreation_projects_plugin.py -q")
