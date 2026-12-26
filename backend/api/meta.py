# -*- coding: utf-8 -*-
"""工具状态与元信息接口。"""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from ..core.config import config
from ..core.effect_ledger import effect_stats
from ..core.mood import current_mood
from ..core.persona_profiles import active_profile, active_user_id
from ..plugins.loader import ui_capabilities
from ..tools.base import ToolRegistry
from ._schemas import MetaResponse, PresenceResponse

router = APIRouter(prefix="/api", tags=["meta"])


def _negative_mood(user_id: str) -> dict:
    """哄好玩法：负面情绪摘要。kind 是人话级标签（委屈/生气/不安），
    strength 只到档位（low/mid/high）——数值细节留在可解释面板。"""
    try:
        from ..core.emotion_state import active_emotions_map

        m = active_emotions_map(user_id)
        peak_name, peak = max(
            (("anger", m.get("anger", 0.0)), ("hurt", m.get("hurt", 0.0)), ("anxiety", m.get("anxiety", 0.0))),
            key=lambda pair: pair[1],
        )
        if peak < 0.35:
            return {"active": False, "kind": "", "level": ""}
        kind = {"anger": "在生气", "hurt": "有点委屈", "anxiety": "有些不安"}[peak_name]
        level = "high" if peak >= 0.6 else "mid"
        return {"active": True, "kind": kind, "level": level}
    except Exception:
        return {"active": False, "kind": "", "level": ""}


def _tool_status() -> dict:    return {
        # 搜索并不依赖付费 key：开启后可直接走 Bing/DDG，SEARCH_API_KEY
        # 只是在可用时把博查放到首选。状态灯应表达“能力已开启”，而不是“有 key”。
        "search": bool(config.search_enabled),
        "weather": bool(config.mood_city),
        "image": bool(config.image_api_key),
        "vision": bool(config.vision_api_key or config.image_api_key),
        "memory": True,
        "mcp": True,  # MCP 工具始终可用
    }


def _memory_status() -> dict:
    """记忆引擎运行状态（向量库可用性/embedding 模式/条目数），失败静默。

    Phase 0 Slice 0.3：Mem0 通道已删除，状态里不再有 ``mem0`` 字段（前端只读
    vector_enabled / vector_count / embed_mode）。
    """
    # 记忆明确关闭时，状态查询不得为了展示一个状态而初始化 Chroma 或触发模型加载。
    if not config.memory_v2:
        return {"vector_enabled": False, "vector_count": 0, "embed_mode": "disabled"}
    try:
        from ..core.memory import vector_store as vec
        from ..core.memory import embedding as emb

        stats = vec.stats()
        return {
            "vector_enabled": bool(stats.get("enabled")),
            "vector_count": sum(v for k, v in stats.items() if k != "enabled" and isinstance(v, int)),
            # 状态接口绝不能同步触发模型下载；预热由 app startup 的后台任务负责。
            "embed_mode": (
                f"model:{emb.current_model()}" if emb.is_loaded()
                else ("hash" if config.memory_embed_force else "warming")
            ),
        }
    except Exception:
        return {"vector_enabled": False, "vector_count": 0, "embed_mode": "unknown"}


@router.get("/meta", response_model=MetaResponse)
async def api_meta(session_id: str = ""):
    """工具开关状态 + 完整工具清单 + 基本信息 + 心情。session_id 可选：传入时按会话隔离用户身份。"""
    import asyncio

    from ..api.chat import _user_id
    from ..core.presence import visual_state
    from ..core.search import last_error as search_last_error

    from ..core.affection import display as affection_display

    uid = _user_id(session_id) if session_id else active_user_id()
    # P1-7：心情基线在天气缓存未命中时会同步 urlopen 多个天气引擎（单引擎
    # 超时 10-25s + wttr 兜底 8s）——此前直接跑在事件循环上，把全部请求与
    # SSE 心跳冻结半分钟以上。挪进线程池；本端点是前端主轮询，每天首次
    # 访问（缓存过期/重启后）必踩这条路径。
    mood_val, mood_label = await asyncio.to_thread(
        current_mood, uid, city=config.mood_city
    )
    # 心情 emoji 映射
    if mood_val >= 85:
        mood_emoji = "🤩"
    elif mood_val >= 65:
        mood_emoji = "😄"
    elif mood_val >= 45:
        mood_emoji = "🙂"
    elif mood_val >= 25:
        mood_emoji = "😐"
    else:
        mood_emoji = "😞"
    return {
        "ok": True,
        "uid": uid,
        "tools": _tool_status(),
        "memory": _memory_status(),
        "search_last_error": search_last_error(),
        "tool_list": [t.model_dump() for t in ToolRegistry.list()],
        "mood": {"value": mood_val, "label": mood_label, "emoji": mood_emoji},
        # 哄好玩法：负面情绪摘要（anger/hurt/anxiety 的当前强度），
        # 前端据此显示「她好像有点委屈」徽标；数值只到类别级，不暴露分数。
        "negative_mood": _negative_mood(uid),
        "affection": affection_display(uid),
        "persona": active_profile(),
        "visual_state": visual_state(uid),
        # Phase 1 Slice 1.4 界面能力面：由已加载且未禁用的插件 PLUGIN_META 现算。
        # 前端据此决定露不露「陪伴工坊 / 角落收藏 / 酒馆桥 / 世界资讯 / 本地语音」
        # 这些入口；插件启停后立刻反映，不做缓存。
        "ui_capabilities": ui_capabilities(),
        # 旁路副作用台账：本轮/累计被吞掉的失败（只记名称与错误类型，不记用户内容）。
        # 没有它，「回复照常」和「某路静默降级」在外部看起来完全一样。
        "effect_stats": effect_stats(),
    }


@router.get("/presence", response_model=PresenceResponse)
async def api_presence():
    """她此刻在做什么（行程只读）+ 最近的生活事件（体验收口状态行）。

    L06 外出事件的消费：active_outing 只表示当前仍处于两小时外出窗；
    recent_events 永久合并外出流，满足拍板 #10「沉默但留提醒」（新→旧）。
    """
    import asyncio

    from ..core.schedule import current_activity, latest_life_event

    uid = active_user_id()
    from ..core.persona_profiles import DEFAULT_PERSONA_ID, active_id

    default_persona = active_id() == DEFAULT_PERSONA_ID
    if default_persona:
        try:
            activity = current_activity(uid)
        except Exception:
            activity = {"block_id": "", "activity": "unknown", "activity_label": "",
                        "location_id": "", "location_label": ""}
        try:
            events = await asyncio.to_thread(latest_life_event, uid)
        except Exception:
            events = []
    else:
        # 行程/生活事件是菟菚的正典生活内容，其他人格返回中性占位
        activity = {"block_id": "", "activity": "unknown", "activity_label": "",
                    "location_id": "", "location_label": ""}
        events = []

    active_outing = None
    if default_persona:
        try:
            from ..core.life_templates import active_outing as current_outing, latest_outing

            outings = await asyncio.to_thread(latest_outing, uid)
            active_outing = await asyncio.to_thread(current_outing, uid)
            # 合并外出流进生活流（前端无需区分两种来源）
            events = sorted(
                events + outings, key=lambda e: str(e.get("occurred_at") or ""),
                reverse=True,
            )
        except Exception:
            pass
    from ..core.presence import visual_state

    return {"ok": True, "activity": activity, "recent_events": events,
            "active_outing": active_outing, "visual_state": visual_state(uid)}
