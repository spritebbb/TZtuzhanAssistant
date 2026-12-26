# -*- coding: utf-8 -*-
"""用户主权面（P2-02 / 38项#22 / P3-05B）：偏好教学、审美房间、互动偏好、
兴趣源、学习候选、体验统计、领域信任与关系气质。

Phase 2 Slice 2.1 拆分产物之一。原 ``memory_admin.py`` 把「事实记忆本体」与
「用户可教/可撤/可关的一切」混在同一个 482 行文件里（35 条路由），本模块承接
后者：只要语义是「用户说了算的东西」（教她、撤掉、屏蔽、关闭统计），都归这里；
事实记忆的增删改与冲突裁决见 :mod:`backend.api.memory_facts`。两个子路由由
:mod:`backend.api.memory_admin` 聚合，**URL 路径与响应字段一字未改**。
"""
from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, Body, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from ..core import aesthetic_preferences as aesthetics
from ..core import user_preferences as _prefs
from ..core.her_profile import her_profile
from ..core.log import logger
from ..core.userdb import db
from ._schemas import (
    AddressCandidatesResponse,
    AestheticsResponse,
    DomainTrustResponse,
    ExperienceMetricsClearResponse,
    ExperienceMetricsResponse,
    HerProfileResponse,
    InteractionStyleResponse,
    InterestFeedCreateResponse,
    InterestFeedListResponse,
    LearningCandidateActionResponse,
    LearningCandidateListResponse,
    OkResponse,
    PreferenceItemResponse,
    PreferenceListResponse,
    RelationshipStyleBlockResponse,
    RelationshipStyleResponse,
)

router = APIRouter(prefix="/api/memory", tags=["memory"])


def _current_user_id() -> str:
    """当前人格作用域的用户 id（本模块唯一的取用户入口）。

    与 :mod:`backend.api.memory_facts` 同款间接层，理由见该模块同名函数：
    拆分前整片记忆路由共用一个可被测试打桩的 ``memory_admin.active_user_id``，
    这里保留「经聚合模块取」的语义，避免既有打桩静默失效。
    """
    from . import memory_admin  # 延迟导入：memory_admin 是本模块的聚合器，模块级导入会成环

    return memory_admin.active_user_id()


# ---- L07 审美偏好 / 我们的角落（房间陈列 + 审美偏好）----


class AestheticInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    owner: Literal["user", "assistant"] = "user"
    category: Literal["color", "style", "motif", "layout"]
    value: str = Field(max_length=20)
    source_type: Literal["artifact", "knowledge_opinion"] | None = None
    source_id: int | None = Field(default=None, gt=0)


@router.get("/aesthetics", response_model=AestheticsResponse)
async def api_aesthetics():
    return {"ok": True, **await asyncio.to_thread(aesthetics.room, _current_user_id())}


@router.put("/aesthetics", response_model=OkResponse)
async def api_put_aesthetic(body: AestheticInput):
    try:
        await asyncio.to_thread(aesthetics.put_preference, _current_user_id(), **body.model_dump())
        return {"ok": True}
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=422)


@router.delete("/aesthetics/{preference_id}", response_model=OkResponse)
async def api_delete_aesthetic(preference_id: int):
    ok = await asyncio.to_thread(aesthetics.remove_preference, _current_user_id(), preference_id)
    return JSONResponse({"ok": ok}, status_code=200 if ok else 404)


class PlacementInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    x: float = Field(default=.5, ge=0, le=1, allow_inf_nan=False)
    y: float = Field(default=.5, ge=0, le=1, allow_inf_nan=False)
    hidden: bool = False
    slot: Literal["room"] = "room"
    theme_version: Literal[1] = 1


@router.put("/aesthetics/placements/{artifact_id}", response_model=OkResponse)
async def api_place_artifact(artifact_id: int, body: PlacementInput):
    try:
        await asyncio.to_thread(aesthetics.place, _current_user_id(), artifact_id, **body.model_dump())
        return {"ok": True}
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=422)


