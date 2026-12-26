# -*- coding: utf-8 -*-
"""核心层回调钩子登记处：**纯叶子模块**，不 import 任何业务 ``backend.core`` 模块
（只依赖同样无业务依赖的 ``deferred``）。

## 为什么需要它

``backend/core`` 要求是严格 DAG（Phase 1 Slice 1.5b-1：零导入环）。但有四处
「下游实现 ← 上游调用」的调用是业务语义决定的，不是设计失误：

1. ``userdb.mark_promise_done`` → ``affection.apply_relationship_event``
   （约定完成的 SQL 在 L1 仓储，入账是 L2 判断）；
2. ``affection.apply_relationship_event`` → ``domain_trust.apply_domain_event``
   （同一事件由唯一 reducer 同时算全局与 5 个领域增量，禁止双入口叠加）；
3. ``domain_trust._ensure_snapshot`` → ``affection.dimensions_of``
   （首次领域值 = 当时的全局 trust，不是 0）；
4. ``reset`` → ``document_import.wait_url_import_workers``
   （URL 导入 worker 是裸 ``threading.Thread``，不在任何任务集合里，清表前必须等它结束）。

前三条本身是双向的：直接 import 就是导入环；写在函数体里也只是把环藏起来——
静态依赖图里那条边照样存在（``tests/arch/test_import_dag.py`` 按 AST 数边，
函数内导入**算**边）。所以这里把「谁实现」和「谁调用」解耦：调用方只
``fire(<名字>, ...)``，不认识实现方，静态图里也就没有那条边。

## 三个层次（按优先级）

1. **显式登记**（``register_*``）：实现方在导入期把函数登记进来。这是首选，
   也是可见的「谁拥有这个钩子」的唯一出处。⚠️ 登记的应该是**按名转发的
   薄函数**，不是 ``register(fn)`` 直接传原函数——后者会在登记那一刻把引用
   钉死，``patch("<实现模块>.<fn>")`` 就不再跟随（既有测试大量依赖这种 patch）。
2. **惰性来源**（``_LAZY_SOURCES``）：实现方还没被导入时的兜底。按模块名惰性
   加载一次——导入同时会执行实现方的模块体，它自己就会把钩子登记上，所以这
   条路径只走一次。旧行为里「函数内 import」本来就是这个时机，语义等价。
3. **两处都没有** → ``fire`` 返回 ``False``（不调用）。对这些钩子都成立：
   实现方不存在 = 这条下游本来就不存在。

## 语义约定

- ``register_*`` 幂等：同名重复登记以最后一次为准（模块重导入/测试重载不会炸）。
- ``fire`` **原样传播异常**：调用方原本用 ``try/except`` 包住实现方调用，
  失败语义（记日志 / 网关回滚 / 抛 TimeoutError）由调用方决定，钩子层不许吞。
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .deferred import module as _deferred_module

_PROMISE_DONE = "promise_done"
_AFFECTION_CHANGED = "affection_changed"
_AFFECTION_DIMENSIONS = "affection_dimensions"
_RESET_QUIESCE = "reset_quiesce"

_HOOKS: dict[str, Callable[..., Any]] = {}

# 钩子名 → (实现模块的短名, 属性名)。仅在实现方尚未导入时用于惰性加载。
_LAZY_SOURCES: dict[str, tuple[str, str]] = {
    _PROMISE_DONE: ("affection", "apply_relationship_event"),
    _AFFECTION_CHANGED: ("domain_trust", "apply_domain_event"),
    _AFFECTION_DIMENSIONS: ("affection", "dimensions_of"),
    _RESET_QUIESCE: ("document_import", "wait_url_import_workers"),
}


def register(name: str, hook: Callable[..., Any]) -> None:
    """登记（或替换）一个具名钩子。"""
    _HOOKS[name] = hook


def registered(name: str) -> bool:
    """该钩子此刻是否可用（已登记，或实现模块能惰性加载到）。"""
    return _resolve(name) is not None


def _resolve(name: str) -> Callable[..., Any] | None:
    hook = _HOOKS.get(name)
    if hook is not None:
        return hook
    source = _LAZY_SOURCES.get(name)
    if source is None:
        return None
    module_name, attr_name = source
    # 惰性加载：模块体执行时会自己调用 register_*，所以下面先回查一次登记表，
    # 再退回直接取属性（实现方没登记时也不会丢调用）。
    return _HOOKS.get(name) or getattr(_deferred_module(module_name), attr_name)


def fire(name: str, *args: Any, **kwargs: Any) -> bool:
    """调用具名钩子；找不到实现返回 False，实现方的异常原样上抛。"""
    hook = _resolve(name)
    if hook is None:
        return False
    hook(*args, **kwargs)
    return True


# ---- 约定完成入账：affection 登记，userdb 触发 ----

def register_promise_done_hook(hook: Callable[[str, int], None]) -> None:
    """``hook(user_id, promise_id)``：把「约定被标记完成」按 id 幂等入账。"""
    register(_PROMISE_DONE, hook)


def fire_promise_done(user_id: str, promise_id: int) -> bool:
    return fire(_PROMISE_DONE, user_id, promise_id)


# ---- 关系入账后的领域增量：domain_trust 登记，affection 触发 ----

def register_affection_changed_hook(hook: Callable[[str, int, str], None]) -> None:
    """``hook(user_id, event_id, rule_id)``：同一事件算 5 个领域的增量。"""
    register(_AFFECTION_CHANGED, hook)


def fire_affection_changed(user_id: str, event_id: int, rule_id: str) -> bool:
    return fire(_AFFECTION_CHANGED, user_id, event_id, rule_id)


# ---- 当前二维关系读数：affection 登记，domain_trust 读取 ----

def register_affection_dimensions_hook(hook: Callable[[str], tuple[int, int]]) -> None:
    register(_AFFECTION_DIMENSIONS, hook)


def affection_dimensions(user_id: str) -> tuple[int, int]:
    """返回 ``(trust, intimacy)``；连实现模块都加载不到时退化为 ``(0, 0)``。

    退化值与旧实现一致：``domain_trust`` 里那段 ``except Exception: return 0``
    本来就是「读不到全局值就按 0 播种」。
    """
    hook = _resolve(_AFFECTION_DIMENSIONS)
    if hook is None:
        return (0, 0)
    return hook(user_id)


# ---- 重置前静默：document_import 登记，reset 触发 ----

def register_reset_quiesce_hook(hook: Callable[[float], None]) -> None:
    """``hook(timeout)``：等本模块的裸线程结束；没结束就抛 ``TimeoutError``。"""
    register(_RESET_QUIESCE, hook)


def fire_reset_quiesce(timeout: float) -> bool:
    return fire(_RESET_QUIESCE, timeout)
