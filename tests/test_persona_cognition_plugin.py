# -*- coding: utf-8 -*-
"""交互认知与节奏插件的回归（``plugins/persona_cognition/``）。

七组验收点，每组对应实现清单里的一条（不是顺手加的断言）：

1. **目录包能装能配**：以 ``kind == "package"`` 加载、``provides == ["persona_cognition"]``、
   五项 ``config_schema`` 齐备（含 ``select`` 的选项），
   ``/api/plugins/persona_cognition/config`` 读写走 schema 校验；
2. **反讨好红队**：``off`` 不注入、``always`` 必注入、``auto`` 按
   ``affection.dimensions_of`` 的**二元组信任度**决定（低信任度不注 / 达阈值注入），
   读信任度抛异常时回退 ``0`` 且不冒泡；
3. **节奏自适应**：连续短输入切到 ``brief`` 并注入简短建议、长输入切到 ``detailed``、
   显式「直接给结论」压过平均值、``adaptive_cadence=False`` 时既不再统计也不再注入；
4. **轮后提炼 + 工具增删改查**：``mock`` 轮 / 空 ``user_id`` / 无线索跳过，三类线索各
   沉淀一条并按归一化 note 去重；``impression_manage`` 的 list/add/update/remove 与
   非法入参一律 ``tool_failure``；超 ``max_impressions`` 按 ``updated_at`` 淘汰最旧；
5. **语境 provider 零成本**：零触发 / 空文本 / 空身份 / 禁用都返回 ``None``，命中时按
   关键词交叉与「你了解我吗」问句轻注入，单轮最多 3 条；接进
   ``UnifiedContextAssembler`` 后 ``ephemeral=True`` 不注入、``False`` 注入；
6. **服务与面板**：``ctx.service("persona_cognition")`` 三个只读方法可调用（拷贝语义），
   ``render_panel("persona_cognition", "impressions")`` 返回 ``list`` 形态、``ok=True``；
7. **卸载即摘干净**：``unload_plugin`` 之后工具、钩子、provider、面板、服务全不剩，
   而**用户沉淀的节奏与认知仍然留在 kv 里**（卸载是「关掉插件」，不是「清空记忆」）。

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

PLUGIN_NAME = "persona_cognition"
PLUGIN_DIR = ROOT / "plugins" / PLUGIN_NAME
MODULE_NAME = f"plugin_{PLUGIN_NAME}"
UID = "u_persona_cognition"
OTHER_UID = "u_persona_cognition_other"

#: 落地键（插件私有 kv 的命名空间必须真的长这样——本插件不许碰核心表）。
CADENCE_KEY = "plugin:persona_cognition:cadence"
IMPRESSIONS_KEY = "plugin:persona_cognition:impressions"

#: 固定基准时刻：``updated_at`` 与淘汰顺序都相对它算，避免跑在零点附近抖动。
BASE_TIME = datetime(2026, 6, 1, 10, 0, 0)

#: 连续短输入（每句都远低于「平均 ≤24 字」阈值，且不含任何显式诉求线索）。
SHORT_TURNS = ("嗯", "好的", "行", "可以", "嗯嗯", "对", "知道了", "就这样")

#: 长输入的一块原料（不含任何「要求简短 / 要求详述 / 认知线索」词，纯篇幅）。
LONG_FILLER = "今天把方案的前后关系又捋了一遍，顺带把上次那个细节也补上了。"
LONG_TEXT = LONG_FILLER * 5

#: 一句普通闲聊（不含任何线索词，用来验证「零触发」）。
PLAIN_TEXT = "今天工作好累"

#: 讨论方案的一句话（红队注入的触发条件只与信任度/模式有关，与这句话无关）。
PLAN_TEXT = "帮我看看这个方案有没有问题"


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
def cognition(monkeypatch):
    """加载真实目录包 ``plugins/persona_cognition/``，并钉住用户与可控时钟。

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
    ticks = {"n": 0}

    def _clock() -> datetime:
        ticks["n"] += 1
        return BASE_TIME + timedelta(seconds=ticks["n"])

    monkeypatch.setattr(module, "_now", _clock)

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
            hooks=hooks,
            provider=providers[0],
            service=plugctx.PluginContext("probe_consumer", None).service(PLUGIN_NAME),
        )
    finally:
        current_user_id.reset(token)
        plugctx.cleanup_plugin(PLUGIN_NAME)
        loader.unload_plugin(PLUGIN_NAME)
        loader._PLUGIN_STATE.pop(PLUGIN_NAME, None)


