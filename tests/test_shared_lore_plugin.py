# -*- coding: utf-8 -*-
"""共同梗、小约定 & 冲突磨合记忆插件的回归（``plugins/shared_lore/``）。

七组验收点，每组对应实现清单里的一条（不是顺手加的断言）：

1. **目录包能装能配**：以 ``kind == "package"`` 加载、``provides == ["shared_lore"]``、
   四项 ``config_schema`` 齐备，``/api/plugins/shared_lore/config`` 读写走 schema 校验；
2. **工具读写删**：``lore_record``（含非法 kind / 空标题拒绝）→ ``lore_forget``
   （按 id 与按精确标题两条路）→ 同 kind 同标题去重更新 → 超 ``max_entries``
   按 ``updated_at`` 淘汰最旧；
3. **Service 注册与消费**：``ctx.service("shared_lore")`` 四个方法可调用，
   ``service_registry()`` 记到提供方，卸载后整条消失；
4. **``on_after_turn`` 确定性提取**：``mock=True`` / ``auto_extract=False`` /
   ``enabled=False`` 三条闸门都跳过，命中约定 / 避雷 / 梗线索时各沉淀一条；
5. **语境 provider 零成本**：零命中返回 ``None``（零额外 token）、空文本返回
   ``None``，命中时按命中数 + ``inject_limit`` 限流；接进
   ``UnifiedContextAssembler`` 后 ``ephemeral=True`` 不注入、``False`` 注入；
6. **面板**：``render_panel("shared_lore", "entries")`` 返回 ``list`` 形态、
   ``ok=True`` 且无 ``error``，展示已沉淀条目；
7. **卸载即摘干净**：``unload_plugin`` 之后工具、钩子、provider、面板、服务全不剩，
   而**用户沉淀的数据仍然留在 kv 里**（卸载是「关掉插件」，不是「清空记忆」）。

不依赖真实 LLM / 网络 / 向量库；数据目录与进程级注册表全部由
``isolated_data_dir``（autouse）与用例内的 ``unload_plugin`` 隔离。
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

PLUGIN_NAME = "shared_lore"
PLUGIN_DIR = ROOT / "plugins" / PLUGIN_NAME
MODULE_NAME = f"plugin_{PLUGIN_NAME}"
UID = "u_shared_lore"
OTHER_UID = "u_shared_lore_other"

#: 落地键（插件私有 kv 的命名空间必须真的长这样——本插件不许碰核心表）。
STORAGE_KEY = "plugin:shared_lore:entries"

#: 三项线索词各自的一句典型用户话（提取规则必须认得出这三类）。
AGREEMENT_TEXT = "说好了以后都叫我阿菟"
REPAIR_TEXT = "别再熬夜等我了，这样我会难受"
LORE_TEXT = "这个梗是我们俩的专属暗号"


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
def shared_lore():
    """加载真实目录包 ``plugins/shared_lore/``，并把 ``current_user_id`` 钉到测试用户。

    收尾无论成败都卸载：本插件会登记 after_turn 钩子、语境 provider、面板与服务，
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
            service=plugctx.PluginContext("probe_consumer", None).service("shared_lore"),
        )
    finally:
        current_user_id.reset(token)
        loader.unload_plugin(PLUGIN_NAME)
        loader._PLUGIN_STATE.pop(PLUGIN_NAME, None)


async def _run_tool(name: str, **args):
    """按工具注册表执行一次工具（走真实的 ``FunctionTool.execute`` 路径）。"""
    tool = ToolRegistry.get(name)
    assert tool is not None, f"工具未注册: {name}"
    return await tool.execute(args)


def _turn(text: str, *, user_id: str = UID, mock: bool = False) -> None:
    """跑一轮 after_turn（等价于「这一轮真的提交完了」）。"""
    summary = plugctx.TurnSummary(
        user_id=user_id,
        turn_id="t_shared_lore",
        text=text,
        reply="（回复）",
        persona_name="菟菚",
        committed_at="2026-04-01T12:00:00",
        mock=mock,
    )
    for hook in list(plugctx._AFTER_TURN_HOOKS.get(PLUGIN_NAME, [])):
        hook(summary)


