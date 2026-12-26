# -*- coding: utf-8 -*-
"""L0 领域事件与进程内事件总线。

本切片只提供「事件形状 + 分发管道」，不接任何业务订阅方：TurnStarted /
UserMessagePersisted / TurnCommitted 等由 L3/L4 的聊天链路发布，订阅方
（关系事件、养成仪表盘、记忆策略…）在后续切片接入。

设计取舍：
- 事件是 ``frozen`` dataclass：不可变、可哈希、可放进集合/队列，避免订阅方
  改写出「同一事件在不同订阅者眼里不一样」的鬼故事；
- 总线只做进程内同步分发，不持久化、不重试（要可靠投递的走 outbox 表）；
- 订阅方异常**不吞**：基础层没有日志设施（L0 不能依赖 backend.core.log），
  静默吞异常会让「事件没送到」变成不可见故障。调用方按需 try/except。

层约束（硬性）：本模块属于 L0，**不得**导入 ``backend.core`` / ``backend.storage``
/ ``backend.api`` / ``backend.repositories`` / ``backend.orchestration``。
"""
from __future__ import annotations

import inspect
import threading
from dataclasses import dataclass
from typing import Any, Callable, Iterable, List, Tuple, Type

__all__ = [
    "TurnStarted",
    "UserMessagePersisted",
    "TurnCommitted",
    "AffectionChanged",
    "FactMutated",
    "ActivityCompleted",
    "DailyBatchTriggered",
    "UserResetRequested",
    "EventBus",
    "event_bus",
]

Handler = Callable[[Any], Any]


# ---- 事件定义（全部 frozen：不可变、可哈希、可安全共享） ----
# 字段一律给默认值：上游切片逐步填充，新增字段不破坏既有构造调用。


@dataclass(frozen=True)
class TurnStarted:
    """一轮对话开始（尚未落库任何消息）。"""

    user_id: str = ""
    turn_id: str = ""
    started_at: str = ""


@dataclass(frozen=True)
class UserMessagePersisted:
    """用户消息已落库（此后才允许派发「用户说了什么」类的后续动作）。"""

    user_id: str = ""
    message_id: int = 0
    role: str = "user"
    ts: str = ""


@dataclass(frozen=True)
class TurnCommitted:
    """一轮对话成功提交（可触发记忆提炼、关系事件、仪表盘刷新）。"""

    user_id: str = ""
    turn_id: str = ""
    committed_at: str = ""


@dataclass(frozen=True)
class AffectionChanged:
    """好感度变化（增量 + 变动后绝对值 + 原因）。"""

    user_id: str = ""
    delta: int = 0
    value: int | None = None
    reason: str = ""
    ts: str = ""


@dataclass(frozen=True)
class FactMutated:
    """事实记忆发生变更（action: add / update / delete / conflict）。"""

    user_id: str = ""
    fact_id: int = 0
    action: str = ""
    ts: str = ""
    content: str = ""


@dataclass(frozen=True)
class ActivityCompleted:
    """共同活动走到完成态（共读/专注/共创/清单通用）。"""

    user_id: str = ""
    activity_id: int = 0
    kind: str = ""
    ts: str = ""


@dataclass(frozen=True)
class DailyBatchTriggered:
    """每日批量任务被触发（衰减/日报/画像提炼的统一起点）。"""

    user_id: str = ""
    day: str = ""
    ts: str = ""


@dataclass(frozen=True)
class UserResetRequested:
    """用户请求重置数据（清空前发布，供各层准备/清理运行态）。"""

    user_id: str = ""
    scope: str = "all"
    ts: str = ""


# ---- 事件总线 ----


