# -*- coding: utf-8 -*-
"""记忆管理（C7 第一步）：facts 的查看/改写/删除，删改同步清理向量索引。

Phase 2 Slice 2.1 拆分产物之一：本模块只负责「事实记忆本体」相关路由——
列表/改写/删除、呈现策略、置顶、冲突裁决，以及她未完成心事的可见与放下。
原先这些路由与偏好教学、审美房间、兴趣源等混在 ``memory_admin.py``（35 条路由、
482 行）里，职责与文件长度都不成比例；拆分后两个子路由由
:mod:`backend.api.memory_admin` 聚合，**URL 路径与响应字段一字未改**。

人工纠偏通路——用户在「记忆管理」页直接修正菟菚记错的事；
对话内自动纠偏（检测"你记错了"→ LLM 仲裁删除）见 core/memory_correction.py。
偏好教学/审美/兴趣源等用户主权路由见 :mod:`backend.api.user_prefs`。
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Body, Query
from fastapi.responses import JSONResponse

from ..core import pending_thoughts
from ..core.fact_lifecycle import (
    delete_fact_everywhere,
    resolve_fact_conflict_everywhere,
    update_fact_everywhere,
)
from ..core.log import logger
from ..core.userdb import (
    list_facts,
    update_fact_pinned,
    update_fact_surface_policy,
)
from ..storage.db_gateway import gateway
from ._schemas import (
    FactConflictResolutionResponse,
    FactListResponse,
    OkResponse,
    PendingThoughtsResponse,
)

router = APIRouter(prefix="/api/memory", tags=["memory"])


def _current_user_id() -> str:
    """当前人格作用域的用户 id（本模块唯一的取用户入口）。

    经聚合模块 :mod:`backend.api.memory_admin` 间接调用，而不是把
    ``active_user_id`` 直接绑进本模块：拆分前 35 条记忆路由共用同一个
    ``memory_admin.active_user_id`` 符号，测试用
    ``patch.object(memory_admin, "active_user_id", ...)`` 打桩整个记忆面
    （见 tests/test_aesthetic_preferences.py）。若子模块各自 import 原始函数，
    那次打桩会静默失效——测试照跑，但打的是空桩，「隔离到 api-user」不再成立。
    保留这一层间接，等于把「整片记忆路由共用一个可替换的取用户入口」原样带走。
    """
    from . import memory_admin  # 延迟导入：memory_admin 是本模块的聚合器，模块级导入会成环

    return memory_admin.active_user_id()


# ---- 事实记忆：列表 / 改写 / 删除 / 呈现策略 / 置顶 / 冲突裁决 ----


@router.get("/facts", response_model=FactListResponse)
async def api_list_facts(limit: int = Query(200, ge=1, le=500)):
    return {"ok": True, "facts": list_facts(_current_user_id(), limit)}


def _version_conflict(uid: str, fact_id: int, expected: str | None) -> bool:
    """F07 版本化编辑：客户端带了 version 且与现状不符 → 409。"""
    if not expected:
        return False
    from ..core.memory_salience import fact_version

    with gateway.read() as conn:
        row = conn.execute(
            "SELECT * FROM facts WHERE user_id=? AND id=?", (uid, int(fact_id))
        ).fetchone()
    if row is None:
        return False  # 不存在交给 404 分支
    return fact_version(row) != str(expected)


@router.put("/facts/{fact_id}", response_model=OkResponse)
async def api_update_fact(fact_id: int, content: str = Body(..., embed=True),
                          expected_version: str | None = Body(None, embed=True)):
    uid = _current_user_id()
    content = content.strip()
    if not content:
        return JSONResponse({"ok": False, "error": "内容不能为空"}, status_code=400)
    if await asyncio.to_thread(_version_conflict, uid, fact_id, expected_version):
        return JSONResponse({"ok": False, "error": "这条记忆已变化，请刷新后再改"}, status_code=409)
    if not await asyncio.to_thread(update_fact_everywhere, uid, fact_id, content):
        return JSONResponse({"ok": False, "error": "这条记忆不存在"}, status_code=404)
    logger.info("[记忆管理] 改写事实 #{}: {}", fact_id, content[:40])
    return {"ok": True}


@router.delete("/facts/{fact_id}", response_model=OkResponse)
async def api_delete_fact(fact_id: int, expected_version: str | None = None):
    uid = _current_user_id()
    if await asyncio.to_thread(_version_conflict, uid, fact_id, expected_version):
        return JSONResponse({"ok": False, "error": "这条记忆已变化，请刷新后再删"}, status_code=409)
    if not await asyncio.to_thread(delete_fact_everywhere, uid, fact_id):
        return JSONResponse({"ok": False, "error": "这条记忆不存在"}, status_code=404)
    logger.info("[记忆管理] 删除事实 #{}", fact_id)
    return {"ok": True}


@router.patch("/facts/{fact_id}/surface-policy", response_model=OkResponse)
async def api_update_fact_surface_policy(
    fact_id: int,
    surface_policy: str = Body(..., embed=True),
):
    uid = _current_user_id()
    if surface_policy not in {"normal", "do_not_proactively_surface"}:
        return JSONResponse({"ok": False, "error": "不支持的呈现策略"}, status_code=400)
    if not update_fact_surface_policy(uid, fact_id, surface_policy):
        return JSONResponse({"ok": False, "error": "这条记忆不存在"}, status_code=404)
    logger.info("[记忆管理] 修改事实 #{} 呈现策略: {}", fact_id, surface_policy)
    return {"ok": True}


@router.patch("/facts/{fact_id}/pinned", response_model=OkResponse)
async def api_update_fact_pinned(
    fact_id: int,
    pinned: bool = Body(..., embed=True),
):
    uid = _current_user_id()
    if not await asyncio.to_thread(update_fact_pinned, uid, fact_id, pinned):
        return JSONResponse({"ok": False, "error": "这条记忆不存在"}, status_code=404)
    logger.info("[记忆管理] {}事实 #{}", "固定" if pinned else "取消固定", fact_id)
    return {"ok": True}


@router.post("/facts/{fact_id}/resolve-conflict", response_model=FactConflictResolutionResponse)
async def api_resolve_fact_conflict(
    fact_id: int,
    action: str = Body(..., embed=True),
):
    if action not in {"accept_new", "keep_existing"}:
        return JSONResponse({"ok": False, "error": "不支持的确认操作"}, status_code=400)
    uid = _current_user_id()
    result = await asyncio.to_thread(
        resolve_fact_conflict_everywhere,
        uid,
        fact_id,
        accept_new=action == "accept_new",
    )
    if result is None:
        return JSONResponse({"ok": False, "error": "待确认记忆不存在"}, status_code=404)
    logger.info("[记忆管理] 冲突事实 #{} 已处理: {}", fact_id, action)
    return {"ok": True, "resolution": result}


# ---- 她的未完成心事：用户可见可放下（M5 用户主权 + 可观测统计）----


@router.get("/pending-thoughts", response_model=PendingThoughtsResponse)
async def api_pending_thoughts():
    """她的未完成心事：用户可见可放下（M5 用户主权 + 可观测统计）。"""
    uid = _current_user_id()
    listing = await asyncio.to_thread(_list_thoughts, uid)
    stats = await asyncio.to_thread(pending_thoughts.stats, uid)
    return {"ok": True, "thoughts": listing, "stats": stats}


def _list_thoughts(uid: str) -> list[dict]:
    from ..core.pending_thoughts import due_thoughts

    return due_thoughts(uid, limit=10)


@router.post("/pending-thoughts/{thought_id}/dismiss", response_model=OkResponse)
async def api_dismiss_thought(thought_id: int):
    uid = _current_user_id()
    if not await asyncio.to_thread(pending_thoughts.dismiss_thought, uid, thought_id):
        return JSONResponse({"ok": False, "error": "这条心事不存在或已处理"}, status_code=404)
    logger.info("[记忆管理] 用户放下了心事 #{}", thought_id)
    return {"ok": True}
