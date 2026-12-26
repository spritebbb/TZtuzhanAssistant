# -*- coding: utf-8 -*-
"""DeepSeek 搜索路由回归：单通道（无降级）、参数优先级、HTTP 错误文案、凭据脱敏、SSRF、缓存。

这里的每一条都对应一次「看似能用、其实悄悄说谎」的事故形态：

- **没有降级链**：Bing/DDG/博查/Tavily 已物理删除。留下任何一条「失败就换引擎」
  的分支，用户就永远看不到「搜索坏了」——只会看到模型凭空编的答案；
- **参数优先级**：``api_key`` 插件配置 > 环境变量 > DeepSeek 域名复用主 Key（其余参数环境变量 > 插件配置），且**不**读旧 ``SEARCH_API_KEY`` /
  ``TAVILY_API_KEY`` / ``LLM_API_KEY``（拿错 key 等于拿别人的账户付费）；
- **错误文案**：401/402/422/429/5xx/超时各有各的原因，混成一句「搜索失败」
  用户没法自救；
- **凭据脱敏**：``web_search_last_error`` 会经 ``/api/meta`` 直达前端与日志，
  里面不许出现 ``sk-...`` / ``Bearer ...``；
- **SSRF**：``base_url`` 是用户可配项，指到 ``http://127.0.0.1`` 就等于把带
  Bearer key 的 POST 送进本机；
- **缓存**：命中即不发请求，``clear_cache()`` 之后必须重新请求。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("TZTUZHAN_DATA_DIR", tempfile.mkdtemp(prefix="tztuzhan_test_search_route_"))
os.environ.setdefault("MEMORY_V2", "0")

from backend.core import search as s  # noqa: E402

_TOOLS_PAYLOAD = {
    "results": [
        {"title": "结果一", "url": "https://example.com/1", "summary": "摘要一"},
        {"title": "结果二", "url": "https://example.org/2", "summary": "摘要二"},
    ]
}


# --------------------------------------------------------------------------- #
# 假传输层
# --------------------------------------------------------------------------- #


class _Resp:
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
    calls: list[dict] = []

    class _FakeClient:
        def __init__(self, **kwargs) -> None:
            calls.append({"kwargs": kwargs})

        def __enter__(self) -> "_FakeClient":
            return self

        def __exit__(self, *exc_info) -> bool:
            return False

        def post(self, url, headers=None, json=None):  # noqa: A002
            calls[-1].update({"url": url, "headers": dict(headers or {}), "body": dict(json or {})})
            if exc is not None:
                raise exc
            return response if response is not None else _Resp(200, _TOOLS_PAYLOAD)

    monkeypatch.setattr(s.httpx, "Client", _FakeClient)
    return calls


@pytest.fixture(autouse=True)
def _clean_search_state(monkeypatch):
    """每个用例前后清缓存 / last_error，并把搜索相关环境变量拔干净。

    用 ``monkeypatch`` 而不是直接改 ``os.environ``：这个 fixture 会删掉
    ``SEARCH_API_KEY`` 这类历史变量，直接 pop 会把进程环境改到用例之外。
    """
    for name in (
        "DEEPSEEK_API_KEY", "DEEPSEEK_SEARCH_MODE",
        "DEEPSEEK_SEARCH_BASE_URL", "DEEPSEEK_SEARCH_MODEL",
        "SEARCH_API_KEY", "TAVILY_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    s.clear_cache()
    s.web_search_last_error = ""
    yield
    s.clear_cache()
    s.web_search_last_error = ""


def _base_env(monkeypatch, key: str = "sk-test-route-abcdef") -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", key)
    monkeypatch.delenv("DEEPSEEK_SEARCH_MODE", raising=False)
    monkeypatch.delenv("DEEPSEEK_SEARCH_BASE_URL", raising=False)
    monkeypatch.setattr(s.config, "search_enabled", True)
    monkeypatch.setattr(s.config, "llm_proxy", "")
    monkeypatch.setattr(s.config, "search_api_key", "")
    monkeypatch.setattr(s.config, "deepseek_search_timeout", 20)
    # 显式隔离「主 Key 自动复用」通道：本机 .env 里若有真实的 LLM_API_KEY，
    # 会让下面「缺 key」的断言变成假红（config 在 import 时就吃进了环境变量）。
    # 需要复用的用例自己把它设回来。
    monkeypatch.setattr(s.config, "llm_api_key", "")


def _write_plugin_config(values: dict) -> None:
    """把 ``web_search`` 插件配置写进当前数据目录（等价于面板里保存一次）。"""
    path = Path(s.config.data_dir) / "plugin_configs.json"
    data = {}
    if path.is_file():
        data = json.loads(path.read_text(encoding="utf-8"))
    data["web_search"] = values
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    # mtime 精度可能撞车（同一秒内多次写盘），显式推后保证缓存键变化
    future = time.time() + 5
    os.utime(path, (future, future))
    s.clear_cache()


# --------------------------------------------------------------------------- #
# 1) 单通道：旧引擎与降级链必须消失
# --------------------------------------------------------------------------- #


def test_legacy_engines_are_gone() -> None:
    """旧引擎函数、provider 路由表、CJK 分流、ddgs 依赖全部物理删除。"""
    for name in (
        "_bing_search", "_ddg_search", "_bocha_search", "_tavily_search",
        "_provider_order", "_has_cjk",
    ):
        assert not hasattr(s, name), f"{name} 应已删除（禁止任何降级路径）"
    source = Path(s.__file__).read_text(encoding="utf-8")
    for forbidden in ("ddgs", "duckduckgo_search", "api.bochaai.com", "api.tavily.com",
                      "bing.com"):
        assert forbidden not in source, f"search.py 不应再出现 {forbidden!r}"


def test_failure_returns_empty_with_reason_and_no_retry(monkeypatch) -> None:
    """DeepSeek 失败就是失败：只发一次请求，返回 [] 并留下原因（不换引擎重试）。"""
    _base_env(monkeypatch)
    calls = _install_transport(monkeypatch, response=_Resp(200, {"results": []}))

    assert s.web_search("随便搜点什么", 5) == []
    assert len(calls) == 1, f"失败后不应再换引擎重试：{calls}"
    assert "未返回结果" in s.last_error(), s.last_error()


# --------------------------------------------------------------------------- #
# 2) 参数优先级
# --------------------------------------------------------------------------- #


def test_plugin_config_key_wins_over_env(monkeypatch) -> None:
    _base_env(monkeypatch, key="sk-env-key-123456")
    _write_plugin_config({"api_key": "sk-plugin-key-999999"})
    calls = _install_transport(monkeypatch)
    s.web_search("优先级", 3)
    assert calls[0]["headers"]["Authorization"] == "Bearer sk-plugin-key-999999"


def test_plugin_config_key_used_when_env_absent(monkeypatch) -> None:
    _base_env(monkeypatch)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    _write_plugin_config({"api_key": "sk-plugin-key-999999"})
    calls = _install_transport(monkeypatch)
    s.web_search("优先级", 3)
    assert calls[0]["headers"]["Authorization"] == "Bearer sk-plugin-key-999999"


def test_deepseek_main_key_is_reused_for_search(monkeypatch) -> None:
    """对话模型就在 DeepSeek 官方域名下时，主 Key 自动当搜索 key 用（免二次配置）。"""
    _base_env(monkeypatch)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setattr(s.config, "llm_base_url", "https://api.deepseek.com/v1")
    monkeypatch.setattr(s.config, "llm_api_key", "sk-llm-main-123456")
    calls = _install_transport(monkeypatch)

    assert s.is_search_configured() is True
    assert s.web_search("主 Key 复用", 3)
    assert calls[0]["headers"]["Authorization"] == "Bearer sk-llm-main-123456"


@pytest.mark.parametrize("base_url", [
    "https://api.siliconflow.cn/v1",
    "https://api.openai.com/v1",
    "",
])
def test_main_key_never_reused_for_non_deepseek_hosts(monkeypatch, base_url: str) -> None:
    """第三方/空端点绝不复用主 Key：那是把别人的凭据发给 DeepSeek。"""
    _base_env(monkeypatch)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setattr(s.config, "llm_base_url", base_url)
    monkeypatch.setattr(s.config, "llm_api_key", "sk-third-party-123456")
    calls = _install_transport(monkeypatch)

    assert s.is_search_configured() is False, base_url
    assert s.web_search("不该复用", 3) == []
    assert calls == [], f"{base_url} 下不该发出任何请求"
    assert "未配置 DEEPSEEK_API_KEY" in s.last_error(), s.last_error()


@pytest.mark.parametrize(("env_key", "plugin_key"), [
    ("sk-env-wins-123456", ""),
    ("", "sk-plugin-wins-123456"),
])
def test_env_and_plugin_keys_beat_main_key(monkeypatch, env_key: str, plugin_key: str) -> None:
    """独立配置（环境变量 / 插件 api_key）优先级高于主 Key 复用。"""
    _base_env(monkeypatch, key=env_key or "sk-test-route-abcdef")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    if env_key:
        monkeypatch.setenv("DEEPSEEK_API_KEY", env_key)
    if plugin_key:
        _write_plugin_config({"api_key": plugin_key})
    monkeypatch.setattr(s.config, "llm_base_url", "https://api.deepseek.com/v1")
    monkeypatch.setattr(s.config, "llm_api_key", "sk-llm-main-123456")
    calls = _install_transport(monkeypatch)

    s.web_search("优先级覆盖主 Key", 3)
    expected = env_key or plugin_key
    assert calls[0]["headers"]["Authorization"] == f"Bearer {expected}"


def test_legacy_keys_are_not_used(monkeypatch) -> None:
    """旧 SEARCH_API_KEY / TAVILY_API_KEY / 旧 search_api_key 都不算数：宁可报缺 key。"""
    _base_env(monkeypatch)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setenv("SEARCH_API_KEY", "sk-bocha-legacy-123456")
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-legacy-123456")
    monkeypatch.setattr(s.config, "search_api_key", "sk-bocha-legacy-123456")
    calls = _install_transport(monkeypatch)

    assert s.web_search("旧 key 不该生效", 3) == []
    assert calls == [], "缺 DEEPSEEK_API_KEY 时一次请求都不该发"
    assert "未配置 DEEPSEEK_API_KEY" in s.last_error(), s.last_error()
    assert s.is_search_configured() is False


def test_search_disabled_and_missing_key_messages(monkeypatch) -> None:
    """关闭开关与缺 key 是两件不同的事，文案要能区分开。"""
    _base_env(monkeypatch)
    monkeypatch.setattr(s.config, "search_enabled", False)
    calls = _install_transport(monkeypatch)
    assert s.web_search("测试", 3) == []
    assert s.last_error() == "搜索已关闭（SEARCH_ENABLED=0）", s.last_error()

    monkeypatch.setattr(s.config, "search_enabled", True)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    assert s.web_search("测试", 3) == []
    assert "未配置 DEEPSEEK_API_KEY" in s.last_error(), s.last_error()
    assert "「扩展 → 联网搜索」" in s.last_error(), "要告诉用户去哪儿配"
    assert calls == []


def test_plugin_mode_and_timeout_are_read(monkeypatch) -> None:
    """插件配置能改 api_mode / timeout / model（环境变量优先的兜底那一层）。"""
    _base_env(monkeypatch)
    _write_plugin_config({"api_mode": "anthropic", "timeout": 999, "model": "deepseek-pro"})
    calls = _install_transport(monkeypatch, response=_Resp(200, {"content": []}))

    s.web_search("插件配置", 3)

    call = calls[0]
    assert call["url"].endswith("/v1/messages"), call["url"]
    assert call["body"]["model"] == "deepseek-pro", call["body"].get("model")
    assert call["kwargs"]["timeout"] == 120, "插件 timeout 应夹在 [5, 120]"


# --------------------------------------------------------------------------- #
# 3) HTTP 错误文案
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(("code", "expected"), [
    (401, "DeepSeek 鉴权失败（HTTP 401，请检查 DEEPSEEK_API_KEY）"),
    (402, "DeepSeek 账户余额不足（HTTP 402）"),
    (422, "DeepSeek 搜索参数异常（HTTP 422）"),
    (400, "DeepSeek 搜索参数异常（HTTP 400）"),
    (429, "DeepSeek 搜索触发限流（HTTP 429，请稍后重试）"),
    (503, "DeepSeek 搜索服务异常（HTTP 503）"),
])
def test_http_status_messages(monkeypatch, code: int, expected: str) -> None:
    _base_env(monkeypatch)
    _install_transport(monkeypatch, response=_Resp(code, {"error": "boom"}))
    assert s.web_search("状态码", 3) == []
    assert s.last_error() == expected, s.last_error()


def test_timeout_and_network_errors(monkeypatch) -> None:
    """超时与网络异常各有明确文案（超时带上具体秒数，便于用户调配置）。"""
    _base_env(monkeypatch)
    _install_transport(monkeypatch, exc=httpx.ReadTimeout("timed out"))
    assert s.web_search("超时", 3) == []
    assert s.last_error() == "DeepSeek 搜索超时（20s）", s.last_error()

    _install_transport(monkeypatch, exc=httpx.ConnectError("connection refused"))
    assert s.web_search("网络", 3) == []
    assert s.last_error() == "DeepSeek 搜索网络错误: ConnectError", s.last_error()


def test_non_json_response_is_error(monkeypatch) -> None:
    _base_env(monkeypatch)
    _install_transport(monkeypatch, response=_Resp(200, bad_json=True))
    assert s.web_search("坏响应", 3) == []
    assert "返回异常" in s.last_error(), s.last_error()


# --------------------------------------------------------------------------- #
# 4) 凭据脱敏
# --------------------------------------------------------------------------- #


def test_error_text_never_leaks_credentials(monkeypatch) -> None:
    """错误串里出现 key / Bearer / sk- 形态时，必须被剥成 ``***``。"""
    key = "sk-test-fixture-cccccccccccc"
    _base_env(monkeypatch, key=key)
    _install_transport(
        monkeypatch,
        response=_Resp(401, {"error": f"invalid key {key} / Bearer {key}"}),
    )
    assert s.web_search("脱敏", 3) == []
    leaked = s.last_error()
    assert key not in leaked and "sk-" not in leaked and "Bearer " not in leaked, leaked

    # 兜底再验一遍通用剥离：错误文案本身也可能夹着客户端异常原文
    dirty = f"Authorization: Bearer {key} sk-abcdef123456"
    clean = s._redact(dirty, key)
    assert key not in clean and "sk-abcdef" not in clean and "Bearer sk-" not in clean, clean


def test_last_error_redacts_arbitrary_transport_message(monkeypatch) -> None:
    """即便底层把 key 塞进 message，写进 last_error 前也要剥干净。"""
    key = "sk-test-fixture-aaaaaaaaaaaa"
    _base_env(monkeypatch, key=key)
    monkeypatch.setattr(
        s, "_post_json",
        lambda url, headers, body, timeout: (None, f"DeepSeek 搜索网络错误 Bearer {key}"),
    )
    assert s.web_search("脱敏二", 3) == []
    assert key not in s.last_error() and "Bearer sk-" not in s.last_error(), s.last_error()


# --------------------------------------------------------------------------- #
# 5) base_url SSRF 校验
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("base_url", [
    "http://api.deepseek.com",
    "file:///etc/passwd",
    "https://",
    "https://localhost:8080",
    "https://127.0.0.1:8000",
    "https://10.0.0.5",
    "https://192.168.1.10/v1",
    "https://169.254.169.254",
    "https://[::1]:8801",
    "ftp://api.deepseek.com",
])
def test_ssrf_like_base_urls_are_rejected(monkeypatch, base_url: str) -> None:
    """非 https / 无主机 / 本机 / 私网 / 链路本地 / 保留地址一律拒发请求。"""
    _base_env(monkeypatch)
    monkeypatch.setenv("DEEPSEEK_SEARCH_BASE_URL", base_url)
    calls = _install_transport(monkeypatch)

    assert s.web_search("SSRF", 3) == []
    assert calls == [], f"{base_url} 不该发出任何请求"
    assert "搜索接口地址" in s.last_error(), (base_url, s.last_error())


def test_public_https_base_url_passes(monkeypatch) -> None:
    _base_env(monkeypatch)
    monkeypatch.setenv("DEEPSEEK_SEARCH_BASE_URL", "https://api.deepseek.com")
    calls = _install_transport(monkeypatch)
    assert s.web_search("正常地址", 3)
    assert calls[0]["url"].startswith("https://api.deepseek.com/v1/tools/search")


# --------------------------------------------------------------------------- #
# 6) trust_env / 代理
# --------------------------------------------------------------------------- #


def test_client_is_trust_env_false_by_default(monkeypatch) -> None:
    _base_env(monkeypatch)
    calls = _install_transport(monkeypatch)
    s.web_search("直连", 3)
    assert calls[0]["kwargs"]["trust_env"] is False
    assert "proxy" not in calls[0]["kwargs"]


@pytest.mark.parametrize("proxy", ["off", "direct", "none", "no", ""])
def test_proxy_bypass_values_keep_direct_connection(monkeypatch, proxy: str) -> None:
    _base_env(monkeypatch)
    monkeypatch.setattr(s.config, "llm_proxy", proxy)
    calls = _install_transport(monkeypatch)
    s.web_search("直连", 3)
    assert "proxy" not in calls[0]["kwargs"], proxy


def test_valid_proxy_is_passed_through(monkeypatch) -> None:
    _base_env(monkeypatch)
    monkeypatch.setattr(s.config, "llm_proxy", "http://127.0.0.1:7890")
    calls = _install_transport(monkeypatch)
    s.web_search("走代理", 3)
    assert calls[0]["kwargs"]["proxy"] == "http://127.0.0.1:7890"
    assert calls[0]["kwargs"]["trust_env"] is False


# --------------------------------------------------------------------------- #
# 7) TTL 缓存与 clear_cache
# --------------------------------------------------------------------------- #


def test_cache_hit_skips_network_and_clear_cache_resets(monkeypatch) -> None:
    _base_env(monkeypatch)
    calls = _install_transport(monkeypatch)

    first = s.web_search("缓存测试", 3)
    assert first and all(row["cache_hit"] is False for row in first)
    assert len(calls) == 1

    second = s.web_search("缓存测试", 3)
    assert len(calls) == 1, "命中缓存不该再发请求"
    assert all(row["cache_hit"] is True for row in second), second

    s.clear_cache()
    third = s.web_search("缓存测试", 3)
    assert len(calls) == 2, "clear_cache 之后必须重新请求"
    assert all(row["cache_hit"] is False for row in third)


def test_force_refresh_bypasses_cache(monkeypatch) -> None:
    _base_env(monkeypatch)
    calls = _install_transport(monkeypatch)
    s.web_search("强制刷新", 3)
    s.web_search("强制刷新", 3, force_refresh=True)
    assert len(calls) == 2


def test_failures_do_not_poison_cache(monkeypatch) -> None:
    """失败不入缓存：401 之后修好 key，下一次必须真的能拿到结果。"""
    _base_env(monkeypatch)
    _install_transport(monkeypatch, response=_Resp(401, {}))
    assert s.web_search("失败不缓存", 3) == []
    assert s.last_error()

    _install_transport(monkeypatch)
    assert s.web_search("失败不缓存", 3), "失败不应被缓存成空结果"
