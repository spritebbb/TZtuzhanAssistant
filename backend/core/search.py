"""联网搜索：DeepSeek 官方联网搜索（唯一通道，无其它引擎降级）。

四条设计取舍（每条都对应一处「不做就会悄悄坏掉」的地方）：

1. **只有一条通道**：Bing / DuckDuckGo / 博查 / Tavily 的回退链已物理删除。
   多引擎链看着更稳，实际是「主引擎挂了也照样有结果」的假绿——三家一起失败时
   调用方拿到的是空列表，模型就会把「没查到」说成「不存在」。现在缺 key、
   参数不合法、HTTP 失败都必须留下明确的 ``web_search_last_error``，
   由求证链路与工具文本如实转述。
2. **core 不 import plugins**：插件配置只按「纯标准库 JSON + (路径, mtime) 缓存」
   读 ``config.data_dir/plugin_configs.json`` 里的 ``web_search`` 字典。
   ``backend.plugins.*`` 反向依赖 ``backend.core.config`` / ``backend.tools``，
   core 一旦 import 插件，L2 立刻长出导入环（arch/test_import_dag 会红）。
3. **凭据永不回显**：写进 ``web_search_last_error`` 的每个字符串都过
   :func:`_redact`。客户端异常消息里可能带着 ``Bearer sk-...``，而这个值会经
   ``/api/meta`` 直达前端与日志。
4. **两套协议各自解析**：DeepSeek 官方搜索对外有两种形态——``/v1/tools/search``
   （默认）与兼容 Anthropic 的 ``/v1/messages`` + ``deepseek_web_search`` 工具。
   解析逻辑分开写，避免「A 的字段名套到 B 的响应上」这种静默空结果。

带 TTL 缓存：相同 query 在缓存窗口内直接命中（省掉一次真实 API 调用）。
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import time
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .config import config
from .log import logger
from .current_user import ephemeral_turn

web_search_last_error = ""

# TTL 缓存：时效查询 2–5 分钟，普通查询最多 24 小时；上限 200 条防内存膨胀
_SEARCH_CACHE_TTL = 10 * 60  # 兼容旧测试/调用方；实际 TTL 由 cache_ttl_for 决定
_SEARCH_CACHE_MAX = 200
_search_cache: dict[str, tuple[float, list[dict], float]] = {}

# ---- DeepSeek 官方搜索的默认参数 ----
_DEFAULT_BASE_URLS: dict[str, str] = {
    "tools": "https://api.deepseek.com",
    "anthropic": "https://api.deepseek.com/anthropic/v1",
}
_DEFAULT_MODEL = "deepseek-flash"
_DEFAULT_TIMEOUT = 20
_TIMEOUT_MIN, _TIMEOUT_MAX = 5, 120
#: `/v1/tools/search` 对 query 的硬上限：超过就 422（实测），因此请求前先截断。
_MAX_QUERY_CHARS = 128
#: `/v1/tools/search` 的 count 允许区间。
_COUNT_MIN, _COUNT_MAX = 1, 50
#: ``LLM_PROXY`` 里表示「直连」的几个写法（与 core/llm.py 同源语义）。
_PROXY_BYPASS = frozenset({"off", "direct", "none", "no"})

_MISSING_KEY_MESSAGE = (
    "未配置 DEEPSEEK_API_KEY（可在「设置 → 模型」填写 DeepSeek 主 Key 自动复用，"
    "或在「扩展 → 联网搜索」/ 环境变量 DEEPSEEK_API_KEY 单独配置）"
)

#: 主 Key 自动复用只认 DeepSeek 自家域名：第三方（硅基流动/OpenAI…）的 Key
#: 绝不能发给 DeepSeek，否则等于把别人的凭据送到另一个服务商。
_REUSE_HOST = "deepseek.com"

# ---- 插件配置的只读快照（零 core → plugins 依赖）----
_PLUGIN_NAME = "web_search"
_PLUGIN_CONFIG_FILENAME = "plugin_configs.json"
#: ``((配置文件路径, mtime), {"web_search": {...}})``；路径进缓存键，
#: 换数据目录（测试夹具/多实例）时自动失效。
_plugin_config_cache: tuple[tuple[str, float], dict] | None = None

#: 凭据剥离：``Bearer xxx`` 与 ``sk-xxx`` 两种最常见形态。
_BEARER_RE = re.compile(r"Bearer\s+[A-Za-z0-9._\-]+", re.IGNORECASE)
_SK_RE = re.compile(r"sk-[A-Za-z0-9._\-]{4,}")


# --------------------------------------------------------------------------- #
# 公开契约
# --------------------------------------------------------------------------- #


def last_error() -> str:
    """最近一次搜索失败的原因（供界面显示）。"""
    return "临时搜索未返回结果" if ephemeral_turn.get() else web_search_last_error


def normalize_query(query: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", query).lower().split())


def cache_ttl_for(query: str) -> int:
    normalized = normalize_query(query)
    if any(word in normalized for word in ("价格", "多少钱", "汇率", "天气", "温度", "当前版本", "现在版本")):
        return 2 * 60
    if any(word in normalized for word in ("最新", "今天", "刚刚", "新闻", "发布", "现在")):
        return 5 * 60
    return 24 * 60 * 60


def clear_cache() -> None:
    """清空结果缓存与插件配置快照（插件配置变更 / 重载时调用）。"""
    global _plugin_config_cache
    _search_cache.clear()
    _plugin_config_cache = None


def is_search_configured() -> bool:
    """是否已配好 DeepSeek key（决定「搜索」状态灯与天气查询是否值得发请求）。

    只看凭据，不看 ``SEARCH_ENABLED``：关掉开关是「用户主动关」，缺 key 是
    「还没配好」——两件事在界面上要分开说，不能合并成一个 False。
    """
    return bool(_effective_api_key())


def web_search(query: str, max_results: int = 5, *, force_refresh: bool = False) -> list[dict]:
    """搜索并返回 ``[{title, snippet, url, provider}]``。

    失败时返回 ``[]`` 并把原因写进 ``web_search_last_error``（绝不伪装成
    「没有相关内容」——那会让模型拿训练知识自信作答）。
    """
    private = ephemeral_turn.get()

    def record_error(reason: str) -> None:
        # 不用「先写、再恢复」：并发的普通请求拥有自己的诊断。
        global web_search_last_error
        if not private:
            web_search_last_error = reason

    record_error("")

    text = str(query or "").strip()
    if not text:
        record_error("搜索词为空")
        return []

    if not config.search_enabled:
        record_error("搜索已关闭（SEARCH_ENABLED=0）")
        return []

    settings = _resolve_settings()
    if not settings["api_key"]:
        record_error(_MISSING_KEY_MESSAGE)
        return []

    invalid = _base_url_error(settings["base_url"])
    if invalid:
        record_error(_redact(invalid, settings["api_key"]))
        return []

    limit = _clamp_count(max_results)
    if not private and not force_refresh:
        cached = _cache_get(text)
        if cached is not None:
            return cached[:limit]

    normalized = normalize_query(text)
    if settings["api_mode"] == "anthropic":
        results, error = _search_anthropic(normalized, limit, settings)
    else:
        results, error = _search_tools(normalized, limit, settings)

    if not results:
        if not private:
            record_error(_redact(error or "DeepSeek 搜索未返回结果", settings["api_key"]))
            logger.warning("[搜索] DeepSeek 未返回结果")
        return []

    now = time.time()
    rows = [
        {**item, "provider": "deepseek", "cache_hit": False, "fetched_at": now}
        for item in results
    ]
    if not private:
        _cache_put(text, rows)
    return rows[:limit]


# --------------------------------------------------------------------------- #
# 参数解析（api_key: 插件配置 > 环境变量 > DeepSeek 域名复用主 Key；其余: 环境变量 > 插件配置 > 默认值）
# --------------------------------------------------------------------------- #


def _plugin_values() -> dict:
    """``plugin_configs.json`` 里 ``web_search`` 那份配置（带 mtime 缓存，只读）。

    文件缺失/损坏一律返回 ``{}``：搜索配置是「可选增强」，一个坏 JSON 不该让
    联网搜索整片 500——用户还能在插件面板里把它改回来。
    """
    global _plugin_config_cache
    path = Path(config.data_dir) / _PLUGIN_CONFIG_FILENAME
    try:
        mtime = path.stat().st_mtime
    except OSError:
        _plugin_config_cache = None
        return {}
    key = (str(path), mtime)
    cached = _plugin_config_cache
    if cached is not None and cached[0] == key:
        return cached[1]
    values: dict = {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if isinstance(data, dict):
        raw = data.get(_PLUGIN_NAME)
        if isinstance(raw, dict):
            values = {str(k): v for k, v in raw.items()}
    _plugin_config_cache = (key, values)
    return values


def _plugin_text(values: dict, key: str) -> str:
    """插件配置里的字符串项（非字符串/空串一律当没配）。"""
    raw = values.get(key)
    return raw.strip() if isinstance(raw, str) else ""


def _llm_host(base_url: str) -> str:
    """``config.llm_base_url`` 的主机名（小写、去尾点）；解析不了返回 ``""``。"""
    try:
        host = urlsplit(str(base_url or "").strip()).hostname or ""
    except ValueError:
        return ""
    return host.strip().lower().rstrip(".")


def _reusable_llm_key() -> str:
    """主 Key 自动复用：**仅当**对话模型端点就在 DeepSeek 域名下才复用。

    用户实测反馈：填好 DeepSeek 主 Key 后还要在「扩展 → 联网搜索」再抄一遍
    才搜得动。这里把「同一家服务商的同一把 Key」接上，但仍守住一条红线——
    域名不是 DeepSeek（硅基流动 / OpenAI / 空串…）时一律返回空，
    绝不把第三方 Key 误发给 DeepSeek 搜索。
    """
    host = _llm_host(getattr(config, "llm_base_url", ""))
    if host != _REUSE_HOST and not host.endswith("." + _REUSE_HOST):
        return ""
    return str(getattr(config, "llm_api_key", "") or "").strip()


def _effective_api_key() -> str:
    """优先级：插件配置 api_key → 环境变量 DEEPSEEK_API_KEY → （仅 DeepSeek 域名时）复用主 Key。

    用户在扩展面板显式保存的 api_key 应覆盖宿主机遗留的环境变量；
    刻意**不**读旧 SEARCH_API_KEY / TAVILY_API_KEY：把它们默默当搜索 key 用，
    会让「换了个模型的 key」变成「搜索突然开始花另一个账户的钱」。
    主 Key 复用是同一账户内的显式放宽，所以额外卡死了域名（见
    :func:`_reusable_llm_key`）。
    """
    return (
        _plugin_text(_plugin_values(), "api_key")
        or os.getenv("DEEPSEEK_API_KEY", "").strip()
        or _reusable_llm_key()
    )


def _timeout_setting(value: object) -> int | None:
    """把配置里的超时夹到 [5, 120]；非数值返回 None（交给上一层回落）。"""
    try:
        number = int(float(value))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return max(_TIMEOUT_MIN, min(_TIMEOUT_MAX, number))


def _resolve_settings() -> dict:
    """一次把 5 个参数解析完（顺序即优先级）。

    ``api_mode`` 的第三条判据（``base_url`` 含 ``/anthropic``）要看**已解析出的**
    base_url，所以先取「环境变量或插件配置」的原始值再判模式，最后才填默认值。
    """
    plugin = _plugin_values()
    raw_base = os.getenv("DEEPSEEK_SEARCH_BASE_URL", "").strip() or _plugin_text(plugin, "base_url")
    api_mode = (
        os.getenv("DEEPSEEK_SEARCH_MODE", "").strip().lower()
        or _plugin_text(plugin, "api_mode").lower()
    )
    if api_mode not in _DEFAULT_BASE_URLS:
        api_mode = "anthropic" if "/anthropic" in raw_base.lower() else "tools"
    base_url = raw_base or _DEFAULT_BASE_URLS[api_mode]
    model = (
        os.getenv("DEEPSEEK_SEARCH_MODEL", "").strip()
        or _plugin_text(plugin, "model")
        or _DEFAULT_MODEL
    )
    timeout = (
        _timeout_setting(plugin.get("timeout"))
        or _timeout_setting(getattr(config, "deepseek_search_timeout", None))
        or _DEFAULT_TIMEOUT
    )
    return {
        "api_key": _effective_api_key(),
        "api_mode": api_mode,
        "base_url": base_url,
        "model": model,
        "timeout": timeout,
    }


def _base_url_error(base_url: str) -> str:
    """出网前的 SSRF 校验（纯标准库）：只允许 https + 公网主机名/地址。

    ``base_url`` 是用户可配项（环境变量或插件面板），一旦被指到
    ``http://127.0.0.1:xxxx`` 就等于把「带 Bearer key 的 POST」送进本机/内网。
    与 ``web_fetch`` 的 ``resolve_public_url`` 同一套判据思路，只是这里不需要
    解析 DNS——字面量 IP 就能挡掉最常见的那类填错。
    """
    raw = (base_url or "").strip()
    if not raw:
        return "搜索接口地址为空（请配置 DEEPSEEK_SEARCH_BASE_URL 或插件 base_url）"
    try:
        parts = urlsplit(raw)
    except ValueError:
        return "搜索接口地址无法解析（请检查 DEEPSEEK_SEARCH_BASE_URL）"
    scheme = (parts.scheme or "").lower()
    if scheme != "https":
        return f"搜索接口地址只允许 https://（当前 {scheme or '空'}://）"
    host = (parts.hostname or "").strip().lower().rstrip(".")
    if not host:
        return "搜索接口地址缺少主机名"
    if host == "localhost" or host.endswith(".localhost"):
        return f"搜索接口地址禁止指向本机（{host}）"
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return ""  # 普通域名：交给 HTTPS + 证书链，这里不做 DNS 预解析
    if (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_multicast
        or address.is_unspecified
    ):
        return f"搜索接口地址禁止指向内网/回环/保留地址（{host}）"
    return ""


def _endpoint_for(base_url: str, api_mode: str) -> str:
    """接口地址规范化：去尾 ``/`` 后按已知后缀补齐，避免拼出 ``//v1/...``。"""
    base = (base_url or "").strip().rstrip("/")
    if api_mode == "anthropic":
        if base.endswith("/messages"):
            return base
        if base.endswith("/v1"):
            return f"{base}/messages"
        return f"{base}/v1/messages"
    if base.endswith("/v1/tools/search"):
        return base
    if base.endswith("/v1"):
        return f"{base}/tools/search"
    return f"{base}/v1/tools/search"