def _entries(shared_lore, user_id: str = UID) -> list[dict]:
    """直接走服务读条目（验证的是插件对外的读接口，而不是内存副本）。"""
    return shared_lore.service.list_entries(user_id)


def _kinds(shared_lore, user_id: str = UID) -> list[str]:
    return [entry["kind"] for entry in _entries(shared_lore, user_id)]


# --------------------------------------------------------------------------- #
# 1) 目录包加载 + 配置 API
# --------------------------------------------------------------------------- #


def test_package_loads_as_package_and_config_api(shared_lore) -> None:
    """``kind == "package"``、provides/面板/钩子登记齐全；配置读写走 schema 校验。"""
    st = loader.plugin_states()[PLUGIN_NAME]
    assert st["kind"] == "package", st
    assert st["loaded"] and not st["error"], st
    assert st["display_name"] == "共同梗与小约定", st
    assert st["version"] == "1.0.0", st
    assert st["author"] == "tuzhan", st
    assert st["provides"] == ["shared_lore"], st
    assert st["requires"] == [], st
    assert sorted(st["tools"]) == ["lore_forget", "lore_record"], st["tools"]
    assert st["hooks"].get("after_turn") == 1 and st["hooks"].get("context_provider") == 1, st
    assert st["hooks"].get("service") == 1 and st["hooks"].get("panel") == 1, st
    assert [panel["id"] for panel in st["panels"]] == ["entries"], st["panels"]

    client = _client()
    url = f"/api/plugins/{PLUGIN_NAME}/config"
    r = client.get(url)
    assert r.status_code == 200, r.text
    body = r.json()
    schema = body["config_schema"]
    assert [item["key"] for item in schema] == [
        "enabled", "auto_extract", "max_entries", "inject_limit"], schema
    assert [item["label"] for item in schema] == [
        "启用共同梗与约定沉淀", "轮后自动识别约定与磨合", "最多保留条数", "单轮最多注入条数"], schema
    assert [item["type"] for item in schema] == ["boolean", "boolean", "number", "number"], schema
    assert body["values"] == {"enabled": True, "auto_extract": True,
                              "max_entries": 60, "inject_limit": 3}, body["values"]
    assert body["defaults"] == body["values"]
    # 数值项边界必须与实现清单一致（min/max/step 直接决定管理面板控件的范围）
    numbers = {item["key"]: item for item in schema if item["type"] == "number"}
    assert (numbers["max_entries"]["min"], numbers["max_entries"]["max"],
            numbers["max_entries"]["step"]) == (10, 200, 10), numbers["max_entries"]
    assert (numbers["inject_limit"]["min"], numbers["inject_limit"]["max"],
            numbers["inject_limit"]["step"]) == (1, 8, 1), numbers["inject_limit"]

    # 合法写入立刻生效（config 实时读盘，不重载插件）
    assert _set_config(max_entries=20, inject_limit=5) == {
        "enabled": True, "auto_extract": True, "max_entries": 20, "inject_limit": 5}
    assert shared_lore.ctx.config.get("max_entries") == 20
    assert shared_lore.ctx.config.get("inject_limit") == 5

    # 非法值被 schema 拦下，且不写半份配置
    for bad in ({"max_entries": 5}, {"max_entries": 201}, {"inject_limit": 0},
                {"inject_limit": 9}, {"enabled": "yes"}, {"nope": 1}):
        resp = client.put(url, json={"values": bad})
        assert resp.status_code == 400, f"{bad} 应被拒绝：{resp.status_code} {resp.text}"
    assert shared_lore.ctx.config.get("max_entries") == 20, "被拒绝的写入不该生效"


# --------------------------------------------------------------------------- #
# 2) 工具读写删 + 去重 + 淘汰
# --------------------------------------------------------------------------- #


