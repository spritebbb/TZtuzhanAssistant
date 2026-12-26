# -*- coding: utf-8 -*-
"""L0 基础层：不依赖任何上层（core / storage / api / repositories / orchestration）。

导出三类原语：
- 时间源：``now`` / ``today`` / ``iso_now`` / ``override_now`` / ``reset_clock_for_test``；
- 领域事件：8 个 frozen 事件 + ``EventBus`` + 单例 ``event_bus``；
- 重置注册表：``TableSpec`` / ``ResetRegistry`` + 单例 ``reset_registry``。

命名提示：``reset_registry`` 模块与它里面的单例同名。本包把包级属性
``reset_registry`` 指向**单例**（``from backend.foundation import reset_registry``
拿到的是实例）；要拿模块请走 ``from backend.foundation.reset_registry import TableSpec``
或本包导出的别名 ``reset_registry_module``。

三个模块各自的 ``reset_for_test`` 重名，这里按模块加前缀导出，避免
``from backend.foundation import reset_for_test`` 拿错一个。
"""
from __future__ import annotations

from . import clock, events
from . import reset_registry as reset_registry_module
from .clock import iso_now, now, overridden, override_now, today
from .clock import reset_for_test as reset_clock_for_test
from .events import (
    ActivityCompleted,
    AffectionChanged,
    DailyBatchTriggered,
    EventBus,
    FactMutated,
    TurnCommitted,
    TurnStarted,
    UserMessagePersisted,
    UserResetRequested,
    event_bus,
)
from .reset_registry import (
    SCOPE_GLOBAL,
    SCOPE_PER_USER,
    ResetRegistry,
    TableSpec,
    reset_registry,
)

# 包级 reset_for_test 便捷别名（绑定到对应单例的清理方法）。
reset_events_for_test = event_bus.reset_for_test
reset_registry_for_test = reset_registry.reset_for_test

__all__ = [
    # 子模块
    "clock",
    "events",
    "reset_registry_module",
    # 时间
    "now",
    "today",
    "iso_now",
    "overridden",
    "override_now",
    "reset_clock_for_test",
    # 事件
    "EventBus",
    "event_bus",
    "TurnStarted",
    "UserMessagePersisted",
    "TurnCommitted",
    "AffectionChanged",
    "FactMutated",
    "ActivityCompleted",
    "DailyBatchTriggered",
    "UserResetRequested",
    "reset_events_for_test",
    # 重置注册表
    "ResetRegistry",
    "TableSpec",
    "reset_registry",
    "reset_registry_for_test",
    "SCOPE_PER_USER",
    "SCOPE_GLOBAL",
]
