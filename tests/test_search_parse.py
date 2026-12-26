# -*- coding: utf-8 -*-
"""DeepSeek 官方搜索解析回归：两套协议的字段映射、128 字符截断、TTL 上限、失败可见性。

为什么这几条值得单独盯着：
- ``/v1/tools/search`` 对 ``query`` 有 128 字符硬上限（超过直接 422），而模型
  生成的搜索词经常是一整句——不截断就是「偶发 422」，很难复现；
- ``/v1/messages`` 的来源可能落在 ``web_search_tool_result`` 块里，也可能只
  以正文块 ``citations`` 的形式出现；两条都要能解析，否则第二种会静默空结果；
- 空结果与「搜索失败」必须区分：伪装成「没有搜到」，模型就会用训练知识硬答。
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("TZTUZHAN_DATA_DIR", tempfile.mkdtemp(prefix="tztuzhan_test_search_parse_"))
os.environ.setdefault("MEMORY_V2", "0")

from backend.core import search as s  # noqa: E402


# --------------------------------------------------------------------------- #
# 假传输层（不联网）
# --------------------------------------------------------------------------- #


class _Resp:
    """最小 HTTP 响应替身。"""

    def __init__(self, status_code: int = 200, payload: dict | None = None,
                 *, bad_json: bool = False) -> None:
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self._bad_json = bad_json

    def json(self) -> dict:
        if self._bad_json:
            raise ValueError("Expecting value: line 1 column 1 (char 0)")
        return self._payload


def _install_transport(monkeypatch, *, response: _Resp | None = None,
                       exc: Exception | None = None) -> list[dict]:
    """把 ``httpx.Client`` 换成不联网的假实现，返回调用记录（url/headers/body/kwargs）。"""
    calls: list[dict] = []

    class _FakeClient:
        def __init__(self, **kwargs) -> None:
            self._kwargs = kwargs
            calls.append({"kwargs": kwargs})

        def __enter__(self) -> "_FakeClient":
            return self

        def __exit__(self, *exc_info) -> bool:
            return False

        def post(self, url, headers=None, json=None):  # noqa: A002 - 与 httpx 形参同名
            calls[-1].update({"url": url, "headers": dict(headers or {}), "body": dict(json or {})})
            if exc is not None:
                raise exc
            return response if response is not None else _Resp()

    monkeypatch.setattr(s.httpx, "Client", _FakeClient)
    return calls


@pytest.fixture(autouse=True)
def _clean_search_state():
    """每个用例前后都清缓存与 last_error（模块级全局，必须显式复位）。"""
    s.clear_cache()
    s.web_search_last_error = ""
    yield
    s.clear_cache()
    s.web_search_last_error = ""


def _env(monkeypatch, *, key: str = "sk-test-parse-abcdef", mode: str | None = None,
         base: str | None = None, model: str | None = None, llm_proxy: str = "") -> None:
    """钉住搜索参数（环境变量优先于插件配置，测试里不写插件配置）。"""
    for name, value in (
        ("DEEPSEEK_API_KEY", key),
        ("DEEPSEEK_SEARCH_MODE", mode),
        ("DEEPSEEK_SEARCH_BASE_URL", base),
        ("DEEPSEEK_SEARCH_MODEL", model),
    ):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    monkeypatch.setattr(s.config, "search_enabled", True)
    monkeypatch.setattr(s.config, "llm_proxy", llm_proxy)


_TOOLS_PAYLOAD = {
    "id": "search-1",
    "results": [
        {
            "title": "RAG 入门",
            "url": "https://example.com/rag",
            "summary": "检索增强生成概览",
            "rerank_score": 0.87,
        },
        {
            "title": "向量数据库",
            "url": "https://example.org/vec",
            "snippet": "向量检索基础",
        },
        {"title": "忽略我", "url": ""},
    ],
}


# --------------------------------------------------------------------------- #
# 协议 A：/v1/tools/search
# --------------------------------------------------------------------------- #


def test_tools_protocol_endpoint_headers_and_parse(monkeypatch) -> None:
    """/v1/tools/search：地址拼接、Bearer 头、summary→snippet、rerank_score 透传。"""
    _env(monkeypatch, base="https://api.deepseek.com")
    calls = _install_transport(monkeypatch, response=_Resp(200, _TOOLS_PAYLOAD))

    results = s.web_search("RAG 是什么", 5)

    assert len(calls) == 1, calls
    call = calls[0]
    assert call["url"] == "https://api.deepseek.com/v1/tools/search", call["url"]
    assert call["headers"]["Authorization"] == "Bearer sk-test-parse-abcdef"
    assert call["headers"]["Content-Type"] == "application/json"
    assert call["body"] == {"query": "rag 是什么", "count": 5, "need_content": False}, call["body"]
    assert call["kwargs"]["trust_env"] is False, "必须显式不读系统代理"
    assert "proxy" not in call["kwargs"], "未配 LLM_PROXY 时不许挂代理"

    assert [row["url"] for row in results] == [
        "https://example.com/rag", "https://example.org/vec", "",
    ]
    assert results[0]["snippet"] == "检索增强生成概览", results[0]
    assert results[0]["rerank_score"] == 0.87, results[0]
    assert results[1]["snippet"] == "向量检索基础", results[1]
    assert all(row["provider"] == "deepseek" for row in results), results
    assert s.last_error() == ""


def test_tools_protocol_endpoint_normalization_variants(monkeypatch) -> None:
    """三种 base_url 形态都收敛到同一个 endpoint（不拼出 //v1/... 或双层 v1）。"""
    _env(monkeypatch)
    cases = {
        "https://api.deepseek.com/": "https://api.deepseek.com/v1/tools/search",
        "https://api.deepseek.com/v1": "https://api.deepseek.com/v1/tools/search",
        "https://api.deepseek.com/v1/tools/search": "https://api.deepseek.com/v1/tools/search",
    }
    for base, expected in cases.items():
        calls = _install_transport(monkeypatch, response=_Resp(200, _TOOLS_PAYLOAD))
        monkeypatch.setenv("DEEPSEEK_SEARCH_BASE_URL", base)
        s.web_search("测试", 3, force_refresh=True)
        assert calls[-1]["url"] == expected, (base, calls[-1]["url"])