async def test_tools_record_forget_dedupe_and_eviction(shared_lore) -> None:
    """``lore_record`` / ``lore_forget`` 全路径：校验、triggers 归一、去重、淘汰。"""
    # 2.1) 工具注册参数（实现清单逐项要求）
    for name in ("lore_record", "lore_forget"):
        tool = ToolRegistry.get(name)
        assert tool is not None, name
        assert tool.owner == PLUGIN_NAME, (name, tool.owner)
        assert tool.category == "write", (name, tool.category)
        assert tool.danger_level == "normal", (name, tool.danger_level)
        assert tool.needs_confirm is False, (name, tool.needs_confirm)
        assert tool.input_schema.get("type") == "object", (name, tool.input_schema)

    # 2.2) 正常写入：triggers 支持逗号/顿号/空格分隔的字符串
    r = await _run_tool("lore_record", kind="lore", title="草莓牛奶",
                        content="她只喝草莓味的牛奶", triggers="草莓，牛奶 纯牛奶")
    assert r.ok, r.error
    assert "草莓牛奶" in r.output and "[共同梗]" in r.output, r.output
    entries = _entries(shared_lore)
    assert len(entries) == 1, entries
    first = entries[0]
    assert first["kind"] == "lore" and first["title"] == "草莓牛奶", first
    assert first["triggers"] == ["草莓", "牛奶", "纯牛奶"], first["triggers"]
    assert len(first["id"]) == 8, first["id"]
    assert first["created_at"] and first["updated_at"], first
    # 数据真的落在插件私有 kv 的 entries 键上（按 user_id 隔离）
    assert shared_lore.ctx.storage.full_key("entries") == STORAGE_KEY
    assert user_state_repo.kv_get(UID, STORAGE_KEY), "条目应写进 plugin:shared_lore:entries"
    assert user_state_repo.kv_get(OTHER_UID, STORAGE_KEY) is None, "别的用户不该看到条目"

    # 2.3) 同 kind + 同（归一化）标题 → 更新而不是新增：id / created_at 不变
    r = await _run_tool("lore_record", kind="lore", title="  草莓牛奶  ",
                        content="改口了：她其实不喝牛奶", triggers=["草莓"])
    assert r.ok, r.error
    entries = _entries(shared_lore)
    assert len(entries) == 1, entries
    assert entries[0]["id"] == first["id"], entries[0]
    assert entries[0]["created_at"] == first["created_at"], entries[0]
    assert entries[0]["content"] == "改口了：她其实不喝牛奶", entries[0]
    assert entries[0]["triggers"] == ["草莓"], entries[0]

    # 2.4) 非法入参一律 tool_failure（不是异常、不是「静默成功」）
    bad_cases = (
        {"kind": "secret", "title": "x", "content": "y"},
        {"kind": "", "title": "x", "content": "y"},
        {"kind": "lore", "title": "   ", "content": "y"},
        {"kind": "lore", "title": "x", "content": "  "},
    )
    for bad in bad_cases:
        r = await _run_tool("lore_record", **bad)
        assert not r.ok, f"{bad} 应被拒绝"
        assert r.error.startswith("（"), r.error
    assert len(_entries(shared_lore)) == 1, "非法写入不该产生条目"

    # 2.5) 超长标题/内容被截断（而不是报错）
    r = await _run_tool("lore_record", kind="agreement", title="长" * 80, content="内" * 300)
    assert r.ok, r.error
    long_entry = [e for e in _entries(shared_lore) if e["kind"] == "agreement"][0]
    assert len(long_entry["title"]) == 40 and len(long_entry["content"]) == 200, long_entry
    await _run_tool("lore_forget", title=long_entry["title"])

    # 2.6) 按 id 删除
    r = await _run_tool("lore_forget", entry_id=first["id"])
    assert r.ok, r.error
    assert _entries(shared_lore) == [], "按 id 应删干净"

    # 2.7) 按精确标题删除
    await _run_tool("lore_record", kind="repair", title="别提体重", content="她会不高兴")
    r = await _run_tool("lore_forget", title="别提体重")
    assert r.ok, r.error
    assert _entries(shared_lore) == []

    # 2.8) 两个都是空 / 都没命中 → tool_failure
    r = await _run_tool("lore_forget")
    assert not r.ok and "entry_id" in r.error and "title" in r.error, r.error
    await _run_tool("lore_record", kind="lore", title="有东西", content="在的")
    r = await _run_tool("lore_forget", entry_id="deadbeef")
    assert not r.ok and "没有找到" in r.error, r.error
    r = await _run_tool("lore_forget", title="不存在的标题")
    assert not r.ok, r.error
    assert len(_entries(shared_lore)) == 1, "未命中的删除不该动到别的条目"

    # 2.9) 超 max_entries（=10）按 updated_at 淘汰最旧
    _set_config(max_entries=10)
    for index in range(1, 13):
        r = await _run_tool("lore_record", kind="lore", title=f"条目{index:02d}",
                            content=f"第 {index} 条", triggers=f"关键词{index:02d}")
        assert r.ok, (index, r.error)
    entries = _entries(shared_lore)
    assert len(entries) == 10, f"应被压到上限 10 条：{len(entries)}"
    titles = [entry["title"] for entry in entries]
    assert "有东西" not in titles and "条目01" not in titles and "条目02" not in titles, titles
    assert "条目12" in titles, titles


