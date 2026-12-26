# -*- coding: utf-8 -*-
"""MCP 服务器管理 API：注册/列表/删除外部 MCP 服务器。"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from ..tools.mcp_server import (
    list_external_servers,
    register_external_server,
    unregister_external_server,
)
from ._schemas import (
    McpServerDeleteResponse,
    McpServerListResponse,
    McpServerRegisterResponse,
)

router = APIRouter(prefix="/api/mcp", tags=["mcp"])


@router.get("/servers", response_model=McpServerListResponse)
async def api_mcp_list_servers():
    """列出已注册的外部 MCP 服务器及其工具数。"""
    return {"ok": True, "servers": list_external_servers()}


@router.post("/servers", response_model=McpServerRegisterResponse)
async def api_mcp_register_server(request: Request):
    """注册一个外部 MCP 服务器。

    body: {"name": "...", "url": "...", "keywords": ["浏览器", "browser"]}
    keywords 可选：按需注入的触发词（用户消息/技能命中即暴露该服务器工具）。
    """
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "JSON 解析失败"}, status_code=400)
    name = (body.get("name") or "").strip()
    url = (body.get("url") or "").strip()
    keywords = [str(k).strip() for k in (body.get("keywords") or []) if str(k).strip()]
    if not name or not url:
        return JSONResponse({"ok": False, "error": "缺少 name 或 url"}, status_code=400)
    ok = await register_external_server(name, url, keywords=keywords)
    if not ok:
        return JSONResponse({"ok": False, "error": "连接失败，请检查服务器地址"}, status_code=502)
    return {"ok": True, "server": {"name": name, "url": url, "keywords": keywords}}


@router.delete("/servers/{name}", response_model=McpServerDeleteResponse)
async def api_mcp_delete_server(name: str):
    """卸载已注册的 MCP 服务器。"""
    ok = unregister_external_server(name)
    return {"ok": ok}