async def _run_tool(tool_name: str, /, **args):
    """按工具注册表执行一次工具（走真实的 ``FunctionTool.execute`` 路径）。"""
    tool = ToolRegistry.get(tool_name)
    assert tool is not None, f"工具未注册: {tool_name}"
    return await tool.execute(args)


def _turn(text: str, *, user_id: str = UID, mock: bool = False) -> None:
    """跑一轮 after_turn（等价于「这一轮真的提交完了」）。"""
    summary = plugctx.TurnSummary(
        user_id=user_id,
        turn_id="t_persona_cognition",
        text=text,
        reply="（回复）",
        persona_name="菟菚",
        committed_at=BASE_TIME.isoformat(),
        mock=mock,
    )
    for hook in list(plugctx._AFTER_TURN_HOOKS.get(PLUGIN_NAME, [])):
        hook(summary)


def _cadence(cognition, user_id: str = UID) -> dict:
    """插件落地的节奏画像（直接读插件私有 kv，验证的是磁盘形态而不是内存副本）。"""
    return dict(cognition.ctx.storage.get(user_id, "cadence", {}) or {})


def _impressions(cognition, user_id: str = UID) -> list[dict]:
    """插件落地的认知清单（同上）。"""
    return list(cognition.ctx.storage.get(user_id, "impressions", []) or [])


def _notes(impressions: list[dict]) -> list[str]:
    return [entry["note"] for entry in impressions]


# --------------------------------------------------------------------------- #
# 1) 目录包加载 + 配置 API
# --------------------------------------------------------------------------- #