# --------------------------------------------------------------------------- #
# 3) Service 注册与消费
# --------------------------------------------------------------------------- #


def test_service_provided_consumed_and_revoked_on_unload(shared_lore) -> None:
    """``ctx.service("shared_lore")`` 四个方法可调用；卸载后服务注册表不再有它。"""
    service = shared_lore.service
    assert isinstance(service, shared_lore.module.SharedLoreService), service
    assert plugctx.service_registry().get(PLUGIN_NAME) == PLUGIN_NAME, \
        plugctx.service_registry()
    assert plugctx.service_provider(PLUGIN_NAME) == PLUGIN_NAME
    assert plugctx.plugin_provided_services(PLUGIN_NAME) == [PLUGIN_NAME]

    # 3.1) 四个方法都在且是结构化返回（不是字符串回执）
    entry = service.record_entry(UID, "agreement", "周末一起看剧", "周六晚上留给剧集",
                                 ["周末", "看剧"])
    assert entry["kind"] == "agreement" and len(entry["id"]) == 8, entry
    assert service.list_entries(UID) == [entry], service.list_entries(UID)
    assert service.list_entries(UID, kind="lore") == [], "按 kind 过滤应生效"
    assert service.list_entries(UID, kind="agreement") == [entry]
    assert service.list_entries(OTHER_UID) == [], "服务也要按 user_id 隔离"

    hits = service.match_entries(UID, "这周末看剧吗", limit=3)
    assert [item["id"] for item in hits] == [entry["id"]], hits
    assert service.match_entries(UID, "今天天气不错") == [], "零命中应返回空列表"

    # 3.2) 服务是「拷贝语义」：改返回值不该改到磁盘上的记忆
    hits[0]["content"] = "被外部改掉了"
    assert service.list_entries(UID)[0]["content"] == "周六晚上留给剧集"

    # 3.3) 服务层的不合法输入抛 ValueError（调用方需要知道失败）
    with pytest.raises(ValueError):
        service.record_entry(UID, "secret", "x", "y")
    assert service.forget_entry(UID, title="周末一起看剧") is True
    assert service.list_entries(UID) == []
    assert service.forget_entry(UID, title="周末一起看剧") is False, "删不到时返回 False"

    # 3.4) 卸载 → 服务条目消失，消费方拿到明确的 ServiceUnavailable
    loader.unload_plugin(PLUGIN_NAME)
    assert PLUGIN_NAME not in plugctx.service_registry(), plugctx.service_registry()
    assert plugctx.plugin_provided_services(PLUGIN_NAME) == []
    probe = plugctx.PluginContext("probe_consumer", None)
    with pytest.raises(plugctx.ServiceUnavailable):
        probe.service(PLUGIN_NAME)
    assert probe.service(PLUGIN_NAME, None) is None, "显式给 default 时应返回 default"


# --------------------------------------------------------------------------- #
# 4) on_after_turn：确定性提取 + 三道闸门
# --------------------------------------------------------------------------- #


