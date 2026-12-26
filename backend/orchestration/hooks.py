# -*- coding: utf-8 -*-
"""L3 运行时设施：``pipeline`` 属性钩子解析 + 领域事件安全投递。

为什么需要这一层：``backend.core.pipeline`` 一直是测试的打桩入口，现有用例里到处是

    patch("backend.core.pipeline.chat")
    patch("backend.core.pipeline.chat_stream")
    patch("backend.core.pipeline.db")
    patch("backend.core.pipeline.datetime")
    patch("backend.core.pipeline._spawn_memory_task")
    patch("backend.core.pipeline._needs_tool_loop")

拆分后真正的调用点搬进了本包。如果组件在 import 期就把这些名字绑成模块局部名字，
patch 会**静默失效**——测试照样绿，但实际测的是真实模型/真实时钟（历史上踩过）。
所以凡是被打桩的名字，一律在**调用点**经 :func:`resolve` 解析：先读
``backend.core.pipeline`` 模块上的同名属性，读不到才退回组件自己的默认值。
代价是一次 ``sys.modules`` 字典查找 + 一次 ``getattr``。

``publish`` 处理另一件容易出错的事：事件总线（``backend.foundation.events``）**不吞**
订阅方异常，所以旁路事件必须在调用点兜住，否则一个插件订阅报错就能让整轮回复失败。
"""
from __future__ import annotations

import sys
from datetime import datetime
from types import ModuleType
from typing import Any, TypeVar

from ..core.log import logger
from ..core.userdb import db as _userdb
from ..foundation.events import event_bus

PIPELINE_MODULE = "backend.core.pipeline"
_MISSING = object()
T = TypeVar("T")


def pipeline_module() -> ModuleType | None:
    """返回已加载的 ``backend.core.pipeline`` 模块（尚未导入时为 None）。"""
    return sys.modules.get(PIPELINE_MODULE)


def resolve(name: str, default: T) -> Any:
    """取 ``pipeline`` 模块上的同名属性；缺失或为 None 时返回 ``default``。"""
    module = pipeline_module()
    if module is not None:
        value = getattr(module, name, _MISSING)
        if value is not _MISSING and value is not None:
            return value
    return default


def db() -> Any:
    """当前生效的 userdb 门面（尊重 ``patch("backend.core.pipeline.db")``）。"""
    return resolve("db", _userdb)


def now() -> datetime:
    """当前时间（尊重 ``patch("backend.core.pipeline.datetime")`` 的假时钟）。

    原实现里睡眠门控、夜间边界、行为帧日历调制都读同一个模块级 ``datetime``，
    用例靠替换它来冻结时钟；这里保持同一语义，别改成 ``foundation.clock``。
    """
    return resolve("datetime", datetime).now()


def publish(event: Any) -> None:
    """把领域事件投递给 event_bus；订阅方异常不得影响本轮回复（事件是旁路）。"""
    try:
        event_bus.publish(event)
    except Exception:
        logger.exception("[orchestration] 领域事件投递失败（不影响本轮回复）：{}", type(event).__name__)


__all__ = ["PIPELINE_MODULE", "pipeline_module", "resolve", "db", "now", "publish"]