def test_package_loads_as_package_and_config_api(cognition) -> None:
    """``kind == "package"``、provides / 钩子 / 面板登记齐全；配置读写走 schema 校验。"""
    st = loader.plugin_states()[PLUGIN_NAME]
    assert st["kind"] == "package", st
    assert st["loaded"] and not st["error"], st
    assert st["display_name"] == "交互认知与节奏", st
    assert st["version"] == "1.0.0", st
    assert st["author"] == "tuzhan", st
    assert st["provides"] == ["persona_cognition"], st
    assert st["requires"] == [], st
    assert sorted(st["tools"]) == ["impression_manage"], st["tools"]
    assert st["hooks"].get("after_turn") == 1 and st["hooks"].get("context_provider") == 1, st
    assert st["hooks"].get("service") == 1 and st["hooks"].get("panel") == 1, st
    assert [panel["id"] for panel in st["panels"]] == ["impressions"], st["panels"]
    assert st["panels"][0]["title"] == "她眼中的你", st["panels"]
    assert st["panels"][0]["kind"] == "list", st["panels"]
    assert len(st["config_schema"]) == 5, st["config_schema"]

    client = _client()
    url = f"/api/plugins/{PLUGIN_NAME}/config"
    r = client.get(url)
    assert r.status_code == 200, r.text
    body = r.json()
    schema = body["config_schema"]
    assert [item["key"] for item in schema] == [
        "enabled", "contrarian_mode", "contrarian_trust_threshold",
        "adaptive_cadence", "max_impressions"], schema
    assert [item["label"] for item in schema] == [
        "启用交互认知与节奏自适应", "反讨好红队模式", "自动开启红队所需信任度",
        "启用输入节奏自适应", "最多保留“她眼中的你”条数"], schema
    assert [item["type"] for item in schema] == [
        "boolean", "select", "number", "boolean", "number"], schema
    assert body["values"] == {
        "enabled": True, "contrarian_mode": "auto", "contrarian_trust_threshold": 50,
        "adaptive_cadence": True, "max_impressions": 30}, body["values"]
    assert body["defaults"] == body["values"]

    # select 的三个选项（顺序即管理面板里的下拉顺序）
    mode = [item for item in schema if item["key"] == "contrarian_mode"][0]
    assert [opt["value"] for opt in mode["options"]] == ["auto", "always", "off"], mode
    assert [opt["label"] for opt in mode["options"]] == [
        "按信任度自动开启", "始终开启", "关闭"], mode
    assert mode["default"] == "auto", mode

    # 数值项边界必须与实现清单一致（min/max/step 直接决定管理面板控件的范围）
    numbers = {item["key"]: item for item in schema if item["type"] == "number"}
    assert (numbers["contrarian_trust_threshold"]["min"],
            numbers["contrarian_trust_threshold"]["max"],
            numbers["contrarian_trust_threshold"]["step"]) == (0, 100, 5), \
        numbers["contrarian_trust_threshold"]
    assert (numbers["max_impressions"]["min"], numbers["max_impressions"]["max"],
            numbers["max_impressions"]["step"]) == (5, 100, 5), numbers["max_impressions"]

    # 合法写入立刻生效（config 实时读盘，不重载插件）
    assert _set_config(contrarian_mode="always", contrarian_trust_threshold=80,
                       max_impressions=10) == {
        "enabled": True, "contrarian_mode": "always", "contrarian_trust_threshold": 80,
        "adaptive_cadence": True, "max_impressions": 10}
    assert cognition.ctx.config.get("contrarian_mode") == "always"
    assert cognition.ctx.config.get("max_impressions") == 10

    # 非法值被 schema 拦下，且不写半份配置
    for bad in ({"contrarian_mode": "sometimes"}, {"contrarian_trust_threshold": -1},
                {"contrarian_trust_threshold": 101}, {"max_impressions": 4},
                {"max_impressions": 101}, {"enabled": "yes"}, {"nope": 1}):
        resp = client.put(url, json={"values": bad})
        assert resp.status_code == 400, f"{bad} 应被拒绝：{resp.status_code} {resp.text}"
    assert cognition.ctx.config.get("max_impressions") == 10, "被拒绝的写入不该生效"


# --------------------------------------------------------------------------- #
# 2) 反讨好红队：off / always / auto + 信任度
# --------------------------------------------------------------------------- #


def test_contrarian_modes_follow_trust(cognition, monkeypatch) -> None:
    """``off`` 不注入、``always`` 必注入、``auto`` 按 ``dimensions_of`` 的二元组信任度。"""
    from backend.core import affection

    state = {"trust": 0}
    calls: list[str] = []

    def _fake_dimensions(user_id):
        """假的权威入口：必须返回 ``(trust, intimacy)`` 二元组（不是 dict）。"""
        calls.append(user_id)
        return state["trust"], 30

    monkeypatch.setattr(affection, "dimensions_of", _fake_dimensions)
    provider = cognition.provider

    # 2.1) off：信任度再高也不注入，服务也报「未开启」
    _set_config(contrarian_mode="off")
    state["trust"] = 100
    assert provider.provide(UID, PLAN_TEXT) is None
    assert cognition.service.is_contrarian_active(UID) is False

    # 2.2) always：不看信任度（此时信任度是 0），仍然必注入
    _set_config(contrarian_mode="always")
    state["trust"] = 0
    hint = provider.provide(UID, PLAN_TEXT)
    assert isinstance(hint, str) and hint.strip(), hint
    assert "反讨好红队" in hint, hint
    assert cognition.service.is_contrarian_active(UID) is True

    # 2.3) auto + 低信任度 → 不注入（返回 None，不是空串）
    _set_config(contrarian_mode="auto", contrarian_trust_threshold=50)
    state["trust"] = 49
    assert provider.provide(UID, PLAN_TEXT) is None
    assert cognition.service.is_contrarian_active(UID) is False

    # 2.4) auto + 达阈值 → 注入
    state["trust"] = 50
    hint = provider.provide(UID, PLAN_TEXT)
    assert isinstance(hint, str) and "反讨好红队" in hint, hint
    assert cognition.service.is_contrarian_active(UID) is True
    assert calls and calls[-1] == UID, f"必须走 dimensions_of 这条权威路径: {calls}"

    # 2.5) 阈值可调：调高到 80 之后同一个信任度（50）就不再开红队
    _set_config(contrarian_trust_threshold=80)
    assert provider.provide(UID, PLAN_TEXT) is None
    state["trust"] = 80
    assert "反讨好红队" in provider.provide(UID, PLAN_TEXT)
    _set_config(contrarian_trust_threshold=50)

    # 2.6) 读信任度抛异常 → 回退 0（不开启），且绝不冒泡到 provider 之外
    def _boom(user_id):
        raise RuntimeError("db down")

    monkeypatch.setattr(affection, "dimensions_of", _boom)
    assert provider.provide(UID, PLAN_TEXT) is None
    assert cognition.service.is_contrarian_active(UID) is False

    # 2.7) 空身份：always 也不注入（没有「他」就没有对她的权衡）
    monkeypatch.setattr(affection, "dimensions_of", _fake_dimensions)
    _set_config(contrarian_mode="always")
    assert provider.provide("", PLAN_TEXT) is None


