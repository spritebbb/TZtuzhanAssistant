# -*- coding: utf-8 -*-
"""目录插件 ``plugins/web_search/`` 回归：包加载、双工具同 owner、配置面板、抓取安全、卸载。

这个插件是「web_search + web_fetch 收编」的落点，因此这里的断言覆盖四类风险：

1. **包加载**：目录包必须被识别成 ``kind == "package"``（manifest 自描述而不是
   单文件），两个工具都注册且 ``owner`` 都是插件名——owner 写错会让 web_fetch
   在卸载时变成摘不掉的孤儿工具；
2. **配置面**：``/api/plugins/web_search/config`` 能读写，保存后**立刻**清掉搜索
   TTL 缓存（否则改了 key 还要等十分钟才生效）；插件面板里填的 key 与
   ``DEEPSEEK_API_KEY`` 等价可用；
3. **抓取安全**：SSRF 拒绝、302 逐跳复检（含跳到内网）、2MB 上限、正文提取与
   3000 字截断——这四条是 ``web_fetch`` 的安全机制，不许因为「搬家」丢一条；
4. **卸载清理**：工具、配置监听、模块缓存都要随之消失。
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.core import search as core_search  # noqa: E402
from backend.plugins import context as plugctx  # noqa: E402
from backend.plugins import loader  # noqa: E402
from backend.tools.base import ToolRegistry  # noqa: E402

PLUGIN = "web_search"
_TOOLS = {"web_search", "web_fetch"}
_CONFIG_KEYS = ["api_key", "api_mode", "base_url", "model", "timeout", "fetch_timeout"]


# --------------------------------------------------------------------------- #
# 夹具 / 小工具
# --------------------------------------------------------------------------- #


@pytest.fixture()
def plugin_module():
    """加载真实的目录包并返回插件模块；收尾卸载（不留全局注册表残留）。"""
    source = loader.resolve_plugin_source(PLUGIN)
    assert source is not None, "plugins/web_search/ 应能被发现"
    assert loader.load_plugin(source) == PLUGIN, loader.plugin_states().get(PLUGIN)
    try:
        yield sys.modules[f"plugin_{PLUGIN}"]
    finally:
        loader.unload_plugin(PLUGIN)
        core_search.clear_cache()


def _client() -> TestClient:
    """只挂插件管理路由的最小 app（不触发主应用 startup）。"""
    from backend.api import plugins as plugins_api

    app = FastAPI()
    app.include_router(plugins_api.router)
    return TestClient(app)


class _FakeResp:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def read(self, size: int = -1) -> bytes:
        return self._payload[:size] if size and size > 0 else self._payload

    def __enter__(self) -> "_FakeResp":
        return self

    def __exit__(self, *exc_info) -> bool:
        return False


def _install_fetch(monkeypatch, plugin_mod, *, pages: list, fail_at: int | None = None,
                   ip: str = "93.184.216.34") -> dict:
    """把抓取的 DNS 校验与 opener 换成假的，记录每一跳的 URL 与超时。"""
    state: dict = {"urls": [], "timeouts": [], "index": 0, "handlers": None}

    def fake_resolve(url: str):
        state["urls"].append(url)
        if fail_at is not None and len(state["urls"]) == fail_at:
            return False, "（出于安全考虑，不支持访问本地/内网地址）", None
        return True, "", ip

    class _Opener:
        def __init__(self, resolved_ip: str, *handlers) -> None:
            state["handlers"] = handlers
            state["ip"] = resolved_ip

        def open(self, req, timeout=None):
            state["timeouts"].append(timeout)
            page = pages[state["index"]]
            state["index"] += 1
            if isinstance(page, Exception):
                raise page
            return _FakeResp(page)

    monkeypatch.setattr(plugin_mod, "resolve_public_url", fake_resolve)
    monkeypatch.setattr(plugin_mod, "build_pinned_opener",
                        lambda resolved_ip, *handlers: _Opener(resolved_ip, *handlers))
    return state


# --------------------------------------------------------------------------- #
# 1) 目录包加载与工具归属
# --------------------------------------------------------------------------- #


def test_manifest_declares_package_and_schema() -> None:
    source = loader.resolve_plugin_source(PLUGIN)
    assert source is not None and source.kind == "package", source
    assert source.entry.resolve() == (source.root / "plugin.py").resolve(), source.entry

    manifest = json.loads((source.root / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "联网搜索与网页抓取"
    assert manifest["version"] == "2.0.0"
    assert manifest["entry"] == "plugin.py"
    assert manifest["author"] == "tuzhan"
    assert manifest["description"], "manifest 必须有 description"
    assert list(manifest["config_schema"]) == _CONFIG_KEYS

    schema = manifest["config_schema"]
    assert schema["api_key"]["default"] == "" and schema["api_key"]["max_length"] == 256
    assert schema["api_mode"]["default"] == "tools"
    assert [opt["value"] for opt in schema["api_mode"]["options"]] == ["tools", "anthropic"]
    assert schema["base_url"]["default"] == "https://api.deepseek.com"
    assert schema["base_url"]["max_length"] == 300
    assert schema["model"]["default"] == "deepseek-flash"
    assert (schema["timeout"]["default"], schema["timeout"]["min"],
            schema["timeout"]["max"], schema["timeout"]["step"]) == (20, 5, 120, 1)
    assert (schema["fetch_timeout"]["default"], schema["fetch_timeout"]["min"],
            schema["fetch_timeout"]["max"]) == (15, 5, 60)


def test_both_tools_registered_with_plugin_owner(plugin_module) -> None:
    st = loader.plugin_states()[PLUGIN]
    assert st["kind"] == "package" and st["loaded"] and not st["error"], st
    assert st["display_name"] == "联网搜索与网页抓取", st
    assert set(st["tools"]) == _TOOLS, st["tools"]

    for name in _TOOLS:
        tool = ToolRegistry.get(name)
        assert tool is not None, f"{name} 未注册"
        assert tool.owner == PLUGIN, (name, tool.owner)


def test_web_search_tool_rejects_empty_query(plugin_module) -> None:
    out = asyncio.run(plugin_module._web_search(""))
    assert str(out) == "（搜索缺少关键词）", out


def test_web_search_tool_passes_failure_reason_through(plugin_module, monkeypatch) -> None:
    """求证失败时把 reason 原样透传（绝不伪装成「没有搜到相关内容」）。"""
    failed = {"status": "failed", "reason": "DeepSeek 搜索超时（20s）", "evidence": []}
    monkeypatch.setattr(plugin_module, "verify_search", lambda query: failed)
    out = asyncio.run(plugin_module._web_search("最新新闻"))
    assert "搜索服务暂时不可用" in out and "超时" in out, out


def test_web_search_tool_formats_evidence(plugin_module, monkeypatch) -> None:
    report = {
        "status": "supported",
        "agreement": "not_comparable",
        "evidence": [
            {"id": "E1", "title": "官方公告", "snippet": "已发布", "url": "https://a.example/1"},
            {"id": "E2", "title": "第二来源", "snippet": "细节", "url": "https://b.example/2"},
        ],
    }
    monkeypatch.setattr(plugin_module, "verify_search", lambda query: report)
    out = asyncio.run(plugin_module._web_search("发布会"))
    assert "求证状态：已取得至少两个独立站点来源" in out, out
    assert "不要宣称数值一致" in out, out
    assert "[E1] 官方公告" in out and "https://b.example/2" in out, out


# --------------------------------------------------------------------------- #
# 2) 配置面板读写与缓存失效
# --------------------------------------------------------------------------- #


def test_config_api_roundtrip_invalidates_search_cache(plugin_module, monkeypatch) -> None:
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    # 本机 .env 若填了 LLM_API_KEY，DeepSeek 域名下会「主 Key 自动复用」，
    # 那样初始态就已经算配好了——显式清掉，断言才测的是插件配置这条路。
    monkeypatch.setattr(core_search.config, "llm_api_key", "")
    core_search.clear_cache()
    assert core_search.is_search_configured() is False, "初始态不该有 key"

    client = _client()
    url = f"/api/plugins/{PLUGIN}/config"
    r = client.get(url)
    assert r.status_code == 200, r.text
    body = r.json()
    assert [item["key"] for item in body["config_schema"]] == _CONFIG_KEYS, body["config_schema"]
    assert body["values"]["api_mode"] == "tools"
    assert body["values"]["base_url"] == "https://api.deepseek.com"

    # 先塞一条缓存，验证「保存配置 → 立刻失效」
    core_search._search_cache["sentinel"] = (time.time() + 600, [], time.time())

    r = client.put(url, json={"values": {
        "api_key": "sk-panel-1234567890",
        "api_mode": "anthropic",
        "timeout": 30,
        "fetch_timeout": 20,
    }})
    assert r.status_code == 200, r.text
    assert r.json()["values"]["api_mode"] == "anthropic", r.text
    assert core_search._search_cache == {}, "配置变更必须清掉搜索 TTL 缓存"
    assert core_search.is_search_configured() is True, "面板里配的 key 要能直接用"

    saved = json.loads(Path(plugctx._CONFIG_FILE).read_text(encoding="utf-8"))
    assert saved[PLUGIN]["api_key"] == "sk-panel-1234567890", saved
    assert saved[PLUGIN]["timeout"] == 30, saved

    # HTTP GET / 空串或 **** 更新均脱敏且不覆盖已保存明文密钥
    g = client.get(url)
    assert g.status_code == 200 and g.json()["values"]["api_key"] == "****", g.text
    r_keep = client.put(url, json={"values": {"api_key": "****", "timeout": 25}})
    assert r_keep.status_code == 200 and r_keep.json()["values"]["api_key"] == "****", r_keep.text
    saved_after = json.loads(Path(plugctx._CONFIG_FILE).read_text(encoding="utf-8"))
    assert saved_after[PLUGIN]["api_key"] == "sk-panel-1234567890", saved_after
    r_empty = client.put(url, json={"values": {"api_key": ""}})
    assert r_empty.status_code == 200 and r_empty.json()["values"]["api_key"] == "****", r_empty.text
    assert json.loads(Path(plugctx._CONFIG_FILE).read_text(encoding="utf-8"))[PLUGIN]["api_key"] == "sk-panel-1234567890"


def test_config_api_rejects_bad_values(plugin_module) -> None:
    """未知 key / 类型不符 / 越界 / select 越界一律 400（schema 校验仍然生效）。"""
    client = _client()
    url = f"/api/plugins/{PLUGIN}/config"
    for values in (
        {"nope": 1},
        {"timeout": 1},
        {"timeout": 999},
        {"fetch_timeout": 61},
        {"api_mode": "openai"},
        {"api_key": 123},
        {"api_key": "k" * 300},
    ):
        r = client.put(url, json={"values": values})
        assert r.status_code == 400, (values, r.status_code, r.text)


# --------------------------------------------------------------------------- #
# 3) web_fetch 安全机制回归
# --------------------------------------------------------------------------- #


def test_fetch_rejects_private_target(plugin_module, monkeypatch) -> None:
    state = _install_fetch(monkeypatch, plugin_module, pages=[b""], fail_at=1)
    out = plugin_module._fetch_sync("http://127.0.0.1/secret", 15)
    assert "不支持访问本地/内网地址" in out, out
    assert state["timeouts"] == [], "校验失败时不该真的开连接"


def test_fetch_follows_redirect_and_rechecks_each_hop(plugin_module, monkeypatch) -> None:
    redirect = urllib.error.HTTPError(
        "https://example.com/a", 302, "Found", {"Location": "/next"}, None,
    )
    page = b"<html><body><p>hello <b>world</b></p></body></html>"
    state = _install_fetch(monkeypatch, plugin_module, pages=[redirect, page])

    out = plugin_module._fetch_sync("https://example.com/a", 15)

    assert out == "hello world", out
    assert state["urls"] == ["https://example.com/a", "https://example.com/next"], state["urls"]
    assert state["ip"] == "93.184.216.34", "连接必须钉在校验过的 IP 上"


def test_fetch_blocks_redirect_into_private_network(plugin_module, monkeypatch) -> None:
    """302 → 内网：第二跳复检必须拦下来（这是 SSRF 最经典的绕过形态）。"""
    redirect = urllib.error.HTTPError(
        "https://example.com/a", 302, "Found",
        {"Location": "http://169.254.169.254/latest/meta-data/"}, None,
    )
    state = _install_fetch(monkeypatch, plugin_module, pages=[redirect], fail_at=2)

    out = plugin_module._fetch_sync("https://example.com/a", 15)

    assert "不支持访问本地/内网地址" in out, out
    assert state["urls"][-1] == "http://169.254.169.254/latest/meta-data/", state["urls"]


def test_fetch_stops_when_redirect_has_no_location(plugin_module, monkeypatch) -> None:
    redirect = urllib.error.HTTPError("https://example.com/a", 302, "Found", {}, None)
    _install_fetch(monkeypatch, plugin_module, pages=[redirect])
    out = plugin_module._fetch_sync("https://example.com/a", 15)
    assert "重定向缺少 Location" in out, out


def test_fetch_rejects_oversized_page(plugin_module, monkeypatch) -> None:
    _install_fetch(monkeypatch, plugin_module,
                   pages=[b"x" * (2 * 1024 * 1024 + 1)])
    out = plugin_module._fetch_sync("https://example.com/big", 15)
    assert "超过 2MB" in out, out


def test_fetch_extracts_body_text_and_truncates(plugin_module, monkeypatch) -> None:
    long_text = "字" * 5000
    page = f"<html><head><title>t</title></head><body><p>{long_text}</p></body></html>".encode()
    _install_fetch(monkeypatch, plugin_module, pages=[page])

    out = plugin_module._fetch_sync("https://example.com/long", 15)

    assert "<" not in out and "title" not in out, "标签必须被剥掉、只留正文"
    assert out.endswith("...（已截断）"), out[-20:]
    assert len(out) == 3000 + len("...（已截断）"), len(out)


def test_fetch_timeout_comes_from_plugin_config(plugin_module, monkeypatch) -> None:
    """抓取超时读 ``ctx.config['fetch_timeout']`` 并夹在 [5, 60]。"""
    page = b"<html><body>ok</body></html>"

    for raw, expected in ((30, 30), (999, 60), (1, 5), (None, 15), ("bad", 15)):
        state = _install_fetch(monkeypatch, plugin_module, pages=[page])
        monkeypatch.setattr(
            plugin_module, "_CTX",
            SimpleNamespace(config=SimpleNamespace(get=lambda key, default=None, _v=raw: _v)),
        )
        assert plugin_module._fetch_timeout() == expected, (raw, plugin_module._fetch_timeout())
        assert plugin_module._fetch_sync("https://example.com/t", plugin_module._fetch_timeout())
        assert state["timeouts"] == [expected], (raw, state["timeouts"])


def test_fetch_tool_uses_timeout_and_reports_errors(plugin_module, monkeypatch) -> None:
    _install_fetch(monkeypatch, plugin_module, pages=[OSError("boom")])
    out = asyncio.run(plugin_module._web_fetch("https://example.com/x"))
    assert "抓取失败" in out, out

    out = asyncio.run(plugin_module._web_fetch(""))
    assert str(out) == "（缺少 URL）", out


# --------------------------------------------------------------------------- #
# 4) 卸载清理
# --------------------------------------------------------------------------- #


def test_unload_removes_tools_listener_and_module() -> None:
    source = loader.resolve_plugin_source(PLUGIN)
    assert loader.load_plugin(source) == PLUGIN
    assert plugctx._CONFIG_LISTENERS.get(PLUGIN), "register 时应登记配置监听"
    assert ToolRegistry.get("web_fetch") is not None

    assert loader.unload_plugin(PLUGIN) is True

    for name in _TOOLS:
        assert ToolRegistry.get(name) is None, f"{name} 应随卸载移除"
    assert plugctx._CONFIG_LISTENERS.get(PLUGIN) in (None, []), "配置监听应被摘掉"
    assert f"plugin_{PLUGIN}" not in sys.modules, "模块缓存应被清掉"
    assert PLUGIN not in loader.plugin_states()
