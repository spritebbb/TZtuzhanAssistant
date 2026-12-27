# -*- coding: utf-8 -*-
"""M1/E03 关系导出与恢复 API：带走、预览、恢复到空命名空间。"""
from __future__ import annotations

import asyncio
from urllib.parse import quote

from fastapi import APIRouter
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from ..core import relationship_export
from ..core.persona_profiles import active_user_id
from ..core.relationship_export import BundleError
from ._schemas import RestorePreviewResponse, RestoreResponse

router = APIRouter(prefix="/api/relationship", tags=["relationship"])


class RestoreBody(BaseModel):
    bundle: dict = Field(min_length=1)
    target_user_id: str = Field(min_length=1, max_length=120, pattern=r"^[\w\-:]+$")
    dry_run: bool = False


def _error(exc: BundleError, status_code: int = 400) -> JSONResponse:
    return JSONResponse({"ok": False, "error": str(exc)}, status_code=status_code)


@router.get("/export", response_class=Response, response_model=None)
async def api_export_relationship(categories: str | None = None):
    """导出当前人格的关系数据（JSON 下载）。categories 为逗号分隔类别。"""
    # 只有省略参数才是完整备份。显式的空选择必须返回 400。
    selected = [item.strip() for item in categories.split(",")] if categories is not None else None
    uid = active_user_id()
    try:
        raw = await asyncio.to_thread(relationship_export.export_bundle_json, uid, selected)
    except BundleError as exc:
        return _error(exc)
    filename = quote(f"tuzhan-relationship-{uid}.json")
    return Response(
        raw,
        media_type="application/json; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
            "Cache-Control": "no-store",
        },
    )


@router.post("/restore/preview", response_model=RestorePreviewResponse)
async def api_preview_restore(body: RestoreBody):
    try:
        preview = await asyncio.to_thread(
            relationship_export.preview_restore, body.bundle, body.target_user_id
        )
    except BundleError as exc:
        return _error(exc)
    return {"ok": True, "preview": preview}


@router.post("/restore", response_model=RestoreResponse)
async def api_restore_relationship(body: RestoreBody):
    try:
        result = await asyncio.to_thread(
            relationship_export.restore_bundle,
            body.bundle,
            body.target_user_id,
            dry_run=body.dry_run,
        )
    except BundleError as exc:
        return _error(exc)
    return {"ok": True, **result}
