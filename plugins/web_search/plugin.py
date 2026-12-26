# -*- coding: utf-8 -*-
"""内置目录插件：联网搜索与网页抓取（web_search + web_fetch 收编为一个插件）。

为什么把两个工具放在同一个插件里
--------------------------------
它们共享同一份「能不能出网、怎么出网」的配置面：搜索要用 DeepSeek 的 key 与
接口模式，抓取要用超时；用户在企业微信/代理环境下往往同时要调这两样。拆成两个
插件会逼用户在两个面板里各配一遍、也各看一遍错误。

三条设计取舍
------------
1. **搜索只走 DeepSeek 官方通道**：具体实现留在 ``backend.core.search``（L2），
   插件只是工具的壳。这样 core 不 import 插件，插件 import core，方向单一。
2. **失败必须说清楚**：``verify_search`` 返回 ``status == "failed"`` 时把
   ``reason`` 原样透传给模型——上一版把「引擎挂了」伪装成「没有搜到相关内容」，
   模型会拿训练知识自信作答（例如声称刚发布的产品不存在）。
3. **抓取的安全机制一条不少**：``resolve_public_url`` 逐跳复检、``build_pinned_opener``
   把连接钉在已校验的 IP（防 DNS 重绑定）、不自动跟随重定向（防 302 打内网）、
   2MB 上限。这些是 SSRF 防线，不是可选优化，因此整段从原 ``plugins/web_fetch.py``
   原样搬过来，只把超时改成可配置。
"""
from __future__ import annotations

import asyncio
import re
import urllib.error
import urllib.parse
import urllib.request

from backend.core.search import clear_cache
from backend.core.source_verification import verify_search
from backend.tools.base import ToolRegistry, tool_failure
from backend.tools.safety import build_pinned_opener, resolve_public_url

#: 抓取大小上限（2MB），防异常大页面撑爆内存。
_MAX_BYTES = 2 * 1024 * 1024
#: 最多跟随几跳重定向（每一跳都重新过 SSRF 校验）。
_MAX_REDIRECTS = 5

#: 抓取超时的允许区间（与 manifest 的 min/max 一致）。
_FETCH_TIMEOUT_MIN, _FETCH_TIMEOUT_MAX = 5, 60
_DEFAULT_FETCH_TIMEOUT = 15

#: 模块级上下文（``register`` 注入；工具的配置读取走它）。
_CTX = None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """不自动跟随重定向：每一跳都显式复检目标 URL（防 302 → 内网 SSRF）。"""

    def redirect_request(self, req, fp, code, msg, headers, _newurl):
        return None


# --------------------------------------------------------------------------- #
# 配置读取
# --------------------------------------------------------------------------- #


def _fetch_timeout() -> int:
    """抓取超时：插件配置 → 默认 15（夹在 [5, 60]，写坏的值按默认处理）。"""
    raw = _DEFAULT_FETCH_TIMEOUT
    ctx = _CTX
    if ctx is not None:
        try:
            raw = ctx.config.get("fetch_timeout", _DEFAULT_FETCH_TIMEOUT)
        except Exception:  # 配置面不可用时退回默认值（不许因此让工具挂掉）
            raw = _DEFAULT_FETCH_TIMEOUT
    try:
        value = int(float(raw))
    except (TypeError, ValueError):
        return _DEFAULT_FETCH_TIMEOUT
    return max(_FETCH_TIMEOUT_MIN, min(_FETCH_TIMEOUT_MAX, value))


# --------------------------------------------------------------------------- #
# web_fetch：网页抓取正文
# --------------------------------------------------------------------------- #