class EventBus:
    """进程内事件总线：按事件类型登记处理函数，同步或异步分发。

    - ``subscribe(event_type, handler)``：登记；返回 handler 便于当句柄用；
    - ``unsubscribe(event_type, handler)``：注销；返回到底是否注销成功；
    - ``publish(event)``：同步分发，返回各处理函数（同步）返回值列表；
    - ``publish_async(event)``：异步分发，可等待协程处理函数；
    - ``reset_for_test()``：清空全部订阅（测试夹具用）。

    订阅按「事件类型的 MRO」匹配：订阅基类可收到子类事件。同一 (类型, 函数)
    重复登记只保留一份（幂等），避免同一处理函数被多模块重复订阅后执行多次。
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._handlers: dict[Type[Any], List[Handler]] = {}

    # ---- 订阅管理 ----
    def subscribe(self, event_type: Type[Any], handler: Handler) -> Handler:
        """登记处理函数（幂等：同一类型下同一个函数只登记一次）。"""
        if not callable(handler):
            raise TypeError("event handler 必须可调用")
        with self._lock:
            handlers = self._handlers.setdefault(event_type, [])
            if handler not in handlers:
                handlers.append(handler)
        return handler

    def subscribe_many(
        self, event_types: Iterable[Type[Any]], handler: Handler
    ) -> Handler:
        """一次性把同一个处理函数登记到多个事件类型上。"""
        for event_type in event_types:
            self.subscribe(event_type, handler)
        return handler

    def unsubscribe(self, event_type: Type[Any], handler: Handler) -> bool:
        """注销处理函数；未登记过返回 False（不抛错，便于收尾时无脑调用）。"""
        with self._lock:
            handlers = self._handlers.get(event_type)
            if not handlers or handler not in handlers:
                return False
            handlers.remove(handler)
            if not handlers:
                self._handlers.pop(event_type, None)
            return True

    def subscribers(self, event_type: Type[Any]) -> Tuple[Handler, ...]:
        """某事件类型当前登记的处理函数快照（含 MRO 继承匹配）。"""
        return tuple(self._matching(event_type))

    def handler_count(self, event_type: Type[Any] | None = None) -> int:
        """已登记处理函数数量；``event_type`` 为 None 时统计全部。"""
        with self._lock:
            if event_type is None:
                return sum(len(items) for items in self._handlers.values())
            return len(self._handlers.get(event_type, ()))

    def reset_for_test(self) -> None:
        """清空全部订阅（测试夹具收尾用；生产代码不应调用）。"""
        with self._lock:
            self._handlers.clear()

    # ---- 分发 ----
    def publish(self, event: Any) -> List[Any]:
        """同步分发事件，返回各处理函数的返回值（协程返回值记为 None）。

        ``publish`` 不处理协程处理函数——遇到协程返回值会立即关闭它（避免
        "coroutine was never awaited" 噪声）并记 None。需要等待异步处理函数
        请用 ``publish_async``。
        """
        results: List[Any] = []
        for handler in self._matching(type(event)):
            result = handler(event)
            if inspect.isawaitable(result):
                _close_awaitable(result)
                result = None
            results.append(result)
        return results

    async def publish_async(self, event: Any) -> List[Any]:
        """异步分发事件：协程返回值逐个 await，其余原样收集。"""
        results: List[Any] = []
        for handler in self._matching(type(event)):
            result = handler(event)
            if inspect.isawaitable(result):
                result = await result
            results.append(result)
        return results

    # ---- 内部 ----
    def _matching(self, event_type: Type[Any]) -> List[Handler]:
        """收集与 event_type（含其 MRO 父类）匹配的处理函数快照。"""
        with self._lock:
            matched: List[Handler] = []
            for klass in getattr(event_type, "__mro__", (event_type,)):
                for handler in self._handlers.get(klass, ()):
                    if handler not in matched:
                        matched.append(handler)
            return matched


def _close_awaitable(value: Any) -> None:
    """关闭未被 await 的协程，避免 RuntimeWarning 噪声。"""
    closer = getattr(value, "close", None)
    if callable(closer):
        closer()


# 模块级单例：全进程共用一条总线（订阅方 import 即可用）。
event_bus = EventBus()