def _clamp_count(max_results: object) -> int:
    """``max_results`` → 接口允许的 count 区间 [1, 50]（写坏的值按 5 处理）。"""
    try:
        number = int(max_results)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        number = 5
    return max(_COUNT_MIN, min(_COUNT_MAX, number))


# --------------------------------------------------------------------------- #
# HTTP 收口（trust_env=False；仅在 LLM_PROXY 是有效地址时挂代理）
# --------------------------------------------------------------------------- #


def _proxy_setting() -> str:
    """``config.llm_proxy`` 的有效代理地址；off/direct/none/no 视为直连。"""
    proxy = str(getattr(config, "llm_proxy", "") or "").strip()
    return "" if proxy.lower() in _PROXY_BYPASS else proxy


def _post_json(url: str, headers: dict, body: dict, timeout: int) -> tuple[dict | None, str]:
    """POST 一个 JSON 并把失败翻译成文案（凭据已剥离）；成功返回 ``(data, "")``。"""
    kwargs: dict = {"trust_env": False, "timeout": timeout}
    proxy = _proxy_setting()
    if proxy:
        kwargs["proxy"] = proxy
    try:
        with httpx.Client(**kwargs) as client:
            response = client.post(url, headers=headers, json=body)
    except httpx.TimeoutException:
        return None, f"DeepSeek 搜索超时（{timeout}s）"
    except Exception as exc:  # 连接被重置 / DNS 失败 / 证书错误 …
        return None, f"DeepSeek 搜索网络错误: {type(exc).__name__}"

    status = int(getattr(response, "status_code", 0) or 0)
    if status != 200:
        return None, _status_message(status)
    try:
        data = response.json()
    except Exception:
        return None, "DeepSeek 搜索返回异常（响应不是 JSON）"
    if not isinstance(data, dict):
        return None, "DeepSeek 搜索返回异常（响应不是对象）"
    return data, ""