def test_tools_query_is_truncated_to_128_chars(monkeypatch) -> None:
    """超过 128 字符的搜索词必须在请求前截断（否则 API 直接 422）。"""
    _env(monkeypatch)
    calls = _install_transport(monkeypatch, response=_Resp(200, _TOOLS_PAYLOAD))

    s.web_search("搜" * 300, 5)

    body = calls[0]["body"]
    assert len(body["query"]) == 128, len(body["query"])
    assert body["query"] == "搜" * 128


def test_count_is_clamped_into_api_range(monkeypatch) -> None:
    """``max_results`` 写坏/越界时收敛到 [1, 50]，不把陌生数字透给接口。"""
    _env(monkeypatch)
    calls = _install_transport(monkeypatch, response=_Resp(200, _TOOLS_PAYLOAD))
    s.web_search("测试", 999, force_refresh=True)
    assert calls[-1]["body"]["count"] == 50
    calls = _install_transport(monkeypatch, response=_Resp(200, _TOOLS_PAYLOAD))
    s.web_search("测试", 0, force_refresh=True)
    assert calls[-1]["body"]["count"] == 1


# --------------------------------------------------------------------------- #
# 协议 B：/anthropic/v1/messages
# --------------------------------------------------------------------------- #


def test_anthropic_protocol_request_and_tool_result_parse(monkeypatch) -> None:
    """anthropic 模式：x-api-key 头、model/tools/messages 体、工具结果块解析 + url 去重。"""
    _env(monkeypatch, key="sk-ant-parse-123456", mode="anthropic",
         base="https://api.deepseek.com/anthropic/v1", model="deepseek-flash")
    payload = {
        "content": [
            {"type": "text", "text": "见下"},
            {
                "type": "web_search_tool_result",
                "content": [
                    {"type": "web_search_result", "title": "官方公告",
                     "url": "https://example.com/a", "snippet": "已发布"},
                    {"type": "web_search_result", "title": "同页重复",
                     "url": "https://example.com/a", "snippet": "重复"},
                    {"type": "web_search_result", "title": "第二来源",
                     "url": "https://example.org/b", "snippet": "细节"},
                ],
            },
        ]
    }
    calls = _install_transport(monkeypatch, response=_Resp(200, payload))

    results = s.web_search("最新发布会", 4)

    call = calls[0]
    assert call["url"] == "https://api.deepseek.com/anthropic/v1/messages", call["url"]
    assert call["headers"]["x-api-key"] == "sk-ant-parse-123456"
    assert call["headers"]["anthropic-version"] == "2023-06-01"
    assert call["body"]["model"] == "deepseek-flash"
    assert call["body"]["max_tokens"] == 1024
    assert call["body"]["tools"] == [
        {"type": "deepseek_web_search", "name": "deepseek_web_search"}
    ]
    assert call["body"]["messages"] == [
        {"role": "user", "content": "请联网搜索并列出相关来源：最新发布会"}
    ]
    assert [row["url"] for row in results] == [
        "https://example.com/a", "https://example.org/b",
    ], results
    assert results[0]["title"] == "官方公告" and results[0]["snippet"] == "已发布"


