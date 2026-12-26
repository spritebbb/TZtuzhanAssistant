# -*- coding: utf-8 -*-
"""记忆管理路由聚合器（Phase 2 Slice 2.1）。

拆分前的 ``memory_admin.py`` 一个文件背 35 条路由、482 行，混了三层职责：
事实记忆本体（facts/冲突/呈现策略/置顶）、她的侧写（心事/互动偏好/her-profile）、
用户主权面（偏好教学/审美房间/学习候选/兴趣源/统计/领域信任/关系气质）。
Slice 2.1 把它按「改的是谁的数据」拆成两个子路由：

- :mod:`backend.api.memory_facts` —— 事实记忆本体 + 未完成心事（8 条）
- :mod:`backend.api.user_prefs`  —— 用户说了算的一切（27 条）

本模块现在只做三件事，不再有路由实现：

1. 以**同一前缀、同一 tags**聚合两个子路由，出口仍是 ``memory_admin.router``，
   ``app.py`` 的 ``include_router(memory_admin.router)`` 与
   ``tests`` 里的 ``from backend.api.memory_admin import router`` 都不用改；
2. 35 条 URL 路径与响应字段保持 100% 不变（子路由挂载不做任何 path 改写）；
3. re-export 既有测试会碰的符号（``active_user_id`` / ``router``），
   其中 ``active_user_id`` 同时是两个子路由的取用户入口——测试用
   ``patch.object(memory_admin, "active_user_id", ...)`` 打桩整片记忆面，
   这个符号必须继续存在于本模块，否则 ``patch.object`` 直接抛 AttributeError。
"""
from __future__ import annotations

from fastapi import APIRouter

from ..core.persona_profiles import active_user_id  # noqa: F401  re-export：子路由与测试共用的取用户入口
from . import memory_facts, user_prefs

# 无前缀、无 tags：两个子路由各自带 prefix="/api/memory" 与 tags=["memory"]，
# 这里再套一层会产生 /api/memory/api/memory/... 的双前缀。
router = APIRouter()
router.include_router(memory_facts.router)
router.include_router(user_prefs.router)

__all__ = ["router", "active_user_id", "memory_facts", "user_prefs"]
