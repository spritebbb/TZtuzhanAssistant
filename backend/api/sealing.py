# -*- coding: utf-8 -*-
"""M8 阶段封存与告别 API：选定范围导出纪念包 + 告别信。只导出、不删除。"""
from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from ..core import sealing
from ..core.persona_profiles import active_user_id
from ..core.relationship_export import BundleError
from ._schemas import SealingPreviewResponse

router = APIRouter(prefix="/api/sealing", tags=["sealing"])


class SealBody(BaseModel):
    categories: list[str] | None = Field(default=None)
    letter: bool = True


@router.post("", response_class=Response, response_model=None)
async def api_seal(body: SealBody):
    try:
        bundle = await sealing.seal(
            active_user_id(), body.categories, letter=body.letter
        )
    except BundleError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    summary = sealing.sealing_summary(bundle)
    filename = summary.get("filename_suggestion") or "sealing.json"
    content = json.dumps(bundle, ensure_ascii=False, indent=1)
    return Response(
        content=content,
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/preview", response_model=SealingPreviewResponse)
async def api_seal_preview(body: SealBody):
    """不生成告别信、不触发模型：只回传范围与计数，供封存前确认。"""
    from ..core.relationship_export import export_bundle

    try:
        selected = sealing.normalize_categories(body.categories)
        bundle = await asyncio.to_thread(export_bundle, active_user_id(), selected)
    except BundleError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return {
        "ok": True,
        "categories": bundle["categories"],
        "counts": bundle["counts"],
        "exported_at": bundle["exported_at"],
    }