def test_after_turn_extracts_three_kinds_and_respects_gates(shared_lore) -> None:
    """mock / auto_extract / enabled 三条闸门都跳过；命中线索时各沉淀一条。"""
    # 4.1) mock 轮（没有模型的降级回复）不记：那一刻并没有真的约定什么
    _turn(AGREEMENT_TEXT, mock=True)
    assert _entries(shared_lore) == [], "mock 轮不该沉淀"

    # 4.2) auto_extract=False：仍可手动记，只是不再从对话里提取
    _set_config(auto_extract=False)
    _turn(AGREEMENT_TEXT)
    _turn(REPAIR_TEXT)
    assert _entries(shared_lore) == [], "auto_extract=False 不该沉淀"

    # 4.3) enabled=False：连 provider 也不出声（用户显式选择的静默）
    _set_config(enabled=False, auto_extract=True)
    _turn(LORE_TEXT)
    assert _entries(shared_lore) == [], "enabled=False 不该沉淀"
    assert shared_lore.provider.provide(UID, LORE_TEXT) is None

    # 4.4) 恢复默认 → 三类线索各沉淀一条
    _set_config(enabled=True, auto_extract=True)
    _turn(AGREEMENT_TEXT)
    _turn(REPAIR_TEXT)
    _turn(LORE_TEXT)
    entries = _entries(shared_lore)
    assert _kinds(shared_lore) == ["agreement", "repair", "lore"], entries

    agreement, repair, lore = entries
    assert agreement["title"] == AGREEMENT_TEXT and agreement["content"] == AGREEMENT_TEXT
    assert "以后都" in agreement["triggers"] and "说好了" in agreement["triggers"], agreement
    assert repair["title"] == REPAIR_TEXT, repair
    assert "别再" in repair["triggers"], repair["triggers"]
    assert lore["title"] == LORE_TEXT, lore
    assert "专属暗号" in lore["triggers"], lore["triggers"]
    for entry in entries:
        assert 0 < len(entry["title"]) <= 40, entry
        assert 0 < len(entry["content"]) <= 120, entry
        assert 1 <= len(entry["triggers"]) <= 6, entry["triggers"]

    # 4.5) 无线索的普通闲聊、空 user_id 都不沉淀
    _turn("今天外面下雨了，好冷啊")
    _turn(AGREEMENT_TEXT, user_id="")
    assert len(_entries(shared_lore)) == 3, _entries(shared_lore)

    # 4.6) 同一句重复说：同 kind + 同标题是更新，不堆第二条
    _turn(AGREEMENT_TEXT)
    assert len(_entries(shared_lore)) == 3, _entries(shared_lore)

    # 4.7) 钩子内部异常绝不冒泡（旁路不许拖垮已经提交的轮次）
    broken = plugctx.TurnSummary(
        user_id=UID, turn_id="t_boom", text=AGREEMENT_TEXT, reply="",
        persona_name="菟菚", committed_at="2026-04-01T12:00:00",
    )
    original = shared_lore.module._record_entry
    shared_lore.module._record_entry = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
    try:
        shared_lore.hooks[0](broken)  # 不应抛异常
    finally:
        shared_lore.module._record_entry = original


# --------------------------------------------------------------------------- #
# 5) context_provider：零命中零成本 + 注入限流 + 接进 L3 装配
# --------------------------------------------------------------------------- #


