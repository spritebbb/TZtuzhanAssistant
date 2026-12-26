# -*- coding: utf-8 -*-
"""在场状态的**基础**判定（不含「被连续消息唤醒」的覆盖）。

## 为什么单独一层（Phase 1 Slice 1.5b-1）

``presence`` 要在 ``rest`` 之上叠加唤醒覆盖（``sleep_gate.is_awake``），所以
``presence → sleep_gate``；而 ``sleep_gate`` 判「现在该不该当她在休息」又要读
presence 的**基础值**（``include_wake=False`` 那一支）——直接 import 就是双向环。

把「基础判定」下沉成独立一层，两边就都只单向依赖它：

    presence ──► presence_base ◄── sleep_gate
        └────────► sleep_gate

## 口径

与 ``presence._presence`` 逐条一致（顺序不能换）：
专注 > 休息/睡着 > 外出告知 > 移动端 > 日程默认。

## Prune-1（2026-10 极简地基）

专注陪伴（``core.focus``）与低频生活模板（``core.life_templates``）整片下线，
``focus`` / ``announced_offline`` 两支在场值随之退场；``focus_check`` 注入参数
一并删除——留着它只会是永不触发的死开关。
"""
from __future__ import annotations

from datetime import datetime

from . import schedule


def base_presence(
    user_id: str,
    activity: dict,
    state,
    *,
    now: datetime,
) -> str:
    """基础在场值：``rest`` / ``mobile`` / 日程默认。"""
    if state.resting or activity.get("activity") == "sleeping":
        return "rest"
    if activity.get("location_id") == "P-00":
        return "mobile"
    return schedule.current_presence(user_id)