def test_anthropic_citations_fallback(monkeypatch) -> None:
    """工具结果块为空时，正文块 citations 必须补上来源（按 url 去重）。"""
    _env(monkeypatch, mode="anthropic")
    payload = {
        "content": [
            {
                "type": "text",
                "text": "结论在这里",
                "citations": [
                    {"url": "https://example.com/c", "title": "引用一", "cited_text": "正文一"},
                    {"url": "https://example.org/d", "title": "引用二", "cited_text": "正文二"},
                    {"url": "https://example.com/c", "title": "重复引用"},
                ],
            },
            {"type": "web_search_tool_result", "content": []},
        ]
    }
    _install_transport(monkeypatch, response=_Resp(200, payload))

    results = s.web_search("某结论", 5)

    assert [row["url"] for row in results] == [
        "https://example.com/c", "https://example.org/d",
    ], results
    assert results[0]["snippet"] == "正文一", results[0]
    assert results[1]["title"] == "引用二"


def test_base_url_with_anthropic_implies_anthropic_mode(monkeypatch) -> None:
    """没写 api_mode 时，base_url 含 /anthropic 就按 anthropic 协议走。"""
    _env(monkeypatch, base="https://api.deepseek.com/anthropic")
    calls = _install_transport(monkeypatch, response=_Resp(200, {"content": []}))
    s.web_search("测试", 3)
    assert calls[0]["url"] == "https://api.deepseek.com/anthropic/v1/messages", calls[0]["url"]
    assert "x-api-key" in calls[0]["headers"]


# --------------------------------------------------------------------------- #
# 缓存 TTL 与失败可见性
# --------------------------------------------------------------------------- #


def test_cache_ttl_is_bounded() -> None:
    """基础 TTL ≤ 10 分钟；时效/新闻/通用查询各有上限，最长不超过 24 小时。"""
    assert s._SEARCH_CACHE_TTL <= 10 * 60, f"缓存 TTL 过长: {s._SEARCH_CACHE_TTL}s"
    assert s.cache_ttl_for("今天气温") == 2 * 60
    assert s.cache_ttl_for("最新新闻") == 5 * 60
    assert s.cache_ttl_for("历史资料") == 24 * 60 * 60
    for query in ("今天气温", "最新新闻", "历史资料", "", "价格 汇率 现在 发布"):
        assert 0 < s.cache_ttl_for(query) <= 24 * 60 * 60, query


def test_empty_results_are_not_cached(monkeypatch) -> None:
    """空结果不入缓存：下一次调用必须重新请求（不能把「这次失败」冻住一整天）。"""
    _env(monkeypatch)
    _install_transport(monkeypatch, response=_Resp(200, {"results": []}))
    assert s.web_search("查不到的东西", 5) == []
    assert s.last_error(), "空结果必须留下原因"

    calls = _install_transport(monkeypatch, response=_Resp(200, _TOOLS_PAYLOAD))
    assert s.web_search("查不到的东西", 5), "第二次应重新请求并拿到结果"
    assert len(calls) == 1


def test_failed_search_is_visible_in_tool_text(monkeypatch) -> None:
    """求证链路失败时，web_search 工具必须把原因如实透传（不伪装成「没有搜到」）。"""
    from plugins.web_search import plugin as plugin_mod

    failed = {
        "status": "failed",
        "reason": "DeepSeek 鉴权失败（HTTP 401，请检查 DEEPSEEK_API_KEY）",
        "evidence": [],
    }
    monkeypatch.setattr(plugin_mod, "verify_search", lambda query: failed)
    out = asyncio.run(plugin_mod._web_search("随便搜点什么"))

    assert "搜索服务暂时不可用" in out, out
    assert "HTTP 401" in out, out
