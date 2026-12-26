# -*- coding: utf-8 -*-
"""Part 2B 回归：通用插件面板槽位（``ctx.register_panel`` + 两条显式 API 路由）。

覆盖实现清单里的六条验收点（每条对应一个 ``test_``，不是顺手加的断言）：

1. **三形态注册 + 列表排序**：kv/list/markdown 三块面板都能注册，
   ``GET /api/plugins/panels`` 返回三条且按 ``order`` 排序，
   ``plugin_states()[name]["panels"]`` 与注册表一致；
2. **严格归一**：``dict → kv``、``list[str|dict] → list``、超长截断、超量截断、
   类型不符 → ``ok=False`` + 统一文案；
3. **provider 报错 / 超时**：异常与 ``sleep`` 超时都折成 200 + ``ok=False`` +
   ``error``（不抛给请求层，也不变成 500）；
4. **注册期硬校验**：非法 ``panel_id`` / ``kind`` / 第 9 块面板 → 注册抛错 →
   插件加载失败并回滚（工具与面板都不留残渣）；
5. **卸载与全局清理**：卸载插件后它的面板消失、单块渲染路由 404；
   ``cleanup_all_plugins()`` 清空 ``_PANELS``；
6. **路径穿越**：插件名含 ``..`` → 404（不因为「名字奇怪」就把注册表翻一遍）。

全部用 ``tmp_path`` 隔离 ``PLUGINS_DIR`` / 状态文件 / 配置，并快照还原进程级
注册表（``_PANELS`` / ``_PLUGIN_STATE`` / ``_SERVICES``），不碰真实 ``plugins/``
与 ``data/``；不依赖真实 LLM 或网络。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.api import plugins as plugins_api  # noqa: E402
from backend.plugins import context as plugctx  # noqa: E402
from backend.plugins import loader  # noqa: E402
from backend.tools.base import ToolRegistry  # noqa: E402


# ==========================================================================
# 夹具 / 小工具
# ==========================================================================


@pytest.fixture()
def panel_sandbox(tmp_path, isolated_data_dir):
    """把插件目录 / 状态文件 / 配置 / 面板注册表整体搬到 tmp_path。

    进程级注册表必须快照还原：``_PANELS`` 与 ``_PLUGIN_STATE`` 是全局的，残留一条
    「插件 X 已登记面板 P」会让后面的用例在 ``panel_specs()`` 里看到别人的面板。
    """
    root = Path(tmp_path) / "panel_plugins"
    root.mkdir(parents=True, exist_ok=True)
    saved_dir, saved_state_file = loader.PLUGINS_DIR, loader._STATE_FILE
    saved_config_file = plugctx._CONFIG_FILE
    saved_states = dict(loader._PLUGIN_STATE)
    saved_services = dict(plugctx._SERVICES)
    saved_panels = {name: dict(group) for name, group in plugctx._PANELS.items()}
    loader.PLUGINS_DIR = root
    loader._STATE_FILE = root / "plugins_state.json"
    plugctx._CONFIG_FILE = root / "plugin_configs.json"
    loader._disabled_cache = None
    loader._PLUGIN_STATE.clear()
    plugctx._SERVICES.clear()
    plugctx._PANELS.clear()
    try:
        yield root
    finally:
        for name in list(loader._PLUGIN_STATE):
            loader.unload_plugin(name)
        loader._PLUGIN_STATE.clear()
        loader._PLUGIN_STATE.update(saved_states)
        plugctx._SERVICES.clear()
        plugctx._SERVICES.update(saved_services)
        plugctx._PANELS.clear()
        plugctx._PANELS.update(saved_panels)
        loader.PLUGINS_DIR = saved_dir
        loader._STATE_FILE = saved_state_file
        plugctx._CONFIG_FILE = saved_config_file
        loader._disabled_cache = None


@pytest.fixture()
def client():
    """最小 app（只挂插件管理路由），不触发主应用 startup。"""
    app = FastAPI()
    app.include_router(plugins_api.router)
    return TestClient(app)


def _write_package(root: Path, name: str, code: str,
                   manifest: dict | None = None) -> Path:
    """在 ``root`` 下写一个目录包（manifest.json + plugin.py）。"""
    pkg = Path(root) / name
    pkg.mkdir(parents=True, exist_ok=True)
    data = {"name": name, "version": "1.0.0"} if manifest is None else manifest
    (pkg / "manifest.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    (pkg / "plugin.py").write_text(code, encoding="utf-8")
    return pkg


def _load(root: Path, name: str) -> str | None:
    """加载 ``root/name`` 这个目录包，返回插件名（失败返回 None）。"""
    return loader.load_plugin(root / name)


#: 三形态面板的插件：三块面板 order 故意乱序（30/20/10），验证接口按 order 排。
KINDS_SRC = '''
def _kv():
    return {"版本": "1.0", "条目数": 3}


def _items():
    return ["甲", {"title": "乙", "subtitle": "副标题", "meta": "P0"}]


def _doc():
    return "# 标题\\n\\n正文一段"


def register(ctx):
    ctx.register_panel("kv", "键值面板", _kv, kind="kv", order=30)
    ctx.register_panel("items", "列表面板", _items, kind="list", order=20,
                       description="列的说明")
    ctx.register_panel("doc", "文档面板", _doc, kind="markdown", order=10)
'''


# ==========================================================================
# 1) 三形态注册 + 列表排序 + 状态透出
# ==========================================================================


def test_three_kinds_listed_and_sorted(panel_sandbox, client) -> None:
    """kv/list/markdown 三块面板都注册成功，列表按 order 排序，状态与注册表一致。"""
    _write_package(panel_sandbox, "panel_kinds", KINDS_SRC)
    assert _load(panel_sandbox, "panel_kinds") == "panel_kinds"

    # 注册表：按 (plugin, order, id) 排序 → doc(10) / items(20) / kv(30)
    specs = plugctx.panel_specs("panel_kinds")
    assert [spec.id for spec in specs] == ["doc", "items", "kv"]
    assert [spec.kind for spec in specs] == ["markdown", "list", "kv"]
    assert specs[1].description == "列的说明"

    # 状态透出：id/title/kind 三项，顺序同注册表
    assert loader.plugin_states()["panel_kinds"]["panels"] == [
        {"id": "doc", "title": "文档面板", "kind": "markdown"},
        {"id": "items", "title": "列表面板", "kind": "list"},
        {"id": "kv", "title": "键值面板", "kind": "kv"},
    ]

    # 列表接口：三条、按 order 排序、带上 description 与 order
    r = client.get("/api/plugins/panels")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert [panel["id"] for panel in body["panels"]] == ["doc", "items", "kv"]
    assert [panel["order"] for panel in body["panels"]] == [10, 20, 30]
    assert body["panels"][0]["plugin"] == "panel_kinds"
    assert body["panels"][1]["description"] == "列的说明"

    # 单块渲染：三种形态各取一份数据
    detail = client.get("/api/plugins/panel_kinds/panels/kv")
    assert detail.status_code == 200, detail.text
    payload = detail.json()
    assert payload["ok"] is True and payload["kind"] == "kv" and payload["error"] == ""
    assert payload["kv"] == [
        {"label": "版本", "value": "1.0"}, {"label": "条目数", "value": "3"}]
    assert payload["items"] == [] and payload["markdown"] == ""

    listed = client.get("/api/plugins/panel_kinds/panels/items").json()
    assert listed["items"] == [
        {"title": "甲", "subtitle": "", "meta": ""},
        {"title": "乙", "subtitle": "副标题", "meta": "P0"},
    ]

    doc = client.get("/api/plugins/panel_kinds/panels/doc").json()
    assert doc["markdown"] == "# 标题\n\n正文一段"

    # 未登记的面板 → 404（前置条件：插件本身是启用的）
    assert client.get("/api/plugins/panel_kinds/panels/nope").status_code == 404


# ==========================================================================
# 2) 严格数据归一
# ==========================================================================

NORM_KV_SRC = '''
def _dict():
    return {"版本": "1.0", "空值": None, "数字": 7}


def _pairs():
    return [["标签", "值"], ["标签2", 22]]


def _dicts():
    return [{"label": "L", "value": "V"}, {"label": "只有标签"}]


def _overlong():
    return {"L" * 100: "V" * 600}


def _many():
    return {f"k{index}": index for index in range(60)}


def _wrong():
    return "我不是键值对"


def register(ctx):
    ctx.register_panel("dict", "字典", _dict, order=10)
    ctx.register_panel("pairs", "配对", _pairs, order=20)
    ctx.register_panel("dicts", "对象", _dicts, order=30)
    ctx.register_panel("overlong", "超长", _overlong, order=40)
    ctx.register_panel("many", "超量", _many, order=50)
    ctx.register_panel("wrong", "类型不符", _wrong, order=60)
'''

NORM_LIST_SRC = '''
def _strings():
    return ["甲", "乙"]


def _objects():
    return [{"title": "T", "subtitle": "S", "meta": "M"}, {"title": "只有标题"}]


def _overflow():
    return [{"title": "T" * 200, "subtitle": "S" * 300, "meta": "M" * 100}
            for _ in range(150)]


def _doc():
    return "x" * 25000


def _wrong():
    return {"不是": "列表"}


def register(ctx):
    ctx.register_panel("strings", "字符串", _strings, kind="list", order=10)
    ctx.register_panel("objects", "对象列表", _objects, kind="list", order=20)
    ctx.register_panel("overflow", "溢出", _overflow, kind="list", order=30)
    ctx.register_panel("doc", "长文档", _doc, kind="markdown", order=40)
    ctx.register_panel("wrong", "类型不符", _wrong, kind="list", order=50)
'''


async def test_normalization_rules(panel_sandbox) -> None:
    """dict/list/str 三种来源都归一到位；超长超量截断；类型不符统一报错。"""
    _write_package(panel_sandbox, "panel_norm_kv", NORM_KV_SRC)
    _write_package(panel_sandbox, "panel_norm_list", NORM_LIST_SRC)
    assert _load(panel_sandbox, "panel_norm_kv") == "panel_norm_kv"
    assert _load(panel_sandbox, "panel_norm_list") == "panel_norm_list"

    # dict → kv（None 归一成空串，数字归一成字符串）
    kv = await plugctx.render_panel("panel_norm_kv", "dict")
    assert kv["ok"] is True and kv["error"] == ""
    assert kv["kv"] == [
        {"label": "版本", "value": "1.0"},
        {"label": "空值", "value": ""},
        {"label": "数字", "value": "7"},
    ]

    # list[[label, value]] / list[{label, value}] 都接受
    pairs = await plugctx.render_panel("panel_norm_kv", "pairs")
    assert pairs["kv"] == [{"label": "标签", "value": "值"},
                           {"label": "标签2", "value": "22"}]
    dicts = await plugctx.render_panel("panel_norm_kv", "dicts")
    assert dicts["kv"] == [{"label": "L", "value": "V"},
                           {"label": "只有标签", "value": ""}]

    # 超长截断：label<=80 / value<=500
    overlong = await plugctx.render_panel("panel_norm_kv", "overlong")
    assert len(overlong["kv"][0]["label"]) == 80
    assert len(overlong["kv"][0]["value"]) == 500

    # 超量截断：kv 最多 50 条
    many = await plugctx.render_panel("panel_norm_kv", "many")
    assert len(many["kv"]) == 50
    assert many["kv"][0] == {"label": "k0", "value": "0"}

    # 类型不符：统一文案 + ok=False（不抛异常）
    wrong = await plugctx.render_panel("panel_norm_kv", "wrong")
    assert wrong["ok"] is False
    assert wrong["error"] == "面板数据格式不符（期望 kv/list/markdown）"
    assert wrong["kv"] == [] and wrong["items"] == [] and wrong["markdown"] == ""

    # list：str 条目与 dict 条目都接受
    strings = await plugctx.render_panel("panel_norm_list", "strings")
    assert strings["items"] == [
        {"title": "甲", "subtitle": "", "meta": ""},
        {"title": "乙", "subtitle": "", "meta": ""},
    ]
    objects = await plugctx.render_panel("panel_norm_list", "objects")
    assert objects["items"] == [
        {"title": "T", "subtitle": "S", "meta": "M"},
        {"title": "只有标题", "subtitle": "", "meta": ""},
    ]

    # 超量 + 超长同时截断：list 最多 100 条，title<=120 / subtitle<=240 / meta<=80
    overflow = await plugctx.render_panel("panel_norm_list", "overflow")
    assert len(overflow["items"]) == 100
    assert len(overflow["items"][0]["title"]) == 120
    assert len(overflow["items"][0]["subtitle"]) == 240
    assert len(overflow["items"][0]["meta"]) == 80

    # markdown 截断到 20000 字符
    doc = await plugctx.render_panel("panel_norm_list", "doc")
    assert doc["kind"] == "markdown" and len(doc["markdown"]) == 20000

    # list 面板拿到 dict → 类型不符
    wrong_list = await plugctx.render_panel("panel_norm_list", "wrong")
    assert wrong_list["ok"] is False
    assert wrong_list["error"] == "面板数据格式不符（期望 kv/list/markdown）"

    # 未注册的插件 / 面板 → None（路由据此转 404）
    assert await plugctx.render_panel("panel_norm_kv", "不存在") is None
    assert await plugctx.render_panel("根本没有这个插件", "dict") is None


# ==========================================================================
# 3) provider 报错 / 超时 → 200 + ok=False
# ==========================================================================

FAIL_SRC = '''
import asyncio
import time


def _boom():
    raise RuntimeError("provider 炸了")


def _slow():
    time.sleep(0.5)
    return {"太慢": "了"}


async def _slow_async():
    await asyncio.sleep(0.5)
    return ["太慢", "了"]


def _still_ok():
    return {"还算": "正常"}


def register(ctx):
    ctx.register_panel("boom", "报错", _boom, order=10)
    ctx.register_panel("slow", "同步慢", _slow, order=20)
    ctx.register_panel("slow_async", "异步慢", _slow_async, kind="list", order=30)
    ctx.register_panel("ok", "正常", _still_ok, order=40)
'''


async def test_provider_error_and_timeout_are_soft(panel_sandbox, client, monkeypatch) -> None:
    """异常 / 同步超时 / 异步超时都折成 ok=False + error，HTTP 仍是 200。"""
    _write_package(panel_sandbox, "panel_fail", FAIL_SRC)
    assert _load(panel_sandbox, "panel_fail") == "panel_fail"
    # 超时预算压到 0.1s：0.5s 的 provider 必然超时，又不用让用例真等 3 秒
    monkeypatch.setattr(plugctx, "_PANEL_RENDER_TIMEOUT", 0.1)

    boom = await plugctx.render_panel("panel_fail", "boom")
    assert boom["ok"] is False
    assert "RuntimeError" in boom["error"] and "provider 炸了" in boom["error"]
    assert boom["kv"] == []

    slow = await plugctx.render_panel("panel_fail", "slow")
    assert slow["ok"] is False and "超时" in slow["error"], slow

    slow_async = await plugctx.render_panel("panel_fail", "slow_async")
    assert slow_async["ok"] is False and "超时" in slow_async["error"], slow_async

    # 同一插件里正常的那块不受影响
    ok = await plugctx.render_panel("panel_fail", "ok")
    assert ok["ok"] is True and ok["kv"] == [{"label": "还算", "value": "正常"}]

    # HTTP 层：provider 报错是 200（「面板坏了」不是「路由不存在」）
    r = client.get("/api/plugins/panel_fail/panels/boom")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is False and "provider 炸了" in body["error"]
    assert body["plugin"] == "panel_fail" and body["title"] == "报错"


# ==========================================================================
# 4) 注册期硬校验 → 加载失败并回滚
# ==========================================================================


def _bad_plugin_source(register_body: str, tool: str) -> str:
    """写一个「先注册工具、再干坏事」的插件：验回滚（工具也不能留）。"""
    return (
        "from backend.tools.base import ToolRegistry\n"
        "def _p():\n"
        "    return {}\n"
        "def register(ctx):\n"
        f"    ToolRegistry.register_func(name='{tool}', description='面板用例工具',\n"
        "        func=lambda **kw: 'ok', is_async=False,\n"
        "        input_schema={'type': 'object', 'properties': {}})\n"
        + register_body
    )


@pytest.mark.parametrize(
    "plugin_name,body,tool,expected",
    [
        ("panel_badid", '    ctx.register_panel("BadId", "标题", _p)\n',
         "panel_badid_tool", "面板 id 不合法"),
        ("panel_badid_digit", '    ctx.register_panel("9lives", "标题", _p)\n',
         "panel_badid_digit_tool", "面板 id 不合法"),
        ("panel_badkind", '    ctx.register_panel("ok", "标题", _p, kind="table")\n',
         "panel_badkind_tool", "kind 不支持"),
        ("panel_emptytitle", '    ctx.register_panel("ok", "   ", _p)\n',
         "panel_emptytitle_tool", "title 不能为空"),
        ("panel_longtitle", '    ctx.register_panel("ok", "标" * 41, _p)\n',
         "panel_longtitle_tool", "不能超过 40 个字符"),
        ("panel_notcallable", '    ctx.register_panel("ok", "标题", "不是函数")\n',
         "panel_notcallable_tool", "provider 必须可调用"),
    ],
)
def test_register_panel_validation_rolls_back(
    panel_sandbox, plugin_name, body, tool, expected
) -> None:
    """非法 panel_id / kind / title / provider → 注册抛错 → 插件加载失败并回滚。"""
    _write_package(panel_sandbox, plugin_name, _bad_plugin_source(body, tool))
    assert _load(panel_sandbox, plugin_name) is None

    state = loader.plugin_states()[plugin_name]
    assert state["loaded"] is False
    assert expected in state["error"], state["error"]
    # 回滚：先前注册的工具不残留，面板也不留半块
    assert ToolRegistry.get(tool) is None, f"{tool} 应随加载失败被回滚"
    assert plugctx.panel_specs(plugin_name) == []
    assert state["panels"] == []


def test_ninth_panel_rejected(panel_sandbox) -> None:
    """第 9 块面板触顶（上限 8）→ 抛 ValueError → 插件加载失败。"""
    body = "".join(
        f'    ctx.register_panel("p{index}", "第{index}块", _p, order={index})\n'
        for index in range(1, 10)
    )
    _write_package(panel_sandbox, "panel_toomany",
                   _bad_plugin_source(body, "panel_toomany_tool"))
    assert _load(panel_sandbox, "panel_toomany") is None
    state = loader.plugin_states()["panel_toomany"]
    assert state["loaded"] is False
    assert "面板数量已达上限 8" in state["error"], state["error"]
    assert plugctx.panel_specs("panel_toomany") == []

    # 同名 id 覆盖不占新名额：正好 8 块（含一次重复登记）仍能加载
    ok_body = "".join(
        f'    ctx.register_panel("p{index}", "第{index}块", _p, order={index})\n'
        for index in range(1, 9)
    ) + '    ctx.register_panel("p8", "覆盖标题", _p, order=8)\n'
    _write_package(panel_sandbox, "panel_eight",
                   _bad_plugin_source(ok_body, "panel_eight_tool"))
    assert _load(panel_sandbox, "panel_eight") == "panel_eight"
    specs = plugctx.panel_specs("panel_eight")
    assert len(specs) == 8
    assert [spec.title for spec in specs if spec.id == "p8"] == ["覆盖标题"]


# ==========================================================================
# 5) 卸载 / 全局清理
# ==========================================================================


def test_unload_and_cleanup_all(panel_sandbox, client) -> None:
    """卸载后面板消失、单块路由 404；cleanup_all_plugins 清空整张表。"""
    _write_package(panel_sandbox, "panel_kinds", KINDS_SRC)
    assert _load(panel_sandbox, "panel_kinds") == "panel_kinds"
    assert client.get("/api/plugins/panel_kinds/panels/kv").status_code == 200

    # 注：unload_plugin 的返回值是「有没有移除**工具**」，本插件只注册面板 → False；
    # 面板的撤销与否看状态表与注册表（下面两条断言才是本用例的重点）。
    loader.unload_plugin("panel_kinds")
    assert "panel_kinds" not in loader.plugin_states()
    assert "panel_kinds" not in plugctx._PANELS
    assert plugctx.panel_specs("panel_kinds") == []
    assert client.get("/api/plugins/panel_kinds/panels/kv").status_code == 404
    assert client.get("/api/plugins/panels").json()["panels"] == []

    # 重新加载 → cleanup_all_plugins 收走全部面板（应用 lifespan 收尾走这条）
    assert _load(panel_sandbox, "panel_kinds") == "panel_kinds"
    assert plugctx.panel_specs("panel_kinds")
    assert "panel_kinds" in plugctx.cleanup_all_plugins()
    assert plugctx._PANELS == {}
    assert plugctx.panel_specs() == []


def test_disabled_plugin_hidden_from_list(panel_sandbox, client) -> None:
    """禁用插件后：列表接口不再回它的面板，单块路由 404，状态里 panels 为空。"""
    _write_package(panel_sandbox, "panel_kinds", KINDS_SRC)
    assert _load(panel_sandbox, "panel_kinds") == "panel_kinds"
    assert len(client.get("/api/plugins/panels").json()["panels"]) == 3

    assert loader.set_disabled("panel_kinds", True) is True
    assert client.get("/api/plugins/panels").json()["panels"] == []
    assert client.get("/api/plugins/panel_kinds/panels/kv").status_code == 404
    assert loader.plugin_states()["panel_kinds"]["panels"] == []


# ==========================================================================
# 6) 路径穿越：插件名含 ".." → 404
# ==========================================================================


async def test_bad_plugin_name_is_404(panel_sandbox, client) -> None:
    """插件名不合法（含 ``..`` / 空格 / 斜杠）一律 404，不查注册表。"""
    _write_package(panel_sandbox, "panel_kinds", KINDS_SRC)
    assert _load(panel_sandbox, "panel_kinds") == "panel_kinds"

    # 直接调 handler：这是绕过 HTTP 层的归一化、真正落到校验分支的那条路径
    for bad in ("..", "../panel_kinds", "panel/kinds", "panel kinds", ""):
        response = await plugins_api.api_plugin_panel_data(bad, "kv")
        assert response.status_code == 404, f"{bad!r} 应 404，实际 {response.status_code}"

    # HTTP 层：编码过的 .. 也 404
    assert client.get("/api/plugins/..%2F..%2Fetc/panels/kv").status_code == 404
    assert client.get("/api/plugins/.../panels/kv").status_code == 404