# ---- 双向了解 / 自动形成的互动偏好（说话风格 + 共同语言 + 场景表达）----


@router.get("/her-profile", response_model=HerProfileResponse)
async def api_her_profile():
    """双向了解：她稳定可被了解的一面（来自人格卡，运行时不可改写）。"""
    return {"ok": True, "sections": her_profile()}


@router.get("/interaction-style", response_model=InteractionStyleResponse)
async def api_interaction_style():
    """自动形成的互动偏好（说话风格提炼 + 共同语言），可查看、可重置。"""
    uid = _current_user_id()
    return {
        "ok": True,
        "style": await asyncio.to_thread(db.get_style, uid),
        "terms": await asyncio.to_thread(db.get_terms, uid, 30),
        "style_map": await asyncio.to_thread(db.get_style_map, uid, 30),
    }


@router.delete("/interaction-style", response_model=OkResponse)
async def api_reset_interaction_style():
    """重置自动形成的说话风格偏好；共同语言逐条删除。"""
    uid = _current_user_id()
    await asyncio.to_thread(db.set_style, uid, "")
    logger.info("[记忆管理] 已重置互动偏好（说话风格）: {}", uid)
    return {"ok": True}


@router.delete("/style-map/{style_id}", response_model=OkResponse)
async def api_delete_style_entry(style_id: int):
    """删除一条场景化表达观察（用户主权；删除后她不再拿到这条调子）。"""
    uid = _current_user_id()
    if not await asyncio.to_thread(db.del_style_map, uid, style_id):
        return JSONResponse({"ok": False, "error": "这条表达观察不存在"}, status_code=404)
    logger.info("[记忆管理] 删除场景化表达观察 #{}", style_id)
    return {"ok": True}


@router.delete("/terms/{term_id}", response_model=OkResponse)
async def api_delete_term(term_id: int):
    uid = _current_user_id()
    # L04：删共同语言时同步退役对应梗（侧表与偏好一致，删除后不能再讲）。
    from ..core.humor_memory import retire_term

    await asyncio.to_thread(retire_term, uid, term_id)
    if not await asyncio.to_thread(db.del_term, uid, term_id):
        return JSONResponse({"ok": False, "error": "这条共同语言不存在"}, status_code=404)
    logger.info("[记忆管理] 删除共同语言 #{}", term_id)
    return {"ok": True}


# ---- P2-02 用户偏好教学：查看 / 新增 / 更新 / 撤销 ----


@router.get("/preferences", response_model=PreferenceListResponse)
async def api_list_preferences(include_revoked: bool = Query(False)):
    uid = _current_user_id()
    items = await asyncio.to_thread(_prefs.list_preferences, uid, include_revoked)
    return {"ok": True, "items": items}


@router.get("/address-candidates", response_model=AddressCandidatesResponse)
async def api_address_candidates():
    """可查看的称呼候选与形成来源；不展示等级或数值进度。"""
    from ..core.affection import stage_of
    from ..core.conversation_rhythm import address_candidates

    uid = _current_user_id()
    user = await asyncio.to_thread(db.get_user, uid)
    stage = stage_of((user["affection"] if user else 0) or 0)
    data = await asyncio.to_thread(address_candidates, uid, stage=stage)
    return {"ok": True, **data}


@router.post("/preferences", response_model=PreferenceItemResponse)
async def api_create_preference(
    category: str = Body(...),
    value: dict = Body(...),
    source_message_id: int | None = Body(None),
):
    uid = _current_user_id()
    try:
        row = await asyncio.to_thread(
            _upsert_preference, uid, category, value, source_message_id
        )
    except _prefs.PreferenceError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=422)
    return {"ok": True, "item": row}


def _upsert_preference(uid: str, category: str, value: dict, source_message_id):
    return _prefs._upsert(uid, category, value, origin="user_teaching",
                          source_message_id=source_message_id, status="active",
                          confidence=1.0)