def _fetch_sync(url: str, timeout: int) -> str:
    """同步抓取（由调用方放线程池，避免阻塞事件循环）。"""
    for _ in range(_MAX_REDIRECTS + 1):
        ok, err, resolved_ip = resolve_public_url(url)
        if not ok:
            return tool_failure(err)
        opener = build_pinned_opener(resolved_ip, _NoRedirect())
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with opener.open(req, timeout=timeout) as resp:
                html = resp.read(_MAX_BYTES + 1)
        except urllib.error.HTTPError as e:
            # 不自动跟随的重定向会以 HTTPError(3xx) 抛给我们：取出 Location 复检后手动跳转
            if e.code in (301, 302, 303, 307, 308):
                loc = e.headers.get("Location")
                if not loc:
                    return tool_failure("（重定向缺少 Location，已停止）")
                url = urllib.parse.urljoin(url, loc)
                continue
            return tool_failure(f"（抓取失败：HTTP {e.code}）")
        except Exception as e:
            return tool_failure(f"（抓取失败：{e}）")
        if len(html) > _MAX_BYTES:
            return tool_failure("（页面超过 2MB，已拒绝抓取）")
        html = html.decode("utf-8", errors="replace")

        # 提取正文：有 <body> 取 body 内文本；没有则取整页文本
        body_start = html.lower().find("<body")
        body_end = html.lower().find("</body>")
        if body_start >= 0:
            if body_end > body_start:
                body = html[body_start:body_end]
            else:
                body = html[body_start:]
        else:
            body = html
        text = re.sub(r"<[^>]+>", " ", body)
        text = re.sub(r"\s+", " ", text).strip()
        if len(text) > 3000:
            text = text[:3000] + "...（已截断）"
        return text or "（页面内容为空）"
    return tool_failure("（重定向次数过多，已停止）")


async def _web_fetch(url: str = "") -> str:
    """抓取网页正文内容。"""
    if not url:
        return tool_failure("（缺少 URL）")
    try:
        return await asyncio.to_thread(_fetch_sync, url, _fetch_timeout())
    except Exception as e:
        return tool_failure(f"（抓取失败：{e}）")


# --------------------------------------------------------------------------- #
# web_search：DeepSeek 官方联网搜索
# --------------------------------------------------------------------------- #


async def _web_search(query: str = "") -> str:
    """联网搜索。"""
    if not query:
        return tool_failure("（搜索缺少关键词）")
    report = await asyncio.to_thread(verify_search, query)
    hits = report.get("evidence", [])
    if not hits:
        # 区分「真没结果」和「搜索链路故障」：故障绝不能伪装成无结果，
        # 否则模型会基于训练知识自信作答（如声称刚发布的产品不存在）。
        reason = str(report.get("reason", ""))
        if report.get("status") == "failed":
            return f"（搜索服务暂时不可用，未能联网核实：{reason}。请明确告诉用户搜索失败、信息可能过时。）"
        return "（没有搜到相关内容）"
    labels = {
        "supported": "已取得至少两个独立站点来源",
        "insufficient": "证据不足，未达到两个独立站点",
        "conflict": "来源仍有冲突，请并列说明",
    }
    lines = [f"求证状态：{labels.get(report.get('status'), report.get('status', 'failed'))}"]
    if report.get("agreement") == "not_comparable":
        lines.append("这些来源不是可直接对齐的同一指标，不要宣称数值一致。")
    for h in hits[:3]:
        lines.append(f"- [{h.get('id')}] {h.get('title', '')}：{h.get('snippet', '')} {h.get('url', '')}")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# 插件入口
# --------------------------------------------------------------------------- #


def register(ctx=None) -> None:
    """注册两个只读工具（统一 owner=web_search），并跟随配置变更失效缓存。

    ``owner`` 必须是插件名 ``web_search``：卸载时 loader 按 owner 精确摘掉工具，
    owner 写错会让 web_fetch 变成「卸不掉也覆盖不掉」的孤儿工具。
    """
    global _CTX
    _CTX = ctx
    ToolRegistry.register_func(
        name="web_search",
        description="联网搜索实时信息（新闻、天气、价格等）",
        func=_web_search,
        owner="web_search",
        input_schema={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索关键词"}
            },
            "required": ["query"],
        },
    )
    ToolRegistry.register_func(
        name="web_fetch",
        description="抓取指定 URL 的网页内容（只读）",
        func=_web_fetch,
        owner="web_search",
        input_schema={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "目标网页 URL"}
            },
            "required": ["url"],
        },
    )
    if ctx is not None:
        # 配置改动（换 key / 换接口模式 / 改超时）后旧的搜索结果可能已经不对了，
        # 直接清 TTL 缓存，避免「面板里改了 key，接下来十分钟还在用旧结果」。
        ctx.config.on_change(lambda _values: clear_cache())
