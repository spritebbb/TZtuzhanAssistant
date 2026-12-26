# -*- coding: utf-8 -*-
"""工具状态与元信息接口。"""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from ..core.config import config
from ..core.effect_ledger import effect_stats
from ..core.persona_profiles import active_profile, active_user_id
from ..core.search import is_search_configured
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
        # 搜索只剩 DeepSeek 官方通道：开关打开还不够，必须有 key（环境变量或
        # 「扩展 → 联网搜索与网页抓取」插件配置）。状态灯要表达「真的能用」，
        # 不能像多引擎时代那样「开关开=绿」——那会让用户点了搜索才发现没 key。
        "search": bool(config.search_enabled and is_search_configured()),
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
    from ..core.state import load_state

    from ..core.affection import display as affection_display

    uid = _user_id(session_id) if session_id else active_user_id()
    # 情绪单一真相源（Slice B）：一次 load_state 取到投影后的情绪值，mood /
    # negative_mood / visual_state 全部由它派生，四处 100% 同源。
    # 同时也必须挪进线程池：load_state 里的精力推导会在天气缓存未命中时同步
    # urlopen（单引擎超时 10-25s + wttr 兜底 8s），跑在事件循环上会冻结全部
    # 请求与 SSE 心跳。
    st = await asyncio.to_thread(load_state, uid, create_if_missing=False)
    mood_val, mood_label = int(st.emotion), st.emotion_name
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
        # 复用同一次 load_state 的结果：visual_state 不再自己再读一遍库。
        "visual_state": visual_state(uid, state=st),
        # Phase 1 Slice 1.4 界面能力面：由已加载且未禁用的插件 PLUGIN_META 现算。
        # 前端据此决定露不露「桌面感知」这类入口；插件启停后立刻反映，不做缓存。
        "ui_capabilities": ui_capabilities(),
        # 旁路副作用台账：本轮/累计被吞掉的失败（只记名称与错误类型，不记用户内容）。
        # 没有它，「回复照常」和「某路静默降级」在外部看起来完全一样。
        "effect_stats": effect_stats(),
    }


@router.get("/presence", response_model=PresenceResponse)
async def api_presence():
    """她此刻在做什么（行程只读）+ 最近的生活事件（体验收口状态行）。

    recent_events 为行程产生的生活事件（新→旧）。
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

    # Prune-1：低频生活模板（外出）整片下线，``active_outing`` 字段保留但恒为 None，
    # 使前端契约在 Prune-2 清理图形界面之前不变。
    active_outing = None
    from ..core.presence import visual_state

    return {"ok": True, "activity": activity, "recent_events": events,
            "active_outing": active_outing, "visual_state": visual_state(uid)}