# --------------------------------------------------------------------------- #
# 3) 节奏自适应
# --------------------------------------------------------------------------- #


def test_adaptive_cadence_switches_brief_and_detailed(cognition) -> None:
    """短输入 → ``brief`` 并注入简短建议；长输入 → ``detailed``；显式诉求压过平均值。"""
    provider = cognition.provider

    # 3.1) 零历史：默认 balanced，且不注入任何提示（零额外 token）
    assert cognition.service.get_cadence(UID)["style"] == "balanced"
    assert provider.provide(UID, "在吗") is None

    # 3.2) 连续 8 轮短输入 → brief（平均字数 ≤ 24）
    for text in SHORT_TURNS:
        _turn(text)
    cadence = _cadence(cognition)
    assert cadence["style"] == "brief", cadence
    assert len(cadence["window"]) == 8, cadence
    assert cognition.service.get_cadence(UID)["avg_chars"] <= 24
    hint = provider.provide(UID, "在吗")
    assert isinstance(hint, str) and "压短" in hint, hint

    # 3.3) 显式要求详述 → detailed（即使窗口里还全是很短的句子）
    _turn("展开细说")
    assert _cadence(cognition)["style"] == "detailed", _cadence(cognition)
    hint = provider.provide(UID, "在吗")
    assert isinstance(hint, str) and "详细" in hint, hint

    # 3.4) 连续长输入 → detailed（走平均值路径，且窗口只留最近 8 轮）
    for _ in range(8):
        _turn(LONG_TEXT)
    cadence = _cadence(cognition)
    assert cadence["style"] == "detailed", cadence
    assert len(cadence["window"]) == 8, cadence
    assert cognition.service.get_cadence(UID)["avg_chars"] >= 120
    assert all(stat["chars"] >= 120 for stat in cadence["window"]), cadence["window"]

    # 3.5) 长输入里显式要求「直接给结论」→ brief（显式线索压过平均值）
    _turn(LONG_TEXT + "直接给结论，别铺垫。")
    assert _cadence(cognition)["style"] == "brief", _cadence(cognition)
    assert "压短" in provider.provide(UID, "在吗")

    # 3.6) balanced 档不注入（既不算短也不算长）
    for _ in range(8):
        _turn(LONG_FILLER * 2)  # 平均 60 字：正好夹在 24 与 120 之间
    assert _cadence(cognition)["style"] == "balanced", _cadence(cognition)
    assert provider.provide(UID, "在吗") is None

    # 3.7) adaptive_cadence=False：既不再统计，也不再注入
    _set_config(adaptive_cadence=False)
    before = _cadence(cognition)["window"]
    _turn("嗯")
    assert _cadence(cognition)["window"] == before, "关掉之后不该再统计"
    assert provider.provide(UID, "在吗") is None

    # 3.8) 关掉统计不影响已有的节奏画像（数据不删，重开即可继续用）
    _set_config(adaptive_cadence=True)
    assert cognition.service.get_cadence(UID)["style"] == "balanced"


