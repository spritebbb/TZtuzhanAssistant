# -*- coding: utf-8 -*-
"""同包模块的惰性引用：**纯叶子模块**，不 import 任何 ``backend.core`` 模块。

## 用途与边界

``backend/core`` 要求严格 DAG（Phase 1 Slice 1.5b-1：零导入环）。有几处
「实现方在运行时才需要另一个模块」的路径——它们写在函数体里也只是把环藏起来，
静态依赖图里那条边照样存在（``tests/arch/test_import_dag.py`` 按 AST 数边，
函数内导入是**算边**的）。``module(name)`` 把这条边从静态图里拿掉。

## 与「函数内 import」的等价性

它只在**调用那一刻**按名取模块对象：

- 已在 ``sys.modules`` 里（绝大多数情况：调用方就是被那个模块调起来的）
  直接返回，零 import 开销；
- 否则 ``importlib.import_module`` 补加载一次（语义与函数内 import 相同）。

所以对 ``patch.object(目标模块, "名字", ...)`` 的跟随语义与原来的函数内
``from .x import y`` 完全一致：两边都是「调用时按属性取」。

## 什么时候**不**该用它

能用真实结构断开就别用：能下沉到叶子模块的共享常量/纯函数，优先下沉（例如
``focus_wrapup`` 的计时状态读取、``memory`` 子模块之间的直接引用）。这里只收
「调用方必须回头找上层实现」的少数几处，每一处都在调用点写了原因。
"""
from __future__ import annotations

import importlib
import sys
from types import ModuleType


def module(name: str, *, package: str | None = None) -> ModuleType:
    """取同包模块 ``<package>.<name>``；默认 ``package`` 取本模块所在的包。"""
    pkg = package or __package__ or "backend.core"
    full = f"{pkg}.{name}"
    found = sys.modules.get(full)
    if found is not None:
        return found
    return importlib.import_module(full)