@router.put("/preferences/{pref_id}", response_model=PreferenceItemResponse)
async def api_update_preference(
    pref_id: int,
    value: dict = Body(...),
    expected_version: int = Body(...),
):
    uid = _current_user_id()
    try:
        row = await asyncio.to_thread(
            _prefs.update_preference_value, uid, pref_id, value, expected_version
        )
    except _prefs.PreferenceError as exc:
        status = 409 if "版本" in str(exc) else 404 if "不存在" in str(exc) else 422
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=status)
    return {"ok": True, "item": row}


@router.delete("/preferences/{pref_id}", response_model=PreferenceItemResponse)
async def api_revoke_preference(pref_id: int):
    uid = _current_user_id()
    try:
        row = await asyncio.to_thread(_prefs.revoke_preference, uid, pref_id)
    except _prefs.PreferenceError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)
    logger.info("[偏好教学] 撤销偏好 #{}", pref_id)
    return {"ok": True, "item": row}


# ---- §17.2 学习候选：模型只能提候选，用户逐条确认/拒绝（BatchGate 语义）----


@router.get("/learning-candidates", response_model=LearningCandidateListResponse)
async def api_learning_candidates(include_revoked: bool = Query(False)):
    """§17.2 学习候选：模型只能提候选，用户逐条确认/拒绝（BatchGate 语义）。"""
    from ..core.learning_pipeline import list_candidates

    uid = _current_user_id()
    items = await asyncio.to_thread(list_candidates, uid, include_revoked)
    return {"ok": True, "items": items}


# ---- 38项#22 兴趣源管理（授权域 CRUD：只有登记过的主题才会被外部检索）----


@router.get("/interest-feeds", response_model=InterestFeedListResponse)
async def api_interest_feeds_list():
    uid = _current_user_id()
    items = await asyncio.to_thread(db.list_interest_feeds, uid)
    return {"ok": True, "items": [dict(r) for r in items]}


@router.post("/interest-feeds", response_model=InterestFeedCreateResponse)
async def api_interest_feeds_add(body: dict = Body(...)):
    """登记授权兴趣源：{keywords: str, label?: str}；重复关键词 409。"""
    keywords = str(body.get("keywords") or "").strip()
    if not keywords or len(keywords) > 60:
        return JSONResponse({"ok": False, "error": "keywords 必填且 ≤60 字"}, status_code=422)
    uid = _current_user_id()
    feed_id = await asyncio.to_thread(
        db.add_interest_feed, uid, keywords, str(body.get("label") or "")
    )
    if feed_id is None:
        return JSONResponse({"ok": False, "error": "这个兴趣源已经登记过了"}, status_code=409)
    logger.info("[兴趣源] {} 登记授权源：{}", uid, keywords[:40])
    return {"ok": True, "id": feed_id}


@router.delete("/interest-feeds/{feed_id}", response_model=OkResponse)
async def api_interest_feeds_remove(feed_id: int):
    uid = _current_user_id()
    removed = await asyncio.to_thread(db.remove_interest_feed, uid, feed_id)
    if not removed:
        return JSONResponse({"ok": False, "error": "not found"}, status_code=404)
    return {"ok": True}


@router.post("/learning-candidates/{candidate_id}/confirm",
             response_model=LearningCandidateActionResponse)
async def api_learning_confirm(candidate_id: int):
    from ..core.learning_pipeline import LearningError, confirm

    uid = _current_user_id()
    try:
        result = await asyncio.to_thread(confirm, uid, candidate_id)
    except LearningError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)
    logger.info("[学习] 用户确认候选 #{} → {}", candidate_id, result.get("routed_to"))
    return {"ok": True, **result}


@router.delete("/learning-candidates/{candidate_id}",
               response_model=LearningCandidateActionResponse)