# --------------------------------------------------------------------------- #
# 4) 轮后提炼 + impression_manage 增删改查 + 淘汰
# --------------------------------------------------------------------------- #


async def test_after_turn_extracts_and_tool_crud(cognition) -> None:
    """``mock`` 轮跳过；三类线索各沉淀一条；工具全路径 + 非法入参 + 超限淘汰。"""
    # 4.1) mock 轮（没有模型的降级回复）不沉淀：那一刻她并没有真的知道什么
    _turn("我习惯睡前喝热牛奶", mock=True)
    assert _impressions(cognition) == [], "mock 轮不该沉淀"

    # 4.2) 三类线索各沉淀一条（habit / preference / boundary）
    _turn("我习惯睡前喝热牛奶")
    _turn("直接给结论就好，别绕")
    _turn("我最讨厌被追问行程")
    entries = _impressions(cognition)
    assert [entry["category"] for entry in entries] == ["habit", "preference", "boundary"], \
        entries
    for entry in entries:
        assert len(entry["id"]) == 8, entry
        assert 0 < len(entry["note"]) <= 160, entry
        assert entry["source"] == "auto", entry
        assert entry["updated_at"], entry
    # 数据真的落在插件私有 kv 的 impressions 键上（按 user_id 隔离）
    assert cognition.ctx.storage.full_key("impressions") == IMPRESSIONS_KEY
    assert user_state_repo.kv_get(UID, IMPRESSIONS_KEY), "认知应写进 plugin:persona_cognition:impressions"
    assert user_state_repo.kv_get(OTHER_UID, IMPRESSIONS_KEY) is None, "别的用户不该看到"

    # 4.3) 无线索闲聊、空 user_id 都不沉淀
    _turn(PLAIN_TEXT)
    _turn("我习惯睡前喝热牛奶", user_id="")
    assert len(_impressions(cognition)) == 3, _impressions(cognition)

    # 4.4) 同一句再说一遍：按归一化 note 去重（更新而不是堆第二条）
    first_id = entries[0]["id"]
    _turn("  我习惯睡前喝热牛奶  ")
    entries = _impressions(cognition)
    assert len(entries) == 3, entries
    assert entries[0]["id"] == first_id, entries

    # 4.5) 工具注册参数（实现清单逐项要求）
    tool = ToolRegistry.get("impression_manage")
    assert tool is not None
    assert tool.owner == PLUGIN_NAME, tool.owner
    assert tool.category == "write", tool.category
    assert tool.danger_level == "normal", tool.danger_level
    assert tool.needs_confirm is False, tool.needs_confirm
    assert tool.input_schema.get("type") == "object", tool.input_schema

    r = await _run_tool("impression_manage", action="list")
    assert r.ok, r.error
    assert "她眼中的你" in r.output and "（共 3 条）" in r.output, r.output
    assert first_id in r.output, r.output

    # 4.6) add：手动记一条（source=manual）
    r = await _run_tool("impression_manage", action="add", category="habit",
                        note="每天晚上十点后就开始犯困")
    assert r.ok, r.error
    manual = [entry for entry in _impressions(cognition)
              if entry["note"] == "每天晚上十点后就开始犯困"][0]
    assert manual["source"] == "manual" and manual["category"] == "habit", manual
    assert len(_impressions(cognition)) == 4, _impressions(cognition)

    # 4.7) update：按 entry_id 改类别与内容
    r = await _run_tool("impression_manage", action="update", entry_id=manual["id"],
                        category="boundary", note="十点之后不想被打扰")
    assert r.ok, r.error
    updated = [entry for entry in _impressions(cognition) if entry["id"] == manual["id"]][0]
    assert updated["category"] == "boundary", updated
    assert updated["note"] == "十点之后不想被打扰", updated

    # 4.8) remove：按 entry_id 删除
    r = await _run_tool("impression_manage", action="remove", entry_id=manual["id"])
    assert r.ok, r.error
    assert manual["id"] not in [entry["id"] for entry in _impressions(cognition)]
    assert len(_impressions(cognition)) == 3, _impressions(cognition)

    # 4.9) 非法入参一律 tool_failure（不是异常、不是「静默成功」）
    bad_cases = (
        {"action": "destroy"},
        {"action": ""},
        {"action": "add", "category": "secret", "note": "x"},
        {"action": "add", "category": "habit", "note": "   "},
        {"action": "update", "note": "缺 entry_id"},
        {"action": "update", "entry_id": "deadbeef", "note": "未命中的 id"},
        {"action": "remove"},
        {"action": "remove", "entry_id": "deadbeef"},
    )
    for bad in bad_cases:
        r = await _run_tool("impression_manage", **bad)
        assert not r.ok, f"{bad} 应被拒绝"
        assert r.error.startswith("（"), r.error
    assert len(_impressions(cognition)) == 3, "非法写入不该产生条目"

    # 4.10) 超 max_impressions（=5）按 updated_at 淘汰最旧
    _set_config(max_impressions=5)
    for index in range(1, 8):
        r = await _run_tool("impression_manage", action="add", category="preference",
                            note=f"手动条目{index:02d}")
        assert r.ok, (index, r.error)
    entries = _impressions(cognition)
    assert len(entries) == 5, f"应被压到上限 5 条：{len(entries)}"
    notes = _notes(entries)
    assert "我习惯睡前喝热牛奶" not in notes, notes
    assert "手动条目02" not in notes and "手动条目03" in notes, notes
    assert "手动条目07" in notes, notes