def _status_message(code: int) -> str:
    """HTTP 状态码 → 人话文案（与需求清单逐条一致）。"""
    if code == 401:
        return "DeepSeek 鉴权失败（HTTP 401，请检查 DEEPSEEK_API_KEY）"
    if code == 402:
        return "DeepSeek 账户余额不足（HTTP 402）"
    if code in (400, 422):
        return f"DeepSeek 搜索参数异常（HTTP {code}）"
    if code == 429:
        return "DeepSeek 搜索触发限流（HTTP 429，请稍后重试）"
    if code >= 500:
        return f"DeepSeek 搜索服务异常（HTTP {code}）"
    return f"DeepSeek 搜索请求失败（HTTP {code}）"


def _redact(text: str, api_key: str) -> str:
    """剥离凭据：原文 key → ``***``，另外兜住 ``Bearer ...`` / ``sk-...`` 形态。"""
    out = str(text or "")
    key = str(api_key or "").strip()
    if key:
        out = out.replace(key, "***")
    out = _BEARER_RE.sub("Bearer ***", out)
    return _SK_RE.sub("***", out)


# --------------------------------------------------------------------------- #
# 协议 A：/v1/tools/search
# --------------------------------------------------------------------------- #


def _search_tools(normalized: str, count: int, settings: dict) -> tuple[list[dict], str]:
    """协议 A：``POST {base}/v1/tools/search``，返回 ``(results, error)``。"""
    endpoint = _endpoint_for(settings["base_url"], "tools")
    headers = {
        "Authorization": f"Bearer {settings['api_key']}",
        "Content-Type": "application/json",
    }
    body = {
        # 硬约束：query 超过 128 字符会被 API 判 422，请求前先截断
        "query": normalized[:_MAX_QUERY_CHARS],
        "count": count,
        "need_content": False,
    }
    data, error = _post_json(endpoint, headers, body, settings["timeout"])
    if error:
        return [], error
    results = _parse_tools_results(data)
    return results, ("" if results else "DeepSeek 搜索未返回结果（results 为空）")


