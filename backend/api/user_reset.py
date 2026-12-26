# -*- coding: utf-8 -*-
"""彻底重置接口：用户主动选择「重新开始/失忆」时调用。"""
from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from ..core.log import logger
from ..core import reset as reset_core
from ._schemas import ResetResponse

router = APIRouter(prefix="/api", tags=["reset"])


@router.post("/user/reset", response_model=ResetResponse)
async def api_user_reset(deep: bool = False):
    """让菟菚忘记当前用户积累的一切（好感/昵称/记忆/向量/当前会话气泡）。

    ``deep=true`` 额外清除当前人格的归档、本机全部备份与语音缓存。
    返回清理统计。此操作不可撤销（默认不删除归档），前端调用前应二次确认。
    """
    try:
        stats = await reset_core.reset_everything(deep=deep)
        if not stats.get("ok"):
            logger.warning("[重置] 用户重置未完整完成：{}", stats.get("failures"))
            reason = "、".join(stats.get("failures") or ["清理结果未核验"])
            return JSONResponse(
                {"ok": False, "error": f"重置未完成，{reason}", "reset": stats},
                status_code=500,
            )
        logger.info("[重置] 用户主动触发彻底重置完成：{}", stats)
        return {"ok": True, "reset": stats}
    except reset_core.ResetSuperseded as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)
    except Exception:
        logger.exception("[重置] 重置失败")
        return JSONResponse({"ok": False, "error": "重置中断，部分数据可能已清理"}, status_code=500)