# --------------------------------------------------------------------------- #
# 5) context_provider：零触发零成本 + 注入上限 + 接进 L3 装配
# --------------------------------------------------------------------------- #


async def test_context_provider_is_silent_without_triggers(cognition) -> None:
    """零触发 / 空文本 / 空身份 / 禁用都返回 ``None``；有触发时最多带 3 条。"""
    provider = cognition.provider

    # 5.1) 什么都不知道：任何输入都不出声（零额外 token）
    assert provider.provide(UID, PLAIN_TEXT) is None
    assert provider.provide(UID, "") is None
    assert provider.provide(UID, "   ") is None
    assert provider.provide("", PLAIN_TEXT) is None
    assert provider.provide(OTHER_UID, PLAIN_TEXT) is None

    # 5.2) 有条目但这轮没聊到 → 仍然 None
    r = await _run_tool("impression_manage", action="add", category="habit",
                        note="我习惯睡前喝热牛奶")
    assert r.ok, r.error
    assert provider.provide(UID, PLAIN_TEXT) is None, "没命中的条目不该被塞进来"

    # 5.3) 关键词交叉命中 → 轻注入一条
    hint = provider.provide(UID, "给你带的热牛奶")
    assert isinstance(hint, str) and hint.strip(), hint
    assert "她眼中的你" in hint and "我习惯睡前喝热牛奶" in hint, hint
    assert "habit" not in hint and "preference" not in hint, "提示里不许出现内部 category 名"

    # 5.4) 用户直接问「你了解我吗」→ 按最近更新轻量带出
    asked = provider.provide(UID, "你了解我吗")
    assert isinstance(asked, str) and "我习惯睡前喝热牛奶" in asked, asked

    # 5.5) enabled=False：命中也不出声（用户显式选择的静默）
    _set_config(enabled=False)
    assert provider.provide(UID, "给你带的热牛奶") is None
    _set_config(enabled=True)

    # 5.6) 按 user_id 隔离：别的用户命中不了这里的条目
    assert provider.provide(OTHER_UID, "给你带的热牛奶") is None

    # 5.7) 单轮最多 3 条：再多命中也不许把上下文塞满
    for index in range(1, 5):
        await _run_tool("impression_manage", action="add", category="preference",
                        note=f"喜欢草莓牛奶第{index}种做法")
    capped = provider.provide(UID, "草莓牛奶怎么做")
    assert capped.count("- ") == 3, capped

    # 5.8) 接进真实 L3 装配：非临时轮注入一条 system，临时轮一律不接
    assembler = UnifiedContextAssembler()
    providers = plugctx.plugin_context_providers(PLUGIN_NAME)
    turn = SimpleNamespace(user_id=UID, text="给你带的热牛奶",
                           ephemeral=False, plugin_providers=providers, messages=[])
    assembler._inject_plugin_provider_context(turn)
    assert len(turn.messages) == 1 and turn.messages[0]["role"] == "system", turn.messages
    assert "她眼中的你" in turn.messages[0]["content"], turn.messages

    ephemeral_turn = SimpleNamespace(
        user_id=UID, text="给你带的热牛奶", ephemeral=True,
        plugin_providers=assembler._plugin_context_providers(ephemeral=True), messages=[])
    assert ephemeral_turn.plugin_providers == [], "临时轮不该拿到任何 provider"
    assembler._inject_plugin_provider_context(ephemeral_turn)
    assert ephemeral_turn.messages == [], "临时轮不该注入插件语境"


