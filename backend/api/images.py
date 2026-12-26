# -*- coding: utf-8 -*-
"""图片服务接口（生图结果文件、人设图、favicon）。"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse, Response

from ..core.config import config
from ..storage import media_store, runtime

_DATA_DIR = config.data_dir
_MEDIA_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}
_PERSONA_IMG = Path(__file__).resolve().parents[2] / "assets" / "persona.png"
_PERSONA_CUTOUT = Path(__file__).resolve().parents[2] / "assets" / "persona_cutout.png"
_PERSONA_FULL = Path(__file__).resolve().parents[2] / "assets" / "hotaru_v1_nohalo.png"
_PERSONA_STATES = Path(__file__).resolve().parents[2] / "assets" / "persona_states"
_PERSONA_STATE_NAMES = {"low", "plain", "lazy", "happy", "excited"}

router = APIRouter(tags=["images"])


async def _serve_media(subdir: str, filename: str):
    if not re.fullmatch(r"[A-Za-z0-9_-]+\.(png|jpg|jpeg|gif|webp)", filename):
        return JSONResponse({"ok": False, "error": "非法文件名"}, status_code=400)
    data_dir = config.data_dir
    if runtime.encrypted_mode():
        raw = await asyncio.to_thread(
            media_store.read_media, f"{subdir}/{filename}", data_dir=data_dir
        )
        if raw is None:
            return JSONResponse({"ok": False, "error": "图片不存在"}, status_code=404)
        ext = Path(filename).suffix.lower()
        return Response(content=raw, media_type=_MEDIA_MIME.get(ext, "application/octet-stream"))
    p = data_dir / subdir / filename
    if not p.exists():
        return JSONResponse({"ok": False, "error": "图片不存在"}, status_code=404)
    return FileResponse(p)


@router.get("/api/images/screenshots/{filename}", response_class=FileResponse, response_model=None)
async def api_screenshot(filename: str):
    """截图文件服务（data/screenshots/ 下的图片，供前端/LLM 访问）。"""
    return await _serve_media("screenshots", filename)


@router.get("/api/images/{filename}", response_class=FileResponse, response_model=None)
async def api_image(filename: str):
    """生图结果文件服务（data/imgs/ 下的图片）。"""
    return await _serve_media("imgs", filename)


@router.get("/persona", response_class=FileResponse, response_model=None)
async def persona_image():
    """菟菚人设图。"""
    if _PERSONA_IMG.exists():
        return FileResponse(_PERSONA_IMG, media_type="image/png")
    return JSONResponse({"ok": False, "error": "人设图未找到"}, status_code=404)


@router.get("/persona/cutout", response_class=FileResponse, response_model=None)
async def persona_cutout():
    """菟菚透明半身立绘（抠图，用于头像/侧栏）。"""
    if _PERSONA_CUTOUT.exists():
        return FileResponse(_PERSONA_CUTOUT, media_type="image/png")
    return JSONResponse({"ok": False, "error": "立绘未找到"}, status_code=404)


@router.get("/persona/full", response_class=FileResponse, response_model=None)
async def persona_full():
    """菟菚透明全身立绘（抠图，用于主区角色背景）。

    NP-13：激活人格自带 portraits/plain.png 时优先（立绘随人格包走），
    否则回退全局默认。
    """
    active = _active_portrait("plain")
    if active is not None:
        return FileResponse(active, media_type="image/png")
    if _PERSONA_FULL.exists():
        return FileResponse(_PERSONA_FULL, media_type="image/png")
    return JSONResponse({"ok": False, "error": "立绘未找到"}, status_code=404)


def _active_portrait(state: str):
    """激活人格包内的立绘路径；未带立绘/状态非法/读取失败返回 None。"""
    if state not in _PERSONA_STATE_NAMES:
        return None
    try:
        from ..core.persona_profiles import active_card_path

        path = active_card_path().parent / "portraits" / f"{state}.png"
    except Exception:
        return None
    return path if path.is_file() else None


@router.get("/persona/full/{state}", response_class=FileResponse, response_model=None)
async def persona_full_state(state: str):
    """按五档心情返回差分立绘；人格包立绘优先，缺档回退包内 plain，再回退全局。"""
    if state not in _PERSONA_STATE_NAMES:
        return JSONResponse({"ok": False, "error": "未知立绘状态"}, status_code=404)
    active = _active_portrait(state)
    if active is None and state != "plain":
        active = _active_portrait("plain")
    if active is not None:
        return FileResponse(active, media_type="image/png")
    path = _PERSONA_STATES / f"{state}.png"
    if path.exists():
        return FileResponse(path, media_type="image/png")
    if _PERSONA_FULL.exists():
        return FileResponse(_PERSONA_FULL, media_type="image/png")
    return JSONResponse({"ok": False, "error": "立绘未找到"}, status_code=404)


@router.get("/favicon.ico", response_class=FileResponse, response_model=None)
async def favicon():
    """站点图标：直接用菟菚人设图。"""
    if _PERSONA_IMG.exists():
        return FileResponse(_PERSONA_IMG, media_type="image/png")
    return JSONResponse({"ok": False, "error": "人设图未找到"}, status_code=404)
