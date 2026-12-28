# -*- coding: utf-8 -*-
"""会话接口 + 归档接口（单一会话模式）。

单一会话模式下只有一个固定会话（id='current'），因此不提供
新建/删除/列表/搜索等多会话 CRUD，仅保留：
- 归档（结束并归档当前会话 / 归档列表 / 归档详情）
- 读取当前会话消息（GET /{session_id}，session_id 恒为 'current'）
- 导出当前会话（markdown / json）
- 重命名（NP-03：session_id='current' 改当前会话标题，否则改对应归档标题；
  自动命名只占位「新会话」时才回填，自定义标题不会被覆盖）
"""
from __future__ import annotations

import datetime as _dt

from fastapi import APIRouter
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from ..session.store import (
    CURRENT_SESSION_ID,
    archive_current,
    get_archive,
    get_messages,
    list_archives,
    rename_session,
    search_archives,
    truncate_session,
)
from ._schemas import (
    ArchiveDetailResponse,
    SessionArchiveResponse,
    SessionDetailResponse,
    SessionListResponse,
    SessionMessage,
    SessionRenameResponse,
    SessionSearchResponse,
    SessionTruncateResponse,
)

router = APIRouter(prefix="/api/sessions", tags=["sessions"])


# ---- 归档（单一会话模式下新增）----

@router.post("/archive", response_model=SessionArchiveResponse)
async def api_sessions_archive():
    """结束并归档当前会话：打包当前所有消息存入 archives，清空当前会话。"""
    result = await archive_current()
    if result is None:
        return {"ok": True, "archived": False, "message": "当前会话没有可归档的内容"}
    return {"ok": True, "archived": True, "archive": result}


@router.get("/archives", response_model=SessionListResponse)
async def api_archives_list():
    """归档列表（只读回看）。"""
    return {"ok": True, "archives": await list_archives()}


@router.get("/archives/search", response_model=SessionSearchResponse)
async def api_archives_search(q: str = ""):
    """按关键词搜索归档（标题 + 内容），返回摘要列表（标题/条数/命中预览）。

    只返回列表展示所需字段，不含完整消息；点进详情再走 /archives/{id} 拉完整内容。
    注意：必须声明在 /archives/{archive_id} 之前，否则会被动态路由吞掉。
    """
    results = await search_archives(q)
    return {"ok": True, "results": results}


@router.get("/archives/{archive_id}", response_model=ArchiveDetailResponse)
async def api_archives_get(archive_id: str):
    """单条归档详情（含完整消息）。"""
    data = await get_archive(archive_id)
    if data is None:
        return JSONResponse({"ok": False, "error": "归档不存在"}, status_code=404)
    return {"ok": True, "archive": data}


class RenamePayload(BaseModel):
    title: str


class TruncatePayload(BaseModel):
    keep_count: int


@router.post("/current/truncate", response_model=SessionTruncateResponse)
async def api_sessions_truncate(payload: TruncatePayload):
    """截断当前会话（NP-08 重发切片）：保留前 keep_count 条，删除其余。

    仅接受 'current'——归档是只读历史，不参与重发。被删消息已提取的记忆不回滚。
    """
    from ..core.pipeline import _user_lock
    from ..core.persona_profiles import active_user_id

    try:
        # DF-10：与在途流式生成互斥（生成全程持 pipeline._user_lock，回复落库
        # 在锁内收尾）。没有这道闸：截断先落库、旧回复随后落库，已删气泡会
        # 「复活」并混进之后的归档。
        async with _user_lock(active_user_id()):
            removed = await truncate_session(CURRENT_SESSION_ID, payload.keep_count)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    if removed is None:
        return JSONResponse({"ok": False, "error": "会话不存在"}, status_code=404)
    return {"ok": True, "removed": removed}


@router.post("/{session_id}/rename", response_model=SessionRenameResponse)
async def api_sessions_rename(session_id: str, payload: RenamePayload):
    """重命名（NP-03）：'current' 改当前会话标题，其余按归档 id 改归档标题。

    空标题 400、目标不存在 404——与 knowledge 等端点的真实状态码语义对齐。
    """
    title = (payload.title or "").strip()
    if not title:
        return JSONResponse({"ok": False, "error": "标题不能为空"}, status_code=400)
    ok = await rename_session(session_id, title)
    if not ok:
        return JSONResponse({"ok": False, "error": "会话或归档不存在"}, status_code=404)
    return {"ok": True, "session_id": session_id, "title": title[:60]}


# ---- 单一会话读取 / 导出 ----

@router.get("/{session_id}", response_model=list[SessionMessage])
async def api_sessions_get(session_id: str):
    msgs = await get_messages(session_id, with_ids=True)
    if msgs is None:
        return JSONResponse({"ok": False, "error": "会话不存在"}, status_code=404)
    return msgs


@router.get("/{session_id}/export", response_model=SessionDetailResponse)
async def api_sessions_export(session_id: str, fmt: str = "md"):
    """导出会话：fmt=md（Markdown，返回 Response）/ json（原始消息，走本响应模型）。"""
    msgs = await get_messages(session_id)
    if msgs is None:
        return JSONResponse({"ok": False, "error": "会话不存在"}, status_code=404)

    from ..core.persona_profiles import active_name

    persona_name = active_name()
    title = "新会话"
    if fmt == "json":
        return {
            "ok": True,
            "session_id": session_id,
            "title": title,
            "messages": msgs,
        }
    # Markdown 导出
    lines = [f"# {title}", "", f"> 导出自 {persona_name} 桌面助手", ""]
    for m in msgs:
        who = "你" if m["role"] == "user" else persona_name
        content = (m.get("content") or "").strip()
        img = m.get("image") or ""
        if not content and img:
            content = "（图片）"
        ts = ""
        if m.get("ts"):
            ts = _dt.datetime.fromtimestamp(m["ts"]).strftime("%Y-%m-%d %H:%M")
        lines.append(f"**{who}**" + (f"（{ts}）" if ts else "") + f": {content}")
        if img:
            lines.append(f"![]({img})")
        lines.append("")
    return Response(
        "\n".join(lines),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="session-{session_id}.md"'},
    )