# --------------------------------------------------------------------------- #
# 6) 服务只读查询 + 管理面板
# --------------------------------------------------------------------------- #


async def test_service_queries_and_panel(cognition) -> None:
    """``ctx.service(...)`` 三个方法可用（拷贝语义）；面板展示画像 / 红队 / 认知清单。"""
    service = cognition.service
    assert isinstance(service, cognition.module.PersonaCognitionService), service
    assert plugctx.service_registry().get(PLUGIN_NAME) == PLUGIN_NAME, \
        plugctx.service_registry()
    assert plugctx.service_provider(PLUGIN_NAME) == PLUGIN_NAME
    assert plugctx.plugin_provided_services(PLUGIN_NAME) == [PLUGIN_NAME]

    # 6.1) 空态：结构化返回而不是异常
    cadence = service.get_cadence(UID)
    assert cadence["style"] == "balanced" and cadence["turns"] == 0, cadence
    assert cadence["avg_chars"] == 0.0 and cadence["window"] == [], cadence
    assert service.list_impressions(UID) == []
    assert service.is_contrarian_active(UID) is False

    # 6.2) 有数据之后的只读查询
    for text in ("嗯", "好的", "知道了"):
        _turn(text)
    cadence = service.get_cadence(UID)
    assert cadence["style"] == "brief" and cadence["turns"] == 3, cadence
    assert len(cadence["window"]) == 3 and cadence["updated_at"], cadence

    _turn("我最讨厌被追问行程")
    entries = service.list_impressions(UID)
    assert [entry["category"] for entry in entries] == ["boundary"], entries

    # 6.3) 服务是「拷贝语义」：改返回值不该改到磁盘上的认知
    entries[0]["note"] = "被外部改掉了"
    assert service.list_impressions(UID)[0]["note"] == "我最讨厌被追问行程"

    # 6.4) 面板声明
    spec = plugctx.panel_specs(PLUGIN_NAME)
    assert len(spec) == 1 and spec[0].id == "impressions", spec
    assert spec[0].kind == "list" and spec[0].title == "她眼中的你", spec
    assert spec[0].description == "当前节奏画像、红队开关状态与她对你的认知清单", spec

    # 6.5) 面板渲染：节奏画像 + 红队状态 + 认知条目（新→旧）
    payload = await plugctx.render_panel(PLUGIN_NAME, "impressions")
    assert payload is not None, "面板应已登记"
    assert payload["ok"] is True and payload["error"] == "", payload
    assert payload["kind"] == "list", payload
    items = payload["items"]
    assert len(items) == 3, items
    assert items[0]["title"].startswith("节奏画像：") and "brief" in items[0]["title"], items[0]
    assert items[0]["meta"] == "2026-06-01", items[0]
    assert items[1]["title"].startswith("反讨好红队："), items[1]
    assert "阈值 50" in items[1]["subtitle"], items[1]
    assert items[2]["title"].startswith("认知·边界："), items[2]
    assert items[2]["subtitle"].startswith("自动记录"), items[2]

    # 6.6) 面板只读当前用户（别人的认知不该串进来）
    other_token = current_user_id.set(OTHER_UID)
    try:
        other_payload = await plugctx.render_panel(PLUGIN_NAME, "impressions")
    finally:
        current_user_id.reset(other_token)
    other_titles = [item["title"] for item in other_payload["items"]]
    assert not any(title.startswith("认知·") for title in other_titles), other_titles
    assert any("还没有任何认知条目" in title for title in other_titles), other_titles

    # 6.7) 未登记的面板 id → None（不是 500）
    assert await plugctx.render_panel(PLUGIN_NAME, "nope") is None