def _parse_tools_results(data: dict) -> list[dict]:
    """解析 ``{"results": [{title, url, summary|snippet, rerank_score?}]}``。"""
    rows: list[dict] = []
    for item in data.get("results") or []:
        if not isinstance(item, dict):
            continue
        row: dict = {
            "title": str(item.get("title") or ""),
            "snippet": str(item.get("summary") or item.get("snippet") or ""),
            "url": str(item.get("url") or ""),
            "provider": "deepseek",
        }
        score = item.get("rerank_score")
        if isinstance(score, (int, float)) and not isinstance(score, bool):
            row["rerank_score"] = score
        rows.append(row)
    return rows


# --------------------------------------------------------------------------- #
# 协议 B：/anthropic/v1/messages + deepseek_web_search 工具
# --------------------------------------------------------------------------- #


def _search_anthropic(normalized: str, _count: int, settings: dict) -> tuple[list[dict], str]:
    """协议 B：``POST {base}/v1/messages``，返回 ``(results, error)``。"""
    endpoint = _endpoint_for(settings["base_url"], "anthropic")
    headers = {
        "x-api-key": settings["api_key"],
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
    }
    body = {
        "model": settings["model"],
        "max_tokens": 1024,
        "tools": [{"type": "deepseek_web_search", "name": "deepseek_web_search"}],
        "messages": [
            {"role": "user", "content": f"请联网搜索并列出相关来源：{normalized}"}
        ],
    }
    data, error = _post_json(endpoint, headers, body, settings["timeout"])
    if error:
        return [], error
    results = _parse_anthropic_results(data)
    return results, ("" if results else "DeepSeek 搜索未返回来源（content 为空）")