def test_context_provider_is_silent_on_miss_and_limits_injection(shared_lore) -> None:
    """零命中 / 空文本 / 禁用都返回 ``None``；命中时按命中数与 inject_limit 限流。"""
    provider = shared_lore.provider

    # 5.1) 还没有任何条目：任何输入都不出声（零额外 token）
    assert provider.provide(UID, "随便聊聊今天") is None
    assert provider.provide(UID, "") is None
    assert provider.provide(UID, "   ") is None

    service = shared_lore.service
    service.record_entry(UID, "lore", "草莓牛奶", "她只喝草莓味", ["草莓", "牛奶"])
    service.record_entry(UID, "agreement", "睡前道晚安", "说好每天睡前互相道晚安", ["晚安"])
    service.record_entry(UID, "repair", "别提体重", "她不高兴被提体重", ["体重"])

    # 5.2) 有条目但这一轮没提到 → 仍然 None
    assert provider.provide(UID, "今天工作好累") is None
    assert provider.provide(UID, "") is None, "空文本不该扫一遍条目"

    # 5.3) 命中：返回自然中文提示，并区分三类标签
    hint = provider.provide(UID, "要不要给你带草莓和牛奶？")
    assert isinstance(hint, str) and hint.strip(), hint
    assert "[共同梗]" in hint and "草莓牛奶" in hint, hint
    assert "lore" not in hint and "agreement" not in hint, "提示里不许出现内部 kind 名"
    assert "晚安" not in hint, "没命中的条目不该被塞进来"

    all_hint = provider.provide(UID, "草莓和牛奶，还有晚安和体重")
    assert all_hint.count("- [") == 3, all_hint
    for label in ("[共同梗]", "[小约定]", "[磨合避雷]"):
        assert label in all_hint, (label, all_hint)

    # 5.4) inject_limit 限流：只留命中数最多的那条
    _set_config(inject_limit=1)
    limited = provider.provide(UID, "草莓和牛奶，还有晚安和体重")
    assert limited.count("- [") == 1, limited
    assert "草莓牛奶" in limited, "命中 2 个触发词的条目应排第一"
    _set_config(inject_limit=3)

    # 5.5) 关掉 enabled：命中也不出声
    _set_config(enabled=False)
    assert provider.provide(UID, "草莓和牛奶，还有晚安和体重") is None
    _set_config(enabled=True)

    # 5.6) 按 user_id 隔离：别的用户命中不了这里的条目
    assert provider.provide(OTHER_UID, "草莓和牛奶，还有晚安和体重") is None

    # 5.7) 接进真实 L3 装配：非临时轮注入一条 system，临时轮一律不接
    assembler = UnifiedContextAssembler()
    providers = plugctx.plugin_context_providers(PLUGIN_NAME)
    turn = SimpleNamespace(user_id=UID, text="给你带的草莓和牛奶",
                           ephemeral=False, plugin_providers=providers, messages=[])
    assembler._inject_plugin_provider_context(turn)
    assert len(turn.messages) == 1 and turn.messages[0]["role"] == "system", turn.messages
    assert "共同梗" in turn.messages[0]["content"], turn.messages

    ephemeral_turn = SimpleNamespace(
        user_id=UID, text="给你带的草莓和牛奶", ephemeral=True,
        plugin_providers=assembler._plugin_context_providers(ephemeral=True), messages=[])
    assert ephemeral_turn.plugin_providers == [], "临时轮不该拿到任何 provider"
    assembler._inject_plugin_provider_context(ephemeral_turn)
    assert ephemeral_turn.messages == [], "临时轮不该注入插件语境"


# --------------------------------------------------------------------------- #
# 6) 管理面板
# --------------------------------------------------------------------------- #