async def api_learning_revoke(candidate_id: int):
    from ..core.learning_pipeline import LearningError, revoke

    uid = _current_user_id()
    try:
        result = await asyncio.to_thread(revoke, uid, candidate_id)
    except LearningError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)
    return {"ok": True, **result}


# ---- P3-05B 本地质量统计：只返回聚合计数（无正文），可关可清 ----


@router.get("/experience-metrics", response_model=ExperienceMetricsResponse)
async def api_experience_metrics(days: int = Query(30, ge=1, le=90)):
    """P3-05B 本地质量统计：只返回聚合计数（无正文），可关可清。"""
    from ..core.experience_metrics import clear_user, enabled, summary  # noqa: F401

    uid = _current_user_id()
    if not enabled():
        return {"ok": True, "enabled": False, "items": []}
    items = await asyncio.to_thread(summary, uid, days=days)
    return {"ok": True, "enabled": True, "items": items}


@router.delete("/experience-metrics", response_model=ExperienceMetricsClearResponse)
async def api_experience_metrics_clear():
    """用户主动清理本人格统计（统计不属于关系包，删除即清空）。"""
    from ..core.experience_metrics import clear_user

    uid = _current_user_id()
    removed = await asyncio.to_thread(clear_user, uid)
    logger.info("[统计] 用户清理本地统计 {} 条", removed)
    return {"ok": True, "removed": removed}


# ---- L05 领域信任：高层可依赖程度 + 每域最多 2 条来源（不含内部权重）----


@router.get("/domain-trust", response_model=DomainTrustResponse)
async def api_domain_trust_get():
    """L05 领域信任：高层可依赖程度 + 每域最多 2 条来源（不含内部权重）。"""
    from ..core.domain_trust import get_snapshot

    uid = _current_user_id()
    return {"ok": True, **await asyncio.to_thread(get_snapshot, uid)}


@router.delete("/domain-trust/{domain}", response_model=OkResponse)
async def api_domain_trust_reset(domain: str):
    from ..core.domain_trust import DOMAINS, reset_domain

    if domain not in DOMAINS:
        return JSONResponse({"ok": False, "error": "未知领域"}, status_code=422)
    uid = _current_user_id()
    await asyncio.to_thread(reset_domain, uid, domain)
    logger.info("[领域信任] 用户重置 {} 域", domain)
    return {"ok": True}


# ---- L03 长期关系气质：高层描述 + 最多 2 条形成原因（不返回分数）----


@router.get("/relationship-style", response_model=RelationshipStyleResponse)
async def api_relationship_style_get():
    """L03 长期关系气质：高层描述 + 最多 2 条形成原因（不返回分数）。"""
    from ..core.relationship_style import derive_style, style_label

    uid = _current_user_id()
    result = await asyncio.to_thread(derive_style, uid)
    result["style_labels"] = [style_label(s) for s in result.get("style_ids", [])]
    return {"ok": True, **result}


@router.post("/relationship-style/{style}/block", response_model=RelationshipStyleBlockResponse)
async def api_relationship_style_block(style: str):
    """「不要这种气质」：走 P2-02 偏好屏蔽（category=style）。"""
    from fastapi import HTTPException

    from ..core.relationship_style import (
        RelationshipStyleError,
        block_style,
        style_label,
    )

    uid = _current_user_id()
    try:
        ok = await asyncio.to_thread(block_style, uid, style)
    except RelationshipStyleError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if not ok:
        return {"ok": True, "note": "已屏蔽过"}
    logger.info("[关系气质] 用户屏蔽 {}（{}）", style, style_label(style))
    return {"ok": True}


@router.delete("/relationship-style/{style}/block",
               response_model=RelationshipStyleBlockResponse)
async def api_relationship_style_unblock(style: str):
    """撤销气质屏蔽。"""
    from ..core.relationship_style import unblock_style

    uid = _current_user_id()
    ok = await asyncio.to_thread(unblock_style, uid, style)
    return {"ok": True, "removed": bool(ok)}
