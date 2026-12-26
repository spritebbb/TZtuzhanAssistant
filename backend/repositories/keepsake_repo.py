# -*- coding: utf-8 -*-
"""L1 珍藏域仓储：日记、作品、审美偏好、未来信、关系快照/双视角/版本。

负责的表（Phase 1 Slice 1.3a）：

- ``diary`` / ``research_reports``：「观察人类」的私人日记与阶段研究报告；
- ``artifacts`` / ``artifact_placements``：她留下或收到的作品，以及作品在空间
  里的摆放（``artifacts`` 同时承载 M8 的梦境 / 平行可能：``artifact_type``
  为 ``dream_fragment`` / ``parallel_possibility``，``source_type='fiction'``）；
- ``aesthetic_preferences``：审美偏好（颜色/风格/母题/版式）；
- ``future_letters``：写给未来的信；
- ``relationship_snapshots`` / ``dual_perspectives`` / ``relationship_versions``：
  关系快照、双视角记录与版本对照。

关于「possibilities」：**它不是一张表**。``core/possibilities.py`` 的实现说明
写着「都复用 artifacts 表（不升 schema）」，梦境与平行可能只是
``artifacts.artifact_type`` 的两个取值，所以这里只登记 ``artifacts``——
凭空登记一张不存在的表会让重置流程撞上 ``no such table``，把整段重置回滚掉。

职责边界：日记/研究报告该写什么、快照怎么汇编、审美偏好怎么演化都在 core
（``diary`` / ``possibilities`` / ``aesthetic_preferences`` /
``relationship_snapshots`` / ``dual_perspectives`` / ``relationship_versions``）。
本仓储只做表 ↔ SQL 的翻译。

层约束（硬性）：只允许标准库、``backend.foundation.*``、``backend.storage.db_gateway``。
"""
from __future__ import annotations

from datetime import datetime

from backend.foundation.reset_registry import SCOPE_PER_USER, TableSpec, reset_registry
from backend.storage.db_gateway import DatabaseGateway, gateway

__all__ = ["KeepsakeRepo", "keepsake_repo", "KEEPSAKE_TABLES"]

_OWNER = "keepsake"

#: 本仓储负责的表。bundle_category 与 E03 关系包对齐：日记/信件/快照/版本属
#: 生活叙事（life），作品与摆件属活动产物（activities），审美偏好属记忆（memory）。
KEEPSAKE_TABLES: tuple[TableSpec, ...] = (
    TableSpec(name="diary", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="life", owner=_OWNER),
    TableSpec(name="research_reports", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="life", owner=_OWNER),
    TableSpec(name="artifacts", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="activities", owner=_OWNER),
    TableSpec(name="artifact_placements", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="activities", owner=_OWNER),
    TableSpec(name="aesthetic_preferences", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="memory", owner=_OWNER),
    TableSpec(name="future_letters", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="life", owner=_OWNER),
    TableSpec(name="relationship_snapshots", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="life", owner=_OWNER),
    TableSpec(name="dual_perspectives", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="life", owner=_OWNER),
    TableSpec(name="relationship_versions", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="life", owner=_OWNER),
)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class KeepsakeRepo:
    """珍藏域的表级读写（本切片迁入日记与阶段研究报告）。"""

    def __init__(self, gw: DatabaseGateway | None = None) -> None:
        self._gateway = gw if gw is not None else gateway

    @property
    def gateway(self) -> DatabaseGateway:
        return self._gateway

    # ================= diary =================

    def save_diary(self, user_id: str, day: str, content: str,
                   mood: str = "") -> int | None:
        """幂等写入某天日记；已存在不覆盖，返回现有/新增 id。"""
        clean = content.strip()
        if not clean:
            return None
        with self._gateway.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO diary (user_id, date, content, mood, ts) "
                "VALUES (?, ?, ?, ?, ?)",
                (user_id, day, clean[:1200], mood.strip()[:24], _now()),
            )
            row = conn.execute(
                "SELECT id FROM diary WHERE user_id = ? AND date = ?", (user_id, day)
            ).fetchone()
        return int(row["id"]) if row is not None else None

    def get_diary(self, user_id: str, day: str) -> dict | None:
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT id, date, content, mood, ts FROM diary WHERE user_id = ? AND date = ?",
                (user_id, day),
            ).fetchone()
        return dict(row) if row is not None else None

    def list_diaries(self, user_id: str, limit: int = 60) -> list[dict]:
        """按日期倒序列出日记（limit 夹在 1..365，防止前端传 0/巨大值）。"""
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT id, date, content, mood, ts FROM diary WHERE user_id = ? "
                "ORDER BY date DESC LIMIT ?",
                (user_id, max(1, min(365, int(limit)))),
            ).fetchall()
        return [dict(row) for row in rows]

    # ================= research_reports =================

    def save_research_report(self, user_id: str, period: str, title: str,
                             content: str) -> int | None:
        """幂等写入某周期的阶段研究报告（同 user+period 只留一份）。"""
        clean = content.strip()
        if not clean:
            return None
        clipped_period = period[:32]
        with self._gateway.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO research_reports (user_id, period, title, content, ts) "
                "VALUES (?, ?, ?, ?, ?)",
                (user_id, clipped_period,
                 title.strip()[:80] or "观察人类：阶段记录", clean[:2400], _now()),
            )
            row = conn.execute(
                "SELECT id FROM research_reports WHERE user_id = ? AND period = ?",
                (user_id, clipped_period),
            ).fetchone()
        return int(row["id"]) if row is not None else None

    def list_research_reports(self, user_id: str, limit: int = 24) -> list[dict]:
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT id, period, title, content, ts FROM research_reports "
                "WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                (user_id, max(1, min(100, int(limit)))),
            ).fetchall()
        return [dict(row) for row in rows]


# 模块级单例：与 userdb 共享全局网关。
keepsake_repo = KeepsakeRepo()

reset_registry.register_many(KEEPSAKE_TABLES)