async def test_render_panel_lists_entries(shared_lore, monkeypatch) -> None:
    """``render_panel`` 返回 list 形态、无 error，并展示已沉淀条目（新→旧）。"""
    spec = plugctx.panel_specs(PLUGIN_NAME)
    assert len(spec) == 1 and spec[0].id == "entries", spec
    assert spec[0].kind == "list" and spec[0].title == "共同梗与约定", spec
    assert spec[0].description == "已沉淀的共同梗、小约定与磨合避雷", spec

    # 6.1) 空数据也是一块「正常但空」的面板（不是 error）
    empty = await plugctx.render_panel(PLUGIN_NAME, "entries")
    assert empty is not None, "面板应已登记"
    assert empty["ok"] is True and empty["error"] == "", empty
    assert empty["kind"] == "list" and empty["items"] == [], empty

    # 6.2) 有数据：title 带中文 kind 前缀、subtitle 是内容、meta 是日期。
    # 时钟换成递增假时钟：两条记录落在同一秒时「新→旧」排序无法验证，插件把
    # 「现在」收敛在 ``_now`` 就是为了让这类断言可确定性复现。
    ticks = {"n": 0}

    def _clock():
        moment = datetime(2026, 4, 1, 9, 0, 0) + timedelta(days=ticks["n"])
        ticks["n"] += 1
        return moment

    monkeypatch.setattr(shared_lore.module, "_now", _clock)
    shared_lore.service.record_entry(UID, "lore", "草莓牛奶", "她只喝草莓味", ["草莓"])
    shared_lore.service.record_entry(UID, "repair", "别提体重", "她会不高兴", ["体重"])

    payload = await plugctx.render_panel(PLUGIN_NAME, "entries")
    assert payload["ok"] is True and payload["error"] == "", payload
    assert payload["kind"] == "list", payload
    items = payload["items"]
    assert len(items) == 2, items
    stored = {entry["title"]: entry for entry in shared_lore.service.list_entries(UID)}
    assert items[0]["title"] == "[磨合避雷] 别提体重", items[0]
    assert items[0]["subtitle"] == "她会不高兴", items[0]
    assert items[0]["meta"] == "2026-04-02", items[0]
    assert items[0]["meta"] == stored["别提体重"]["updated_at"][:10], items[0]
    assert items[1]["title"] == "[共同梗] 草莓牛奶", items[1]
    assert items[1]["meta"] == "2026-04-01", items[1]

    # 6.3) 面板只读当前用户（别人的沉淀不该串进来）
    shared_lore.service.record_entry(OTHER_UID, "lore", "别人的梗", "不该出现", ["别人"])
    payload = await plugctx.render_panel(PLUGIN_NAME, "entries")
    assert [item["title"] for item in payload["items"]] == [
        "[磨合避雷] 别提体重", "[共同梗] 草莓牛奶"], payload["items"]

    # 6.4) 未登记的面板 id → None（不是 500）
    assert await plugctx.render_panel(PLUGIN_NAME, "nope") is None


# --------------------------------------------------------------------------- #
# 7) 卸载清理
# --------------------------------------------------------------------------- #


def test_unload_removes_every_capability_but_keeps_user_data() -> None:
    """``unload_plugin`` 之后工具/钩子/provider/面板/服务全摘掉，沉淀数据保留。"""
    if PLUGIN_NAME in loader.plugin_states():
        loader.unload_plugin(PLUGIN_NAME)
    loader._PLUGIN_STATE.pop(PLUGIN_NAME, None)
    loader._disabled_cache = None
    assert loader.load_plugin(PLUGIN_DIR) == PLUGIN_NAME, loader.plugin_states().get(PLUGIN_NAME)

    module = sys.modules[MODULE_NAME]
    userdb.db.ensure_user(UID)
    token = current_user_id.set(UID)
    try:
        module.lore_record  # noqa: B018 - 只是确认模块已加载
        service = plugctx.PluginContext("probe_consumer", None).service(PLUGIN_NAME)
        service.record_entry(UID, "repair", "卸载前记的", "这条要留下来", ["留下来"])
        provider = plugctx.plugin_context_providers(PLUGIN_NAME)[0]
        assert ToolRegistry.get("lore_record") is not None
        assert plugctx._AFTER_TURN_HOOKS.get(PLUGIN_NAME)
        assert plugctx.panel_specs(PLUGIN_NAME)
        assert PLUGIN_NAME in plugctx.service_registry()
    finally:
        current_user_id.reset(token)

    assert loader.unload_plugin(PLUGIN_NAME) is True

    assert ToolRegistry.get("lore_record") is None, "工具应被移除"
    assert ToolRegistry.get("lore_forget") is None, "工具应被移除"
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
    assert user_state_repo.kv_get(UID, STORAGE_KEY), "用户沉淀的数据不该随卸载消失"
    assert loader.load_plugin(PLUGIN_DIR) == PLUGIN_NAME
    try:
        restored = plugctx.PluginContext("probe_consumer", None).service(PLUGIN_NAME)
        assert [entry["title"] for entry in restored.list_entries(UID)] == ["卸载前记的"]
    finally:
        loader.unload_plugin(PLUGIN_NAME)
        loader._PLUGIN_STATE.pop(PLUGIN_NAME, None)


if __name__ == "__main__":  # pragma: no cover - 手工单跑入口
    print("请用 pytest 运行：python -m pytest tests/test_shared_lore_plugin.py -q")

