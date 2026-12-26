"""L08 unified, explainable visual presence derived from existing state owners."""
from __future__ import annotations

from datetime import datetime

from . import schedule
from .affection import bond_level_dimensions, dimensions_of, dimensions_stage
from .persona_profiles import active_id, active_profile
from .presence_base import base_presence, focus_in_progress
from .state import load_state


def _energy_band(value: int) -> str:
    if value < 35:
        return "low"
    if value < 70:
        return "medium"
    return "high"


# 「基础在场值」的定义已下沉到 ``presence_base.py``（Slice 1.5b-1）：
# ``sleep_gate`` 判「现在是否在休息」要读它，而本模块又要 import ``sleep_gate``
# 做唤醒覆盖——两边互相 import 就是导入环。这里保留 ``_presence`` 这个名字
# （旧调用点/旧测试按它找），实现交给 presence_base 的唯一一份。
#
# Slice 1.5b-2：``focus_in_progress`` 也由本模块再导出（取自 presence_base，边不变），
# 并在**每次调用**时把它作为 ``focus_check`` 传下去——传的是「本模块当前属性」，
# 所以 ``patch.object(presence, "focus_in_progress", ...)`` 能照样命中
# （用例一直是这么打的；名字缺失时 patch 会直接 AttributeError）。
def _presence(user_id: str, activity: dict, state, *, now: datetime) -> str:
    return base_presence(
        user_id, activity, state, now=now, focus_check=focus_in_progress
    )


def _with_wake_override(user_id: str, value: str, *, now: datetime) -> str:
    if value != "rest":
        return value
    try:
        from .sleep_gate import is_awake

        return "home" if is_awake(user_id, now=now) else value
    except Exception:
        return value


def current_presence(
    user_id: str,
    *,
    now: datetime | None = None,
    include_wake: bool = True,
) -> str:
    """返回与 VisualState 完全一致的当前在场状态，供聊天行为约束复用。"""
    instant = now or datetime.now().astimezone()
    value = _presence(
        user_id,
        schedule.current_activity(user_id, now=instant),
        load_state(user_id, create_if_missing=False),
        now=instant,
    )
    return _with_wake_override(user_id, value, now=instant) if include_wake else value


def visual_state(user_id: str, *, now: datetime | None = None,
                 persona_id: str | None = None, profile: dict | None = None) -> dict:
    """Build the UI state without creating events or exposing prompt material."""
    instant = now or datetime.now().astimezone()
    activity = schedule.current_activity(user_id, now=instant)
    state = load_state(user_id, create_if_missing=False)
    current_profile = profile or active_profile()
    current_persona = persona_id or str(current_profile.get("id") or active_id())
    presence = _presence(user_id, activity, state, now=instant)
    presence = _with_wake_override(user_id, presence, now=instant)
    trust, intimacy = dimensions_of(user_id)
    stage = dimensions_stage(trust, intimacy)
    bond_info = bond_level_dimensions(trust, intimacy)
    bond = bond_info[0] if bond_info else ""
    motion_enabled = current_profile.get("motion_enabled", True) is not False
    return {
        "persona_id": current_persona,
        "revision": int(instant.timestamp() * 1_000_000),
        "mood_label": state.emotion_name,
        "bond_label": bond or stage,
        "energy_band": _energy_band(int(state.energy)),
        "activity_kind": str(activity.get("activity") or "unknown"),
        "presence": presence if presence in {"home", "mobile", "announced_offline", "rest", "focus"} else "home",
        "quiet": presence == "focus" or not motion_enabled,
        "reduced_motion": not motion_enabled,
        "source_time": instant.isoformat(timespec="seconds"),
    }
