# -*- coding: utf-8 -*-
"""识图接口。"""
from __future__ import annotations

import hashlib

from fastapi import APIRouter, Request, UploadFile
from fastapi.responses import JSONResponse

from ..core.config import config
from ._schemas import VisionResponse

router = APIRouter(prefix="/api", tags=["vision"])


def _detect_ext(data: bytes, filename: str) -> str:
    """按文件真实内容（魔数）判断图片扩展名，回落到上传文件名后缀，再回落 .png。

    魔数优先：浏览器按响应头的 MIME/扩展名渲染，若扩展名与真实内容不符，
    部分严格浏览器会拒绝渲染。识别顺序：png / jpeg / gif / webp。
    """
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    low = filename.lower()
    if low.endswith((".jpg", ".jpeg")):
        return ".jpg"
    if low.endswith(".gif"):
        return ".gif"
    if low.endswith(".webp"):
        return ".webp"
    return ".png"


def _is_supported_image(data: bytes) -> bool:
    return (
        data.startswith(b"\x89PNG\r\n\x1a\n")
        or data.startswith(b"\xff\xd8\xff")
        or data.startswith((b"GIF87a", b"GIF89a"))
        or (len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP")
    )


@router.post("/vision", response_model=VisionResponse)
async def api_vision(request: Request):
    """识图：上传图片，视觉模型描述内容。multipart 字段 file。

    除返回描述外，把图片落盘到 data/imgs/（与生图同目录）并返回 image_url，
    供前端作为 user 消息的 image 字段持久化，避免「识图不落图、刷新后文案错位」。
    """
    form = await request.form()
    up: UploadFile | None = form.get("file")
    if up is None:
        return JSONResponse({"ok": False, "error": "缺少图片"}, status_code=400)
    ephemeral = str(form.get("ephemeral") or "").strip().lower() in ("1", "true", "yes")
    max_size = 8 * 1024 * 1024
    data = await up.read(max_size + 1)
    if len(data) > max_size:
        return JSONResponse({"ok": False, "error": "图片过大（>8MB）"}, status_code=413)
    if not _is_supported_image(data):
        return JSONResponse({"ok": False, "error": "不支持的图片格式"}, status_code=415)

    from ..core.vision import describe_bytes

    text = await describe_bytes(data, filename=up.filename or "image.png")
    if not text:
        return JSONResponse({"ok": False, "error": "识图失败（视觉模型不可用）"}, status_code=502)
    if ephemeral:
        # 临时对话识图不落盘图片文件
        return {"ok": True, "description": text}

    # 落盘图片：文件名 = md5 前缀 + 扩展名（复用 /api/images/ 服务的命名白名单）。
    # 扩展名按文件真实内容（魔数）判断，而非上传文件名，避免「.jpg 名存 PNG 内容」
    # 导致某些严格浏览器不渲染。P3-28：8MB 图的 md5+写盘是同步重操作，挪进
    # 线程池，不卡事件循环。
    import asyncio
    from ..storage.media_store import save_media

    ext = _detect_ext(data, up.filename or "")

    def _persist() -> str | None:
        try:
            digest = hashlib.md5(data).hexdigest()[:16]
            fname = f"vision_{digest}{ext}"
            save_media(f"imgs/{fname}", data, domain="media", data_dir=config.data_dir)
            return fname
        except OSError:
            return None

    fname = await asyncio.to_thread(_persist)
    if fname is None:
        # 落盘失败不阻塞识图：仅返回描述，前端退化为纯文本
        return {"ok": True, "description": text}
    return {"ok": True, "description": text, "image_url": f"/api/images/{fname}"}