# --------------------------------------------------------------------------- #
# 7) 卸载清理
# --------------------------------------------------------------------------- #


async def test_unload_removes_every_capability_but_keeps_data() -> None:
    """``unload_plugin`` 之后工具/钩子/provider/面板/服务全摘掉，沉淀数据保留。"""
    if PLUGIN_NAME in loader.plugin_states():
        loader.unload_plugin(PLUGIN_NAME)
    loader._PLUGIN_STATE.pop(PLUGIN_NAME, None)
    loader._disabled_cache = None
    assert loader.load_plugin(PLUGIN_DIR) == PLUGIN_NAME, \
        loader.plugin_states().get(PLUGIN_NAME)

    module = sys.modules[MODULE_NAME]
    userdb.db.ensure_user(UID)
    token = current_user_id.set(UID)
    try:
        r = await _run_tool("impression_manage", action="add", category="boundary",
                            note="卸载前记下的那条")
        assert r.ok, r.error
        provider = plugctx.plugin_context_providers(PLUGIN_NAME)[0]
        assert ToolRegistry.get("impression_manage") is not None
        assert plugctx._AFTER_TURN_HOOKS.get(PLUGIN_NAME)
        assert plugctx.panel_specs(PLUGIN_NAME)
        assert PLUGIN_NAME in plugctx.service_registry()
        assert module._CTX is not None
    finally:
        current_user_id.reset(token)

    assert loader.unload_plugin(PLUGIN_NAME) is True

    assert ToolRegistry.get("impression_manage") is None, "工具应被移除"
    assert plugctx._AFTER_TURN_HOOKS.get(PLUGIN_NAME) is None, "after_turn 钩子应被移除"
    assert plugctx._BEFORE_TOOL_HOOKS.get(PLUGIN_NAME) is None
    assert plugctx._AFTER_TOOL_HOOKS.get(PLUGIN_NAME) is None
    assert plugctx.plugin_context_providers(PLUGIN_NAME) == [], "语境 provider 应被移除"
    assert all(item is not provider for item in plugctx.plugin_context_providers()), \
        "总览里也不该残留"
    assert plugctx.panel_specs(PLUGIN_NAME) == [], "面板应被移除"
    assert PLUGIN_NAME not in plugctx.service_registry(), "服务应被撤销"
    assert MODULE_NAME not in sys.modules, "卸载要清掉插件模块缓存"
    assert PLUGIN_NAME not in loader.plugin_states(), "卸载后不该有插件状态"

    # 数据保留：卸载是「关掉插件」，不是「清空记忆」——重新启用后条目还在。
    assert user_state_repo.kv_get(UID, IMPRESSIONS_KEY), "用户沉淀的认知不该随卸载消失"
    assert loader.load_plugin(PLUGIN_DIR) == PLUGIN_NAME
    token = current_user_id.set(UID)
    try:
        restored = plugctx.PluginContext("probe_consumer", None).service(PLUGIN_NAME)
        assert [entry["note"] for entry in restored.list_impressions(UID)] == ["卸载前记下的那条"]
    finally:
        current_user_id.reset(token)
        loader.unload_plugin(PLUGIN_NAME)
        loader._PLUGIN_STATE.pop(PLUGIN_NAME, None)


if __name__ == "__main__":  # pragma: no cover - 手工单跑入口
    print("请用 pytest 运行：python -m pytest tests/test_persona_cognition_plugin.py -q")
