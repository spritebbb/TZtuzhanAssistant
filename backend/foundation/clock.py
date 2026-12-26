# -*- coding: utf-8 -*-
"""L0 时间源：全项目唯一的「现在」入口。

为什么需要它（Phase 1 Slice 1.1）：仓储层/事件层/迁移层都要写时间戳，历史上
各处直接 ``datetime.now()``，测试只能靠「附近区间」断言，跨天/跨午夜用例不可
复现。把「现在」收口成一个可替换的函数后，用例可以用 ``override_now()`` 钉死
时间点，生产行为不变。

层约束（硬性）：本模块属于 L0，**不得**导入 ``backend.core`` / ``backend.storage``
/ ``backend.api`` / ``backend.repositories`` / ``backend.orchestration``。
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from datetime import date, datetime
from typing import Iterator, Optional

__all__ = ["now", "today", "iso_now", "override_now", "reset_for_test", "overridden"]

# 进程级覆盖值。用锁保护：覆盖是测试夹具级操作，跨线程可见比线程局部更符合
# 直觉（用例在主线程设值、后台线程读时间也应看到同一「现在」）。
_lock = threading.RLock()
_override: Optional[datetime] = None


def now() -> datetime:
    """当前时间（被 ``override_now`` 覆盖时返回覆盖值）。

    覆盖值原样返回（不复制），因此调用方不要就地修改返回值。
    """
    with _lock:
        value = _override
    if value is not None:
        return value
    return datetime.now()


def today() -> date:
    """当前日期（与 ``now()`` 同一时间源，覆盖时同步生效）。"""
    return now().date()


def iso_now() -> str:
    """当前时间的 ISO 字符串（秒精度，全库时间戳的标准格式）。"""
    return now().isoformat(timespec="seconds")


@contextmanager
def override_now(value: datetime) -> Iterator[datetime]:
    """在 ``with`` 块内把「现在」钉到 ``value``；退出时恢复上一层（可嵌套）。"""
    if not isinstance(value, datetime):
        raise TypeError("override_now 只接受 datetime")
    global _override
    with _lock:
        previous = _override
        _override = value
    try:
        yield value
    finally:
        with _lock:
            _override = previous


def overridden() -> Optional[datetime]:
    """当前是否处于覆盖态（是则返回覆盖值）。供排障/断言使用。"""
    with _lock:
        return _override


def reset_for_test() -> None:
    """清掉覆盖值（测试夹具收尾用；生产代码不应调用）。"""
    global _override
    with _lock:
        _override = None
