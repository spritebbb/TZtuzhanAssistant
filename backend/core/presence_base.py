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

## 为什么 ``focus_check`` 是参数（Phase 1 Slice 1.5b-2）

调用方的用例写 ``patch.object(presence, "focus_in_progress", return_value=False)``，
打的是 **presence 模块的属性**。若这里直接读本模块全局名 ``focus_in_progress``，
补丁会静默失效（测试照绿、实际读的是真实专注状态）——比报错更难发现。

所以专注判定做成注入参数：``presence`` 每次调用时把**它自己**的 ``focus_in_progress``
传进来（属性查找发生在调用期，补丁能命中）；不传（如 ``sleep_gate`` 的
「基础值」支路）时退回本模块绑定，行为与 Slice 1.5b-1 完全一致。这条注入不引入
任何新 import 边——presence 本来就依赖 presence_base。
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from . import schedule
from .focus import focus_in_progress


def base_presence(
    user_id: str,
    activity: dict,
    state,
    *,
    now: datetime,
    focus_check: Callable[[str], bool] | None = None,
) -> str:
    """基础在场值：``focus`` / ``rest`` / ``announced_offline`` / ``mobile`` / 日程默认。

    ``focus_check`` 为 ``None`` 时用本模块的 ``focus_in_progress``（默认口径）；
    调用方传入自己的同名符号，是为了让``patch.object(调用方模块, "focus_in_progress")``
    生效——见上文「为什么 focus_check 是参数」。
    """
    check = focus_in_progress if focus_check is None else focus_check
    if check(user_id):
        return "focus"
    if state.resting or activity.get("activity") == "sleeping":
        return "rest"
    try:
        from .life_templates import active_outing

        if active_outing(user_id, now=now) is not None:
            return "announced_offline"
    except Exception:
        pass
    if activity.get("location_id") == "P-00":
        return "mobile"
    return schedule.current_presence(user_id)