def test_automatic_lore_cannot_return_when_source_was_revoked(shared_lore):
    """插件离线时也应撤销同源自动条目。已经排队的旧钩子不能在稍后补写。"""
    from backend.core.fact_lifecycle import delete_fact_everywhere

    _set_config(enabled=True, auto_extract=True)
    service = shared_lore.service
    mid = userdb.db.add_message(UID, "user", AGREEMENT_TEXT)
    summary = plugctx.TurnSummary(user_id=UID, turn_id=str(mid), text=AGREEMENT_TEXT,
                                  reply="好", persona_name="测试", committed_at="2026-04-01T12:00:00")
    shared_lore.module._handle_turn(summary)
    assert len(_entries(shared_lore)) == 1
    service.record_entry(UID, "lore", "独立手写记录", "阿菟是故事里的角色", ["阿菟"])
    fid = userdb.db.add_fact(UID, "用户的昵称为阿菟", source_message_ids=f"[{mid}]")
    # 关闭事件监听路径，不能仅靠在线插件的模糊关键词匹配。
    original = shared_lore.module._CTX
    try:
        shared_lore.module._CTX = None
        assert delete_fact_everywhere(UID, fid)
    finally:
        shared_lore.module._CTX = original
    assert [e["title"] for e in _entries(shared_lore)] == ["独立手写记录"]
    shared_lore.module._handle_turn(summary)
    assert [e["title"] for e in _entries(shared_lore)] == ["独立手写记录"]


@pytest.mark.asyncio
async def test_tool_record_inside_turn_has_revocable_origin(shared_lore):
    from backend.core.current_user import current_message_id
    from backend.core.fact_lifecycle import delete_fact_everywhere

    mid = userdb.db.add_message(UID, "user", "合成样本每周六练琴")
    token = current_message_id.set(mid)
    try:
        await shared_lore.module.lore_record("lore", "固定节目", "星期六弹钢琴")
    finally:
        current_message_id.reset(token)
    [entry] = _entries(shared_lore)
    assert entry["source_message_id"] == mid and not entry["manual"]
    fid = userdb.db.add_fact(UID, "练琴时间为周六", source_message_ids=f"[{mid}]")
    assert delete_fact_everywhere(UID, fid)
    assert _entries(shared_lore) == []


@pytest.mark.parametrize("offline", [False, True])
def test_unattributed_legacy_paraphrase_stays_out_of_prompt(shared_lore, offline):
    from backend.core.fact_lifecycle import delete_fact_everywhere

    _set_config(enabled=True, auto_extract=True)
    mod, ctx = shared_lore.module, shared_lore.ctx
    original = "合成甲每周六练琴"
    entries = [
        dict(id="independent", kind="lore", title="练琴", content="电影名称"),
        dict(id="derived", kind="lore", title="固定节目", content="星期六弹钢琴"),
        dict(id="direct", kind="lore", title="原文", content=original),
        dict(id="manual", kind="lore", title="手写条目", content="独立内容", manual=True),
    ]
    for uid in (UID, OTHER_UID):
        mod._save_entries(ctx, uid, entries)
    assert "星期六弹钢琴" in shared_lore.provider.provide(UID, "固定节目")
    fid = userdb.db.add_fact(UID, original, confidence=0.95)
    try:
        if offline:
            mod._CTX = None
        assert delete_fact_everywhere(UID, fid)
    finally:
        mod._CTX = ctx
    userdb.db.close()
    assert shared_lore.provider.provide(UID, "固定节目 练琴 原文") is None
    assert "独立内容" in shared_lore.provider.provide(UID, "手写条目")
    assert [e["id"] for e in _entries(shared_lore)] == ["manual"]
    assert len(_entries(shared_lore, OTHER_UID)) == 4
    stored = mod._load_entries(ctx, UID)
    assert {e["id"] for e in stored if e.get("needs_review")} == {"independent", "derived"}
    assert not any(e["id"] == "direct" for e in stored)
    assert any("待确认" in item["meta"] for item in mod._panel_provider())
    shared_lore.service.record_entry(UID, "lore", "练琴", "电影名称")
    assert "电影名称" in shared_lore.provider.provide(UID, "练琴")
    assert shared_lore.provider.provide(UID, "固定节目") is None
