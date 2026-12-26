# -*- coding: utf-8 -*-
"""L1 活动域仓储：共同活动（共读/专注/共创/清单/观察）与其派生产物。

负责的表（Phase 1 Slice 1.3a）：

- ``activities`` / ``activity_notes``：活动主体与分段笔记；
- ``activity_viewpoints`` / ``activity_goals`` / ``goal_progress``：她的视角、
  活动目标与推进记录；
- ``activity_writings`` / ``writing_turns``：共创作品与逐回合稿；
- ``activity_lists`` / ``list_items``：共同清单与条目；
- ``reading_segments`` / ``reading_bookmarks``：共读进度与书签；
- ``observation_entries``：观察人类的观察记录；
- ``activity_draft_receipts``：草稿已交付回执（运行态，不进关系包）。

本切片范围：**只登记重置面**。活动域的 SQL 目前仍在 ``core/activities.py`` /
``colists.py`` / ``cowriting.py`` / ``goals.py`` / ``focus.py`` / ``reading_map.py``
/ ``observations.py`` 各自的方法体里（它们含大量跨表状态机，整体搬迁是后续
切片的事），所以这里没有业务方法——但表已经进了 ``reset_registry``，
「重置留残渣」这条老问题在这一域先结构性解决。

后续把活动 SQL 搬进来时只需加方法，不用再动重置清单。

层约束（硬性）：只允许标准库、``backend.foundation.*``、``backend.storage.db_gateway``。
"""
from __future__ import annotations

from backend.foundation.reset_registry import SCOPE_PER_USER, TableSpec, reset_registry
from backend.storage.db_gateway import DatabaseGateway, gateway

__all__ = ["ActivityRepo", "activity_repo", "ACTIVITY_TABLES"]

_OWNER = "activity"

#: 本仓储负责的表。除 ``activity_draft_receipts``（运行态回执）外都进关系包的
#: activities 类别——换机恢复后活动进度与产物应当照旧可读。
ACTIVITY_TABLES: tuple[TableSpec, ...] = (
    TableSpec(name="activities", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="activities", owner=_OWNER),
    TableSpec(name="activity_notes", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="activities", owner=_OWNER),
    TableSpec(name="activity_viewpoints", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="activities", owner=_OWNER),
    TableSpec(name="activity_goals", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="activities", owner=_OWNER),
    TableSpec(name="goal_progress", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="activities", owner=_OWNER),
    TableSpec(name="activity_writings", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="activities", owner=_OWNER),
    TableSpec(name="writing_turns", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="activities", owner=_OWNER),
    TableSpec(name="activity_lists", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="activities", owner=_OWNER),
    TableSpec(name="list_items", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="activities", owner=_OWNER),
    TableSpec(name="reading_segments", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="activities", owner=_OWNER),
    TableSpec(name="reading_bookmarks", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="activities", owner=_OWNER),
    TableSpec(name="observation_entries", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="activities", owner=_OWNER),
    # 草稿回执是运行态（防重复交付），可再生产，不进关系包但要随重置清空。
    TableSpec(name="activity_draft_receipts", scope=SCOPE_PER_USER,
              user_id_column="user_id", bundle_category="", owner=_OWNER),
)


class ActivityRepo:
    """活动域的表级读写（本切片仅提供网关绑定与重置登记）。"""

    def __init__(self, gw: DatabaseGateway | None = None) -> None:
        self._gateway = gw if gw is not None else gateway

    @property
    def gateway(self) -> DatabaseGateway:
        return self._gateway


# 模块级单例：与 userdb 共享全局网关。
activity_repo = ActivityRepo()

reset_registry.register_many(ACTIVITY_TABLES)