def _parse_anthropic_results(data: dict) -> list[dict]:
    """解析消息体：先取 ``web_search_tool_result`` 块，空了再取 text 块 citations。"""
    rows: list[dict] = []
    seen: set[str] = set()
    blocks = data.get("content")
    blocks = blocks if isinstance(blocks, list) else []

    for block in blocks:
        if not isinstance(block, dict) or block.get("type") != "web_search_tool_result":
            continue
        items = block.get("content")
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            kind = item.get("type")
            if kind not in (None, "web_search_result"):
                continue
            url = str(item.get("url") or "")
            if url and url in seen:
                continue
            seen.add(url)
            rows.append({
                "title": str(item.get("title") or item.get("page_title") or ""),
                "snippet": str(item.get("snippet") or item.get("summary") or ""),
                "url": url,
                "provider": "deepseek",
            })
    if rows:
        return rows

    # 回退：正文块里的 citations（工具结果块可能只回 encrypted_content 摘要）
    for block in blocks:
        if not isinstance(block, dict) or block.get("type") != "text":
            continue
        citations = block.get("citations")
        for cite in citations if isinstance(citations, list) else []:
            if not isinstance(cite, dict):
                continue
            url = str(cite.get("url") or "")
            if not url or url in seen:
                continue
            seen.add(url)
            rows.append({
                "title": str(cite.get("title") or ""),
                "snippet": str(
                    cite.get("cited_text") or cite.get("snippet") or cite.get("text") or ""
                ),
                "url": url,
                "provider": "deepseek",
            })
    return rows


# --------------------------------------------------------------------------- #
# TTL 缓存
# --------------------------------------------------------------------------- #


def _cache_get(query: str) -> list[dict] | None:
    hit = _search_cache.get(normalize_query(query))
    if hit is None:
        return None
    expire_ts, results, fetched_at = hit
    if time.time() > expire_ts:
        _search_cache.pop(normalize_query(query), None)
        return None
    return [{**item, "cache_hit": True, "fetched_at": fetched_at} for item in results]


def _cache_put(query: str, results: list[dict]) -> None:
    # 超上限时清掉最旧的一半（dict 保持插入序，先插入的先被弹出）
    if len(_search_cache) >= _SEARCH_CACHE_MAX:
        for old in list(_search_cache)[: _SEARCH_CACHE_MAX // 2]:
            _search_cache.pop(old, None)
    now = time.time()
    _search_cache[normalize_query(query)] = (
        now + cache_ttl_for(query),
        [{**item, "cache_hit": False, "fetched_at": now} for item in results],
        now,
    )
