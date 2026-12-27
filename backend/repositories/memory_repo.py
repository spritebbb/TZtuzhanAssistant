# -*- coding: utf-8 -*-
"""L1 记忆域仓储：事实/长期记忆/分层 policy/视角注释/初历/画像/偏好/学习候选…

职责边界（Phase 1 Slice 1.2）：

- 只做表 ↔ SQL 的翻译。分层阈值、滞回、来源校验、候选状态机这些**业务规则**
  留在 core（``memory_salience`` / ``user_preferences`` / ``learning_pipeline``），
  仓储只提供「一条 SQL 一个方法」的原子操作。
- ``short_retention_days`` 是纯字符串分类（无 IO、无上层依赖），放在这里是因为
  ``policy_expired_ids``（自动期限判定）要用它；core 侧同名函数直接委托过来，
  保证「露出保留期」与「真删判定」用的是同一份实现、不会漂移。
- ``policy_expired_ids`` 从 ``memory_salience`` 搬到这里，是为了切断
  ``userdb → memory_salience`` 的导入环（``memory_salience`` 反过来要用 userdb
  的连接）。现在两侧都只依赖本仓储。

层约束（硬性）：只允许标准库、``backend.foundation.*``、``backend.storage.db_gateway``。
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from typing import Callable

from backend.foundation.reset_registry import SCOPE_PER_USER, TableSpec, reset_registry
from backend.foundation.text import bigrams as _bigrams
from backend.storage.db_gateway import DatabaseGateway, gateway

__all__ = ["MemoryRepo", "memory_repo", "MEMORY_TABLES", "short_retention_days"]

_OWNER = "memory"

#: facts.surface_policy 的合法取值（超范围一律回落 normal，不写脏值）。
_SURFACE_POLICIES = frozenset({"normal", "do_not_proactively_surface", "never_surface"})

#: L1 不能 import backend.core.log（分层硬约束）；落库异常用 stdlib logging 留痕。
_log = logging.getLogger(__name__)

#: 本仓储负责的表。bundle_category 与 E03 关系包类别一一对应
#: （记忆域 → memory，她的话 → life）。
MEMORY_TABLES: tuple[TableSpec, ...] = (
    TableSpec(name="long_memory", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="memory", owner=_OWNER),
    TableSpec(name="facts", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="memory", owner=_OWNER),
    TableSpec(name="triples", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="memory", owner=_OWNER),
    TableSpec(name="memory_policy", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="memory", owner=_OWNER),
    TableSpec(name="memory_annotations", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="memory", owner=_OWNER),
    # G01 初历标记：与 policy/annotations 同属记忆域，同样进 LC-1 记忆类别导出
    TableSpec(name="first_occurrences", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="memory", owner=_OWNER),
    TableSpec(name="user_profile", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="memory", owner=_OWNER),
    TableSpec(name="profile_evolution_log", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="memory", owner=_OWNER),
    TableSpec(name="user_terms", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="memory", owner=_OWNER),
    TableSpec(name="user_style_map", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="memory", owner=_OWNER),
    TableSpec(name="user_preferences", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="memory", owner=_OWNER),
    TableSpec(name="learning_candidates", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="memory", owner=_OWNER),
    TableSpec(name="her_statements", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="life", owner=_OWNER),
    TableSpec(name="manager_memories", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="memory", owner=_OWNER),
)

# facts LEFT JOIN memory_policy 的公共列（两处消费方共用同一投影，避免漂移）
_FACT_POLICY_COLUMNS = (
    "f.id, f.content, f.pinned, f.expires_at, f.status, f.surface_policy, "
    "f.confidence, f.verified_at, p.tier, p.legacy, p.first_observed_at"
)

_TEMPORARY_RE = re.compile(r"今天|今晚|此刻|临时")
_CURRENT_STATE_RE = re.compile(r"最近|当前|这周|正在|这几天")


def short_retention_days(content: str) -> int:
    """确定性保留期分类：临时事件一天、当前状态七天、其余短期三十天。"""
    if _TEMPORARY_RE.search(content or ""):
        return 1
    if _CURRENT_STATE_RE.search(content or ""):
        return 7
    return 30


class MemoryRepo:
    """记忆域的表级读写。"""

    #: 到期开关判定（L2 注入，默认关闭）：``userdb`` 门面在 import 时挂上
    #: ``backend.core.features.memory_expiry_gate``。挂成**类属性**而不是实例
    #: 属性，是为了让隔离网关自建的仓储实例（测试里的 ``UserDB()``）也拿到
    #: 同一份判定——否则「隔离实例不做到期过滤」就成了两套召回口径。
    expiry_gate: Callable[[], bool] | None = None

    def __init__(self, gw: DatabaseGateway | None = None) -> None:
        self._gateway = gw if gw is not None else gateway

    @property
    def gateway(self) -> DatabaseGateway:
        return self._gateway

    # ================= facts =================

    def get_fact(self, user_id: str, fact_id: int, *,
                 active_only: bool = False) -> dict | None:
        sql = "SELECT * FROM facts WHERE user_id = ? AND id = ?"
        if active_only:
            sql += " AND status = 'active'"
        with self._gateway.read() as conn:
            row = conn.execute(sql, (user_id, int(fact_id))).fetchone()
        return dict(row) if row is not None else None

    def fact_exists(self, user_id: str, fact_id: int) -> bool:
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT 1 FROM facts WHERE user_id = ? AND id = ?",
                (user_id, int(fact_id)),
            ).fetchone()
        return row is not None

    def fact_pinned(self, user_id: str, fact_id: int) -> bool:
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT pinned FROM facts WHERE user_id = ? AND id = ?",
                (user_id, int(fact_id)),
            ).fetchone()
        return bool(row and row["pinned"])

    def fact_anchor_row(self, user_id: str, fact_id: int) -> dict | None:
        """锚点判定要的两列：来源消息 id 列表 + 事实落库时刻。"""
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT source_message_ids, ts FROM facts WHERE user_id = ? AND id = ?",
                (user_id, int(fact_id)),
            ).fetchone()
        return dict(row) if row is not None else None

    def facts_with_policy(self, user_id: str, fact_ids: list[int] | None = None, *,
                          eligible_only: bool = False) -> list[dict]:
        """facts ⋈ policy 的展示/到期候选投影（含 tier/legacy/first_observed_at）。

        ``fact_ids`` 给定时只查这批 id；``eligible_only=True`` 时只留
        「active + 未 pinned + 非 never_surface」——即可参与召回/到期提醒的行。
        """
        sql = (
            f"SELECT {_FACT_POLICY_COLUMNS} FROM facts f LEFT JOIN memory_policy p "
            f"ON p.user_id = f.user_id AND p.fact_id = f.id WHERE f.user_id = ?"
        )
        params: list = [user_id]
        if fact_ids is not None:
            clean = sorted({int(value) for value in fact_ids})
            if not clean:
                return []
            sql += f" AND f.id IN ({','.join('?' for _ in clean)})"
            params.extend(clean)
        if eligible_only:
            sql += (" AND f.status = 'active' AND f.pinned = 0 "
                    "AND f.surface_policy != 'never_surface'")
        with self._gateway.read() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    # ================= memory_policy（G01 分层） =================

    def get_policy(self, user_id: str, fact_id: int) -> dict | None:
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT * FROM memory_policy WHERE user_id = ? AND fact_id = ?",
                (user_id, int(fact_id)),
            ).fetchone()
        return dict(row) if row is not None else None

    def policy_exists(self, user_id: str, fact_id: int) -> bool:
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT 1 FROM memory_policy WHERE user_id = ? AND fact_id = ?",
                (user_id, int(fact_id)),
            ).fetchone()
        return row is not None

    def policy_source_message_ids(self, user_id: str, fact_id: int) -> str | None:
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT source_message_ids FROM memory_policy "
                "WHERE user_id = ? AND fact_id = ?",
                (user_id, int(fact_id)),
            ).fetchone()
        return str(row["source_message_ids"]) if row is not None else None

    def upsert_policy(self, user_id: str, fact_id: int, *, tier: str, score: int,
                      score_version: int, explicit_importance: bool,
                      relationship_anchor: bool, distinct_days: int,
                      first_event: bool, legacy: bool, review_at: str | None,
                      updated_at: str) -> dict:
        """一条事实一条 policy；重复调用更新评分与 tier（首次 first_seen 保留）。"""
        with self._gateway.transaction() as conn:
            conn.execute(
                "INSERT INTO memory_policy (user_id, fact_id, tier, score, score_version, "
                "explicit_importance, relationship_anchor, distinct_days, first_event, "
                "legacy, review_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(user_id, fact_id) DO UPDATE SET tier=excluded.tier, "
                "score=excluded.score, score_version=excluded.score_version, "
                "explicit_importance=excluded.explicit_importance, "
                "relationship_anchor=excluded.relationship_anchor, "
                "distinct_days=excluded.distinct_days, first_event=excluded.first_event, "
                "legacy=excluded.legacy, review_at=excluded.review_at, "
                "updated_at=excluded.updated_at",
                (user_id, int(fact_id), tier, int(score), int(score_version),
                 1 if explicit_importance else 0, 1 if relationship_anchor else 0,
                 int(distinct_days), 1 if first_event else 0, 1 if legacy else 0,
                 review_at, updated_at),
            )
            row = conn.execute(
                "SELECT * FROM memory_policy WHERE user_id = ? AND fact_id = ?",
                (user_id, int(fact_id)),
            ).fetchone()
        return dict(row) if row is not None else {}

    def update_policy_observation(self, user_id: str, fact_id: int, *,
                                  source_message_ids: str, first_observed_at: str,
                                  review_at: str) -> int:
        """只写观察引用与复核时间（不碰 score/tier）。"""
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "UPDATE memory_policy SET source_message_ids = ?, "
                "first_observed_at = ?, review_at = ? WHERE user_id = ? AND fact_id = ?",
                (source_message_ids, first_observed_at, review_at, user_id, int(fact_id)),
            )
        return int(cur.rowcount or 0)

    def policy_fact_ids_in_window(self, user_id: str, window_start: str,
                                  window_end: str) -> list[int]:
        """事件邻近窗口内、尚未吃到锚点加成的 active 非 pinned 事实 id。"""
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT p.fact_id FROM memory_policy p JOIN facts f "
                "ON f.user_id = p.user_id AND f.id = p.fact_id "
                "WHERE p.user_id = ? AND f.status = 'active' AND f.pinned = 0 "
                "AND p.relationship_anchor = 0 AND f.ts BETWEEN ? AND ?",
                (user_id, window_start, window_end),
            ).fetchall()
        return [int(row["fact_id"]) for row in rows]

    def tier_distribution(self, user_id: str) -> dict:
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT tier, COUNT(*) AS n FROM memory_policy "
                "WHERE user_id = ? GROUP BY tier",
                (user_id,),
            ).fetchall()
        return {str(row["tier"]): int(row["n"]) for row in rows}

    def policy_expired_ids(self, user_id: str, *, now: datetime | None = None,
                           fact_id: int | None = None) -> set[int]:
        """policy 自动期限到期的事实 id（facts.expires_at 始终优先，这里只看空期限）。

        无观察起点的旧 policy、legacy、long、pinned 都不受影响；期限由
        ``short_retention_days(f.content)`` 决定，与展示层同一份实现。
        """
        moment = now or datetime.now()
        local_now = moment.astimezone().replace(tzinfo=None) if moment.tzinfo else moment
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT f.id, f.content, p.first_observed_at FROM facts f "
                "JOIN memory_policy p ON p.user_id = f.user_id AND p.fact_id = f.id "
                "WHERE f.user_id = ? AND f.status = 'active' AND f.pinned = 0 "
                "AND f.expires_at IS NULL "
                "AND p.tier = 'short' AND p.legacy = 0 "
                "AND p.first_observed_at IS NOT NULL"
                + (" AND f.id = ?" if fact_id is not None else ""),
                (user_id, fact_id) if fact_id is not None else (user_id,),
            ).fetchall()
        expired: set[int] = set()
        for row in rows:
            try:
                start = datetime.fromisoformat(str(row["first_observed_at"]))
                if start.tzinfo is not None:
                    start = start.astimezone().replace(tzinfo=None)
                if start + timedelta(days=short_retention_days(row["content"])) <= local_now:
                    expired.add(int(row["id"]))
            except (ValueError, TypeError):
                continue  # 解释不了旧时间时保守保留，绝不批量误删
        return expired

    # ================= 源删除级联 =================

    def forget_fact(self, user_id: str, fact_id: int) -> dict[str, int]:
        """按事实删 policy 与注释，返回各表删除行数。"""
        removed = {"policy": 0, "annotations": 0}
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM memory_policy WHERE user_id = ? AND fact_id = ?",
                (user_id, int(fact_id)),
            )
            removed["policy"] = int(cur.rowcount or 0)
            cur = conn.execute(
                "DELETE FROM memory_annotations WHERE user_id = ? AND fact_id = ?",
                (user_id, int(fact_id)),
            )
            removed["annotations"] = int(cur.rowcount or 0)
        return removed

    def forget_source_event(self, user_id: str, source_event_id: int) -> dict[str, int]:
        """按关系事件删注释与初历标记（源删则派生标记一起消失）。"""
        removed = {"annotations": 0, "first_occurrences": 0}
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM memory_annotations WHERE user_id = ? AND source_event_id = ?",
                (user_id, int(source_event_id)),
            )
            removed["annotations"] = int(cur.rowcount or 0)
            cur = conn.execute(
                "DELETE FROM first_occurrences WHERE user_id = ? AND source_event_id = ?",
                (user_id, int(source_event_id)),
            )
            removed["first_occurrences"] = int(cur.rowcount or 0)
        return removed

    # ================= memory_annotations（她的视角侧表） =================

    def replace_teaching_annotation(self, user_id: str, fact_id: int, *,
                                    viewpoint: str, source_event_id: int | None,
                                    created_at: str) -> int:
        """保留最近一条 user_teaching 注释（确认动作不堆积），返回新行 id。"""
        with self._gateway.transaction() as conn:
            conn.execute(
                "DELETE FROM memory_annotations WHERE user_id = ? AND fact_id = ? "
                "AND role = 'assistant' AND origin = 'user_teaching'",
                (user_id, int(fact_id)),
            )
            cur = conn.execute(
                "INSERT INTO memory_annotations "
                "(user_id, fact_id, role, emotion, viewpoint, origin, confidence, "
                " source_event_id, created_at) "
                "VALUES (?, ?, 'assistant', '', ?, 'user_teaching', 1.0, ?, ?)",
                (user_id, int(fact_id), viewpoint, source_event_id, created_at),
            )
        return int(cur.lastrowid)

    def add_annotation(self, user_id: str, fact_id: int, *, emotion: str,
                       viewpoint: str, origin: str, confidence: float,
                       source_event_id: int | None, created_at: str) -> int:
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO memory_annotations "
                "(user_id, fact_id, role, emotion, viewpoint, origin, confidence, "
                " source_event_id, created_at) "
                "VALUES (?, ?, 'assistant', ?, ?, ?, ?, ?, ?)",
                (user_id, int(fact_id), emotion, viewpoint, origin, float(confidence),
                 source_event_id, created_at),
            )
        return int(cur.lastrowid)

    def annotations_for(self, user_id: str, fact_id: int, limit: int = 5) -> list[dict]:
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT * FROM memory_annotations WHERE user_id = ? AND fact_id = ? "
                "ORDER BY id DESC LIMIT ?",
                (user_id, int(fact_id), max(1, int(limit))),
            ).fetchall()
        return [dict(row) for row in rows]

    def teaching_fact_ids(self, user_id: str, fact_ids: list[int]) -> set[int]:
        """这批事实里哪些有「用户亲手确认过」的注释。"""
        clean = sorted({int(value) for value in fact_ids})
        if not clean:
            return set()
        placeholders = ",".join("?" for _ in clean)
        with self._gateway.read() as conn:
            rows = conn.execute(
                f"SELECT DISTINCT fact_id FROM memory_annotations "
                f"WHERE user_id = ? AND role = 'assistant' AND origin = 'user_teaching' "
                f"AND fact_id IN ({placeholders})",
                (user_id, *clean),
            ).fetchall()
        return {int(row["fact_id"]) for row in rows}

    # ================= first_occurrences（初历） =================

    def mark_first_occurrence(self, user_id: str, event_type: str, topic_key: str,
                              source_event_id: int | None, created_at: str) -> bool:
        """唯一 (user, event_type, topic_key)：第一次 True，重复 False。"""
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO first_occurrences "
                "(user_id, event_type, topic_key, source_event_id, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (user_id, event_type, topic_key, source_event_id, created_at),
            )
            return int(cur.rowcount or 0) == 1

    def is_first_occurrence(self, user_id: str, event_type: str, topic_key: str) -> bool:
        """尚无记录 → True（这次就是初历）。"""
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT 1 FROM first_occurrences "
                "WHERE user_id = ? AND event_type = ? AND topic_key = ?",
                (user_id, event_type, topic_key),
            ).fetchone()
        return row is None

    # ================= user_preferences（P2-02） =================

    def find_preference(self, user_id: str, category: str, value_json: str,
                        origin: str) -> dict | None:
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT id, status FROM user_preferences WHERE user_id = ? AND category = ? "
                "AND value_json = ? AND origin = ? ORDER BY id DESC LIMIT 1",
                (user_id, category, value_json, origin),
            ).fetchone()
        return dict(row) if row is not None else None

    def revive_preference(self, pref_id: int, *, status: str, confidence: float,
                          updated_at: str) -> int:
        """撤销后重新教学：复活原行（清 revoked_at，版本 +1）。"""
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "UPDATE user_preferences SET status = ?, confidence = ?, updated_at = ?, "
                "revoked_at = NULL, version = version + 1 WHERE id = ?",
                (status, float(confidence), updated_at, int(pref_id)),
            )
        return int(cur.rowcount or 0)

    def insert_preference(self, user_id: str, category: str, value_json: str,
                          origin: str, source_message_id: int | None,
                          confidence: float, status: str, created_at: str,
                          updated_at: str) -> int:
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO user_preferences (user_id, category, value_json, origin, "
                "source_message_id, confidence, status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (user_id, category, value_json, origin, source_message_id,
                 float(confidence), status, created_at, updated_at),
            )
        return int(cur.lastrowid)

    def get_preference(self, pref_id: int) -> dict | None:
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT * FROM user_preferences WHERE id = ?", (int(pref_id),)
            ).fetchone()
        return dict(row) if row is not None else None

    def preference_category(self, pref_id: int) -> str | None:
        row = self.get_preference(pref_id)
        return str(row["category"]) if row is not None else None

    def preference_version(self, pref_id: int, user_id: str, *,
                           active_only: bool = True) -> dict | None:
        """取一行做 CAS 判定：返回 id/status/version（供上层比较并给出业务错误）。"""
        sql = "SELECT id, status, version FROM user_preferences WHERE id = ? AND user_id = ?"
        if active_only:
            sql += " AND status != 'revoked'"
        with self._gateway.read() as conn:
            row = conn.execute(sql, (int(pref_id), user_id)).fetchone()
        return dict(row) if row is not None else None

    def set_preference_status(self, pref_id: int, status: str, *, updated_at: str,
                              confidence: float | None = None,
                              revoked_at: str | None = None,
                              bump_version: bool = True) -> int:
        assignments = ["status = ?", "updated_at = ?"]
        params: list = [status, updated_at]
        if confidence is not None:
            assignments.append("confidence = ?")
            params.append(float(confidence))
        if revoked_at is not None:
            assignments.append("revoked_at = ?")
            params.append(revoked_at)
        if bump_version:
            assignments.append("version = version + 1")
        params.append(int(pref_id))
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                f"UPDATE user_preferences SET {', '.join(assignments)} WHERE id = ?",
                params,
            )
        return int(cur.rowcount or 0)

    def update_preference_value(self, pref_id: int, value_json: str, *,
                                updated_at: str) -> int:
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "UPDATE user_preferences SET value_json = ?, updated_at = ?, "
                "version = version + 1 WHERE id = ?",
                (value_json, updated_at, int(pref_id)),
            )
        return int(cur.rowcount or 0)

    def decay_preference_confidence(self, user_id: str, category: str, *,
                                    updated_at: str, step: float = 0.3,
                                    floor: float = 0.1) -> int:
        """用户反馈「不喜欢这样」：只降唯一确认行的置信度（不删不改值）。"""
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "UPDATE user_preferences SET confidence = MAX(?, confidence - ?), "
                "updated_at = ? WHERE user_id = ? AND category = ? AND status = 'active' "
                "AND origin = 'user_teaching'",
                (float(floor), float(step), updated_at, user_id, category),
            )
        return int(cur.rowcount or 0)

    def list_active_preferences(self, user_id: str) -> list[dict]:
        """解析优先级更高者在前（origin DESC → updated_at DESC → id DESC）。"""
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT * FROM user_preferences WHERE user_id = ? AND status = 'active' "
                "ORDER BY origin DESC, updated_at DESC, id DESC",
                (user_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def find_legacy_address_preference(self, user_id: str) -> int | None:
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT id FROM user_preferences WHERE user_id = ? AND category = 'address' "
                "AND origin = 'legacy' LIMIT 1",
                (user_id,),
            ).fetchone()
        return int(row["id"]) if row is not None else None

    def find_active_comfort_preference(self, user_id: str, value_json: str) -> int | None:
        """撤销表达偏好时反查落点：同值的 comfort/user_teaching 活跃行。"""
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT id FROM user_preferences "
                "WHERE user_id = ? AND category = 'comfort' AND origin = 'user_teaching' "
                "AND value_json = ? AND status = 'active' ORDER BY id DESC LIMIT 1",
                (user_id, value_json),
            ).fetchone()
        return int(row["id"]) if row is not None else None

    def list_preferences(self, user_id: str, *, include_revoked: bool = False) -> list[dict]:
        sql = "SELECT * FROM user_preferences WHERE user_id = ?"
        if not include_revoked:
            sql += " AND status != 'revoked'"
        sql += " ORDER BY category, id"
        with self._gateway.read() as conn:
            rows = conn.execute(sql, (user_id,)).fetchall()
        return [dict(row) for row in rows]

    # ================= learning_candidates（§17.2） =================

    def find_live_candidate(self, user_id: str, value_key: str) -> dict | None:
        """同键的活行（candidate / active）——去重幂等的判定依据。"""
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT id, status FROM learning_candidates WHERE user_id = ? "
                "AND value_key = ? AND status IN ('candidate', 'active') "
                "ORDER BY id DESC LIMIT 1",
                (user_id, value_key),
            ).fetchone()
        return dict(row) if row is not None else None

    def drop_historical_candidates(self, user_id: str, value_key: str) -> int:
        """重提时清掉 revoked/expired 历史行（同键只留一条活行）。"""
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM learning_candidates WHERE user_id = ? AND value_key = ? "
                "AND status IN ('revoked', 'expired')",
                (user_id, value_key),
            )
        return int(cur.rowcount or 0)

    def insert_candidate(self, user_id: str, candidate_type: str, value_json: str,
                         value_key: str, source_message_id: int | None,
                         confidence: float, created_at: str, expires_at: str,
                         rule_version: int = 1) -> int:
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO learning_candidates (user_id, type, value_json, value_key, "
                "source_message_id, confidence, status, created_at, expires_at, rule_version) "
                "VALUES (?, ?, ?, ?, ?, ?, 'candidate', ?, ?, ?)",
                (user_id, candidate_type, value_json, value_key, source_message_id,
                 float(confidence), created_at, expires_at, int(rule_version)),
            )
        return int(cur.lastrowid)

    def get_candidate(self, candidate_id: int, user_id: str) -> dict | None:
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT * FROM learning_candidates WHERE id = ? AND user_id = ?",
                (int(candidate_id), user_id),
            ).fetchone()
        return dict(row) if row is not None else None

    def set_candidate_status(self, candidate_id: int, status: str, *,
                             reviewed_at: str | None = None) -> int:
        sql = "UPDATE learning_candidates SET status = ?"
        params: list = [status]
        if reviewed_at is not None:
            sql += ", reviewed_at = ?"
            params.append(reviewed_at)
        sql += " WHERE id = ?"
        params.append(int(candidate_id))
        with self._gateway.transaction() as conn:
            cur = conn.execute(sql, params)
        return int(cur.rowcount or 0)

    def expire_stale_candidates(self, now: str, user_id: str | None = None) -> int:
        sql = ("UPDATE learning_candidates SET status = 'expired' "
               "WHERE status = 'candidate' AND expires_at < ?")
        params: list = [now]
        if user_id:
            sql += " AND user_id = ?"
            params.append(user_id)
        with self._gateway.transaction() as conn:
            cur = conn.execute(sql, params)
        return int(cur.rowcount or 0)

    def list_candidates(self, user_id: str, *, include_revoked: bool = False,
                        limit: int = 50) -> list[dict]:
        sql = "SELECT * FROM learning_candidates WHERE user_id = ?"
        if not include_revoked:
            sql += " AND status != 'revoked'"
        sql += " ORDER BY id DESC LIMIT ?"
        with self._gateway.read() as conn:
            rows = conn.execute(sql, (user_id, max(1, int(limit)))).fetchall()
        return [dict(row) for row in rows]

    # ================= user_terms（词汇表） =================

    def find_term_id(self, user_id: str, term: str) -> int | None:
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT id FROM user_terms WHERE user_id = ? AND term = ?",
                (user_id, term),
            ).fetchone()
        return int(row["id"]) if row is not None else None

    def touch_term(self, user_id: str, term: str, *, category: str = "catchphrase",
                   meaning: str = "", now: str | None = None) -> bool:
        """记录口头禅/黑话：已存在则次数 +1 并刷新 last_seen（返回是否新增）。"""
        clean = str(term or "").strip()[:20]
        if not clean:
            return False
        moment = now or datetime.now().isoformat(timespec="seconds")
        with self._gateway.transaction() as conn:
            row = conn.execute(
                "SELECT id FROM user_terms WHERE user_id = ? AND term = ?",
                (user_id, clean),
            ).fetchone()
            if row is not None:
                conn.execute(
                    "UPDATE user_terms SET count = count + 1, last_seen = ? WHERE id = ?",
                    (moment, int(row["id"])),
                )
                return False
            conn.execute(
                "INSERT INTO user_terms "
                "(user_id, term, category, meaning, count, first_seen, last_seen) "
                "VALUES (?, ?, ?, ?, 1, ?, ?)",
                (user_id, clean, category, meaning, moment, moment),
            )
            return True

    def delete_term(self, user_id: str, term_id: int) -> bool:
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM user_terms WHERE user_id = ? AND id = ?",
                (user_id, int(term_id)),
            )
        return bool(cur.rowcount)

    # ================= Phase 1 Slice 1.3a：从 userdb 迁入的存量读写 =================
    # 名字与签名保持与 ``db.<method>`` 完全一致；返回 Row 的仍返回 Row、返回
    # dict 的仍返回 dict，避免破坏既有调用点的取用方式。

    # ---- long_memory ----

    def add_long_memory(self, user_id: str, content: str, pinned: bool = False) -> int:
        """写入一条长期记忆；pinned=1 表示用户显式要求记住（不被容量清理截断）。"""
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO long_memory (user_id, content, ts, pinned) VALUES (?, ?, ?, ?)",
                (user_id, content, datetime.now().isoformat(timespec="seconds"),
                 1 if pinned else 0),
            )
        return int(cur.lastrowid)

    def prune_long_memory(self, user_id: str, keep: int = 800) -> list[int]:
        """超过上限时删最旧的记录，返回被删 id 列表（调用方据此清向量索引）。

        pinned=1 的永不删除、也不占 keep 配额——它是用户显式要求记住的东西。
        """
        with self._gateway.transaction() as conn:
            keep_rows = conn.execute(
                "SELECT id FROM long_memory WHERE user_id = ? AND pinned = 0 "
                "ORDER BY id DESC LIMIT ?",
                (user_id, max(0, int(keep))),
            ).fetchall()
            keep_ids = {int(row["id"]) for row in keep_rows}
            all_rows = conn.execute(
                "SELECT id FROM long_memory WHERE user_id = ? AND pinned = 0", (user_id,)
            ).fetchall()
            removed = [int(row["id"]) for row in all_rows if int(row["id"]) not in keep_ids]
            if removed:
                conn.executemany(
                    "DELETE FROM long_memory WHERE user_id = ? AND id = ?",
                    [(user_id, record_id) for record_id in removed],
                )
        return removed

    def search_long_memory(self, user_id: str, query: str, top_k: int) -> list[dict]:
        """关键词检索：按二元组重叠打分取 top_k。

        阈值口径：短查询（恰好 2 个二元组）要求 2 个命中，其余（1 个或整句）
        放宽到 1 个——口语措辞差异容忍，噪声由调用方重排过滤。
        """
        q_bigrams = _bigrams(query)
        if not q_bigrams:
            return []
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT id, content, ts FROM long_memory WHERE user_id = ? "
                "ORDER BY id DESC LIMIT 500",
                (user_id,),
            ).fetchall()
        min_overlap = 1 if len(q_bigrams) != 2 else 2
        scored: list[tuple[int, str]] = []
        for row in rows:
            overlap = len(q_bigrams & _bigrams(row["content"]))
            if overlap >= min_overlap:
                scored.append((overlap, str(row["content"])))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [{"content": content} for _, content in scored[: int(top_k)]]

    def search_long_memory_multi(self, user_id: str, queries: list[str],
                                 top_k: int) -> list[dict]:
        """多查询词合并检索：各自打分后按最高分汇总取 top_k（语义检索的落地方式）。"""
        scored: dict[int, tuple[int, str]] = {}
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT id, content, ts FROM long_memory WHERE user_id = ? "
                "ORDER BY id DESC LIMIT 500",
                (user_id,),
            ).fetchall()
        for query in queries:
            q_bigrams = _bigrams(query)
            if not q_bigrams:
                continue
            min_overlap = 1 if len(q_bigrams) != 2 else 2
            for row in rows:
                overlap = len(q_bigrams & _bigrams(row["content"]))
                record_id = int(row["id"])
                if overlap >= min_overlap and overlap > scored.get(record_id, (0, ""))[0]:
                    scored[record_id] = (overlap, str(row["content"]))
        ranked = sorted(scored.values(), key=lambda pair: pair[0], reverse=True)
        return [{"content": content} for _, content in ranked[: int(top_k)]]

    def recallable_long_memory_ids(self, user_id: str, record_ids: list[int]) -> set[int]:
        """lm 分区权威存在性闸门：返回 ids 中 long_memory 仍存在的子集。

        长记忆没有 status/expires 字段，存在即可召回（pinned 不影响召回权）。
        """
        clean_ids = sorted({int(value) for value in record_ids})
        if not clean_ids:
            return set()
        marks = ",".join("?" for _ in clean_ids)
        with self._gateway.read() as conn:
            rows = conn.execute(
                f"SELECT id FROM long_memory WHERE user_id = ? AND id IN ({marks})",
                (user_id, *clean_ids),
            ).fetchall()
        return {int(row["id"]) for row in rows}

    # ---- manager_memories（P0-1：fallback 管理记忆的权威副本） ----
    # Mem0 降级期的记忆原先只写 Chroma mem 分区，任何 rebuild 都会整库删除且
    # migrate 不重灌 → 永久丢失。现在 SQLite 是权威源，向量只做检索索引。

    def save_manager_memory(self, user_id: str, rid: int, content: str,
                            importance: float = 0.5,
                            created_at: str | None = None) -> bool:
        try:
            with self._gateway.transaction() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO manager_memories "
                    "(user_id, rid, content, importance, created_at) VALUES (?, ?, ?, ?, ?)",
                    (user_id, int(rid), content, float(importance),
                     created_at or datetime.now().isoformat(timespec="seconds")),
                )
        except Exception as exc:  # noqa: BLE001 - 落库失败不该打断调用链
            # L1 不能依赖 backend.core.log（分层硬约束），用 stdlib logging 留痕。
            _log.warning("管理记忆落库失败：%s rid=%s：%s", user_id, rid, exc)
            return False
        return True

    def list_manager_memory_rows(self, user_id: str) -> list:
        """按创建时间升序返回全部管理记忆（rid/content/importance/created_at）。"""
        with self._gateway.read() as conn:
            return conn.execute(
                "SELECT rid, content, importance, created_at FROM manager_memories "
                "WHERE user_id = ? ORDER BY created_at, rid",
                (user_id,),
            ).fetchall()

    def manager_memory_existing_rids(self, user_id: str, rids: list[int]) -> set[int]:
        """权威存在性闸门：返回 rids 中仍存在的子集（过滤向量孤儿）。"""
        clean = sorted({int(value) for value in rids})
        if not clean:
            return set()
        marks = ",".join("?" for _ in clean)
        with self._gateway.read() as conn:
            rows = conn.execute(
                f"SELECT rid FROM manager_memories WHERE user_id = ? AND rid IN ({marks})",
                (user_id, *clean),
            ).fetchall()
        return {int(row["rid"]) for row in rows}

    def delete_manager_memory(self, user_id: str, rids: list[int]) -> int:
        clean = sorted({int(value) for value in rids})
        if not clean:
            return 0
        marks = ",".join("?" for _ in clean)
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                f"DELETE FROM manager_memories WHERE user_id = ? AND rid IN ({marks})",
                (user_id, *clean),
            )
        return max(0, int(cur.rowcount or 0))

    def clear_manager_memories(self, user_id: str) -> int:
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM manager_memories WHERE user_id = ?", (user_id,)
            )
        return max(0, int(cur.rowcount or 0))

    def count_manager_memory_rows(self) -> int:
        """全部用户的管理记忆总数（migration 增量判定用）。"""
        with self._gateway.read() as conn:
            row = conn.execute("SELECT COUNT(*) AS c FROM manager_memories").fetchone()
        return int(row["c"])

    # ---- facts ----

    def add_fact(self, user_id: str, content: str, *,
                 source_type: str = "conversation_inference",
                 source_message_ids: str = "[]", confidence: float = 0.7,
                 verified_at: str | None = None, expires_at: str | None = None,
                 pinned: bool = False, surface_policy: str = "normal",
                 conflicts_with_fact_id: int | None = None) -> int | None:
        """存一条事实；与已有事实二元组重叠 ≥50% 视为重复则跳过（返回 None）。

        给了 ``conflicts_with_fact_id`` 时不走重叠去重（那正是「新旧冲突」的
        场景）：新行落成 ``pending_confirmation``，等用户二选一。
        """
        clean = content.strip()
        if not clean:
            return None
        q = _bigrams(clean)
        with self._gateway.transaction() as conn:
            rows = conn.execute(
                "SELECT id, content FROM facts WHERE user_id = ? AND status = 'active' "
                "ORDER BY id DESC LIMIT 200",
                (user_id,),
            ).fetchall()
            conflict_target = None
            if conflicts_with_fact_id is not None:
                conflict_target = next(
                    (row for row in rows if int(row["id"]) == int(conflicts_with_fact_id)),
                    None,
                )
            for row in rows:
                if str(row["content"]).strip() == clean:
                    return None
                if conflict_target is not None:
                    continue
                existing = _bigrams(row["content"])
                if q and existing:
                    if len(q & existing) / min(len(q), len(existing)) >= 0.5:
                        return None
            safe_confidence = max(0.0, min(1.0, float(confidence)))
            if surface_policy not in _SURFACE_POLICIES:
                surface_policy = "normal"
            status = "pending_confirmation" if conflict_target is not None else "active"
            cur = conn.execute(
                "INSERT INTO facts (user_id, content, ts, source_type, source_message_ids, "
                "confidence, verified_at, expires_at, pinned, surface_policy, status, "
                "conflicts_with_fact_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (user_id, clean, datetime.now().isoformat(timespec="seconds"),
                 source_type, source_message_ids, safe_confidence, verified_at,
                 expires_at, int(pinned), surface_policy, status,
                 int(conflict_target["id"]) if conflict_target is not None else None),
            )
        return int(cur.lastrowid)

    def search_facts(self, user_id: str, query: str, top_k: int) -> list[dict]:
        """按关键词（二元组）检索 active 事实，取 top_k。

        检索后必须再过 ``recallable_fact_ids``：SQLite 是权威源，已删/待确认/
        过期事实即使还在候选集里也不能被召回。
        """
        q_bigrams = _bigrams(query)
        if not q_bigrams:
            return []
        moment = datetime.now().isoformat(timespec="seconds")
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT id, content FROM facts WHERE user_id = ? AND status = 'active' "
                "AND surface_policy != 'never_surface' "
                "AND (expires_at IS NULL OR expires_at > ?) ORDER BY id DESC LIMIT 500",
                (user_id, moment),
            ).fetchall()
        min_overlap = 1 if len(q_bigrams) != 2 else 2
        allowed = self.recallable_fact_ids(user_id, [int(row["id"]) for row in rows])
        scored: list[tuple[int, str]] = []
        for row in rows:
            if int(row["id"]) not in allowed:
                continue
            overlap = len(q_bigrams & _bigrams(row["content"]))
            if overlap >= min_overlap:
                scored.append((overlap, str(row["content"])))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [{"content": content} for _, content in scored[: int(top_k)]]

    def fact_ids_by_content(self, user_id: str, contents: list[str]) -> dict[str, int]:
        """按正文反查 active 事实 id（只给本轮实际引用的事实附生命周期元数据）。

        正文统一 strip 归一化：检索/向量返回的文本若与库中正文存在前后空白
        差异，反查仍能命中（同 user 下正文已由 add_fact 查重保证唯一）。
        """
        clean = [str(item).strip() for item in contents if str(item or "").strip()]
        if not clean:
            return {}
        placeholders = ",".join("?" for _ in clean)
        with self._gateway.read() as conn:
            rows = conn.execute(
                f"SELECT id, content FROM facts WHERE user_id = ? AND status = 'active' "
                f"AND content IN ({placeholders})",
                (user_id, *clean),
            ).fetchall()
        return {str(row["content"]).strip(): int(row["id"]) for row in rows}

    def facts_not_for_proactive(self, user_id: str, limit: int = 50) -> list[str]:
        """用户明确要求不要在主动消息里提起的事实正文。"""
        moment = datetime.now().isoformat(timespec="seconds")
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT content FROM facts WHERE user_id = ? AND status = 'active' "
                "AND surface_policy = 'do_not_proactively_surface' "
                "AND (expires_at IS NULL OR expires_at > ?) ORDER BY id DESC LIMIT ?",
                (user_id, moment, max(1, int(limit))),
            ).fetchall()
        return [str(row["content"]) for row in rows]

    def recallable_fact_ids(self, user_id: str, fact_ids: list[int]) -> set[int]:
        """以 SQLite 为权威过滤向量命中，阻断已删/待确认/过期事实的残留召回。

        「policy 自动期限」这一层由 L2 注入 ``expiry_gate`` 决定是否启用
        （开关判定属于 core.features），仓储只按注入结果决定要不要减掉到期集合
        ——这样 L1 不用 import core，判定也仍与展示层同一份实现。
        """
        clean_ids = sorted({int(value) for value in fact_ids})
        if not clean_ids:
            return set()
        placeholders = ",".join("?" for _ in clean_ids)
        moment = datetime.now().isoformat(timespec="seconds")
        with self._gateway.read() as conn:
            rows = conn.execute(
                f"SELECT id FROM facts WHERE user_id = ? AND id IN ({placeholders}) "
                "AND status = 'active' AND surface_policy != 'never_surface' "
                "AND (expires_at IS NULL OR expires_at > ?)",
                (user_id, *clean_ids, moment),
            ).fetchall()
        allowed = {int(row["id"]) for row in rows}
        gate = type(self).expiry_gate
        if gate is None or not gate():
            return allowed
        return allowed - self.policy_expired_ids(user_id)

    # ---- facts 删改（C7 记忆纠偏：她记错的事可以真改） ----

    def list_facts(self, user_id: str, limit: int = 200) -> list[dict]:
        """列出用户的事实记忆（待确认在前，新→旧），供管理页/纠偏仲裁。"""
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT f.id, f.content, f.ts, f.source_type, f.source_message_ids, "
                "f.confidence, f.verified_at, f.expires_at, f.pinned, f.surface_policy, "
                "f.status, f.conflicts_with_fact_id, old.content AS conflicting_content "
                "FROM facts AS f "
                "LEFT JOIN facts AS old "
                "ON old.id = f.conflicts_with_fact_id AND old.user_id = f.user_id "
                "WHERE f.user_id = ? AND f.status IN ('active', 'pending_confirmation') "
                "ORDER BY CASE f.status WHEN 'pending_confirmation' THEN 0 ELSE 1 END, "
                "f.id DESC LIMIT ?",
                (user_id, max(1, int(limit))),
            ).fetchall()
        return [dict(row) for row in rows]

    def delete_fact(self, user_id: str, fact_id: int) -> bool:
        """删除事实及其待确认冲突候选（向量清理由 fact_lifecycle 统一执行）。"""
        return bool(self.delete_fact_cascade(user_id, fact_id))

    def delete_fact_cascade(self, user_id: str, fact_id: int) -> list[int]:
        """删除事实与依赖它的冲突候选，返回所有需清理索引的 id。"""
        with self._gateway.transaction() as conn:
            rows = conn.execute(
                "SELECT id FROM facts WHERE user_id = ? "
                "AND (id = ? OR (conflicts_with_fact_id = ? "
                "AND status = 'pending_confirmation'))",
                (user_id, int(fact_id), int(fact_id)),
            ).fetchall()
            ids = [int(row["id"]) for row in rows]
            if not ids:
                return []
            self._gateway.withdraw_backups(user_id)
            placeholders = ",".join("?" for _ in ids)
            conn.execute(
                f"DELETE FROM facts WHERE user_id = ? AND id IN ({placeholders})",
                (user_id, *ids),
            )
            for table in ("memory_policy", "memory_annotations"):
                conn.execute(
                    f"DELETE FROM {table} WHERE user_id = ? AND fact_id IN ({placeholders})",
                    (user_id, *ids),
                )
        return ids

    def update_fact(self, user_id: str, fact_id: int, content: str) -> bool:
        """用户改写事实；同时把来源升级为已验证的一手纠正，并否掉冲突候选。"""
        clean = content.strip()[:100]
        if not clean:
            return False
        moment = datetime.now().isoformat(timespec="seconds")
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "UPDATE facts SET content = ?, source_type = 'user_correction', "
                "confidence = 1.0, verified_at = ? "
                "WHERE id = ? AND user_id = ? AND status = 'active'",
                (clean, moment, int(fact_id), user_id),
            )
            if cur.rowcount:
                self._gateway.withdraw_backups(user_id)
                conn.execute(
                    "UPDATE facts SET status = 'rejected', verified_at = ? "
                    "WHERE user_id = ? AND conflicts_with_fact_id = ? "
                    "AND status = 'pending_confirmation'",
                    (moment, user_id, int(fact_id)),
                )
        return bool(cur.rowcount)

    def update_fact_surface_policy(self, user_id: str, fact_id: int,
                                  surface_policy: str) -> bool:
        """修改事实的呈现策略（管理页当前支持 normal / 不主动提起）。"""
        if surface_policy not in _SURFACE_POLICIES:
            return False
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "UPDATE facts SET surface_policy = ? WHERE id = ? AND user_id = ?",
                (surface_policy, int(fact_id), user_id),
            )
        return bool(cur.rowcount)

    def supersede_fact(self, user_id: str, fact_id: int) -> bool:
        """把一条仍在生效的事实置为 ``superseded``（被新事实直接覆盖/矛盾时用）。

        原子条件更新：只对 ``status = 'active'`` 的行生效，返回是否真的改到了行。
        已经 superseded / 待确认 / 已被删除的 id 一律返回 False——调用方据此判断
        「这条旧事实确实被这轮新信息顶掉了」，而不是无条件相信 LLM 给的 id 列表。

        影响面：``list_facts`` / ``search_facts`` / ``recallable_fact_ids`` 都只看
        ``active``（或有选择地放开 pending_confirmation），所以置为 superseded 之后
        这条事实不会再出现在召回与记忆管理列表里。
        """
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "UPDATE facts SET status = 'superseded' "
                "WHERE user_id = ? AND id = ? AND status = 'active'",
                (user_id, int(fact_id)),
            )
        return int(cur.rowcount or 0) > 0

    def update_fact_pinned(self, user_id: str, fact_id: int, pinned: bool) -> bool:
        """固定/取消固定一条有效事实；固定事实不会被自然衰减清理。"""
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "UPDATE facts SET pinned = ? WHERE id = ? AND user_id = ? "
                "AND status = 'active'",
                (1 if pinned else 0, int(fact_id), user_id),
            )
        return bool(cur.rowcount)

    def resolve_fact_conflict(self, user_id: str, fact_id: int,
                              accept_new: bool) -> dict | None:
        """确认一个冲突候选：accept → 旧的 superseded、新的 active；否则拒掉新的。"""
        with self._gateway.transaction() as conn:
            candidate = conn.execute(
                "SELECT id, content, conflicts_with_fact_id FROM facts "
                "WHERE id = ? AND user_id = ? AND status = 'pending_confirmation'",
                (int(fact_id), user_id),
            ).fetchone()
            if candidate is None:
                return None
            self._gateway.withdraw_backups(user_id)
            old_id = candidate["conflicts_with_fact_id"]
            moment = datetime.now().isoformat(timespec="seconds")
            if accept_new:
                if old_id is not None:
                    conn.execute(
                        "UPDATE facts SET status = 'superseded' "
                        "WHERE id = ? AND user_id = ? AND status = 'active'",
                        (int(old_id), user_id),
                    )
                conn.execute(
                    "UPDATE facts SET status = 'active', source_type = 'user_confirmation', "
                    "confidence = 1.0, verified_at = ? WHERE id = ? AND user_id = ?",
                    (moment, int(fact_id), user_id),
                )
            else:
                conn.execute(
                    "UPDATE facts SET status = 'rejected', verified_at = ? "
                    "WHERE id = ? AND user_id = ?",
                    (moment, int(fact_id), user_id),
                )
        return {
            "fact_id": int(fact_id),
            "content": str(candidate["content"]),
            "old_fact_id": int(old_id) if old_id is not None else None,
            "accepted": bool(accept_new),
        }

    # ---- user_profile（用户画像） ----

    def add_profile(self, user_id: str, category: str, content: str,
                    source: str = "llm") -> int | None:
        """存一条画像条目；同分类下与已有条目重叠 ≥50% 视为重复则跳过。"""
        clean = content.strip()
        if not clean or not category:
            return None
        q = _bigrams(clean)
        with self._gateway.transaction() as conn:
            rows = conn.execute(
                "SELECT content FROM user_profile WHERE user_id = ? AND category = ? "
                "ORDER BY id DESC LIMIT 200",
                (user_id, category),
            ).fetchall()
            for row in rows:
                existing = _bigrams(row["content"])
                if q and existing:
                    if len(q & existing) / min(len(q), len(existing)) >= 0.5:
                        return None
            cur = conn.execute(
                "INSERT INTO user_profile (user_id, category, content, source, ts) "
                "VALUES (?, ?, ?, ?, ?)",
                (user_id, category, clean, source,
                 datetime.now().isoformat(timespec="seconds")),
            )
        return int(cur.lastrowid)

    def get_profile(self, user_id: str, category: str | None = None, *,
                    include_archived: bool = False) -> list[dict]:
        """读取画像条目；默认只返回 active（归档=被演化取代的旧值）。"""
        status_filter = "" if include_archived else " AND status = 'active'"
        if category:
            sql = (
                f"SELECT id, category, content, source, status, ts FROM user_profile "
                f"WHERE user_id = ? AND category = ?{status_filter} ORDER BY id"
            )
            params: tuple = (user_id, category)
        else:
            sql = (
                f"SELECT id, category, content, source, status, ts FROM user_profile "
                f"WHERE user_id = ?{status_filter} ORDER BY id"
            )
            params = (user_id,)
        with self._gateway.read() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def archive_profile(self, user_id: str, profile_id: int) -> bool:
        """归档一条画像（replace 演生的旧值；不物理删，面板可恢复）。"""
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "UPDATE user_profile SET status = 'archived' WHERE user_id = ? AND id = ?",
                (user_id, int(profile_id)),
            )
        return bool(cur.rowcount)

    def log_profile_evolution(self, user_id: str, category: str, old_id: int,
                              old_content: str, new_id: int | None,
                              new_content: str | None, op: str, reason: str) -> None:
        """写一条画像演变事件（append-only；消费方 profile_diff）。"""
        with self._gateway.transaction() as conn:
            conn.execute(
                "INSERT INTO profile_evolution_log (user_id, category, old_id, old_content, "
                "new_id, new_content, op, reason, decided_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (user_id, category, int(old_id), old_content, new_id, new_content, op,
                 reason[:200], datetime.now().isoformat(timespec="seconds")),
            )

    def profile_diff(self, user_id: str, since: str | None = None,
                     limit: int = 50) -> list[dict]:
        """演变轨迹查询（M8 叙事的「我们怎么变了」素材）。"""
        if since:
            sql = ("SELECT * FROM profile_evolution_log WHERE user_id = ? "
                   "AND decided_at >= ? ORDER BY id DESC LIMIT ?")
            params: tuple = (user_id, since, max(1, int(limit)))
        else:
            sql = ("SELECT * FROM profile_evolution_log WHERE user_id = ? "
                   "ORDER BY id DESC LIMIT ?")
            params = (user_id, max(1, int(limit)))
        with self._gateway.read() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def del_profile(self, user_id: str, profile_id: int) -> bool:
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM user_profile WHERE user_id = ? AND id = ?",
                (user_id, int(profile_id)),
            )
        return bool(cur.rowcount)

    def clear_profile(self, user_id: str, category: str | None = None) -> int:
        with self._gateway.transaction() as conn:
            if category:
                cur = conn.execute(
                    "DELETE FROM user_profile WHERE user_id = ? AND category = ?",
                    (user_id, category),
                )
            else:
                cur = conn.execute(
                    "DELETE FROM user_profile WHERE user_id = ?", (user_id,)
                )
        return int(cur.rowcount or 0)

    # ---- her_statements（岗位三：她的自述） ----

    def add_her_statement(self, user_id: str, topic: str, content: str,
                          message_id: int | None = None, *,
                          conflict_group: int | None = None) -> int | None:
        """存一条她的自述（原文摘录）；同主题完全同文去重。"""
        clean = content.strip()
        if not clean:
            return None
        with self._gateway.transaction() as conn:
            dup = conn.execute(
                "SELECT id FROM her_statements WHERE user_id = ? AND topic = ? AND content = ?",
                (user_id, topic, clean),
            ).fetchone()
            if dup is not None:
                return None
            cur = conn.execute(
                "INSERT INTO her_statements "
                "(user_id, topic, content, message_id, conflict_group, created_at) "
                "VALUES (?,?,?,?,?,?)",
                (user_id, topic, clean, message_id, conflict_group,
                 datetime.now().isoformat(timespec="seconds")),
            )
        return int(cur.lastrowid)

    def list_her_statements(self, user_id: str, *, active_only: bool = True) -> list[dict]:
        cond = " AND status = 'active'" if active_only else ""
        with self._gateway.read() as conn:
            rows = conn.execute(
                f"SELECT id, topic, content, message_id, status, conflict_group, created_at "
                f"FROM her_statements WHERE user_id = ?{cond} ORDER BY id",
                (user_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def next_conflict_group(self, user_id: str) -> int:
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT MAX(conflict_group) AS m FROM her_statements WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        return int((row["m"] if row is not None else 0) or 0) + 1

    def set_conflict_group(self, user_id: str, statement_id: int, group: int) -> None:
        with self._gateway.transaction() as conn:
            conn.execute(
                "UPDATE her_statements SET conflict_group = ? WHERE user_id = ? AND id = ?",
                (int(group), user_id, int(statement_id)),
            )

    def resolve_conflict_group(self, user_id: str, group: int) -> None:
        """矛盾提示已交付人格层：整组标 resolved（一次交付，绝不反复盘问）。"""
        with self._gateway.transaction() as conn:
            conn.execute(
                "UPDATE her_statements SET status = 'resolved' "
                "WHERE user_id = ? AND conflict_group = ?",
                (user_id, int(group)),
            )

    # ---- user_terms（口头禅/黑话） ----

    def add_term(self, user_id: str, term: str, category: str = "catchphrase",
                 meaning: str = "") -> bool:
        """记录口头禅/黑话；已存在则次数 +1 并刷新 last_seen（返回是否新增）。

        与 ``touch_term`` 同一份实现（那边是 Slice 1.2 的命名，这边保留 userdb
        时代的 ``add_term`` 名字供门面透传）——只留一个落点，免得将来只改一份。
        """
        return self.touch_term(user_id, term, category=category, meaning=meaning)

    def get_terms(self, user_id: str, limit: int = 30) -> list[dict]:
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT id, term, category, meaning, count FROM user_terms "
                "WHERE user_id = ? ORDER BY count DESC, id DESC LIMIT ?",
                (user_id, max(1, int(limit))),
            ).fetchall()
        return [dict(row) for row in rows]

    def del_term(self, user_id: str, term_id: int) -> bool:
        """``delete_term`` 的旧名（userdb 时代拼写，门面按此名透传）。"""
        return self.delete_term(user_id, term_id)

    # ---- user_style_map（场景 → 表达方式） ----

    def add_style_map(self, user_id: str, situation: str, style: str) -> bool:
        """记录「场景→表达方式」；同场景视为重复：累加次数并更新最新 style。

        去重键按场景而非场景+风格——否则近似表述会重复堆积，注入时全是同义项。
        """
        scene = situation.strip()[:40]
        text = style.strip()[:60]
        if not scene or not text:
            return False
        moment = datetime.now().isoformat(timespec="seconds")
        with self._gateway.transaction() as conn:
            row = conn.execute(
                "SELECT id FROM user_style_map WHERE user_id = ? AND situation = ?",
                (user_id, scene),
            ).fetchone()
            if row is not None:
                conn.execute(
                    "UPDATE user_style_map SET count = count + 1, style = ? WHERE id = ?",
                    (text, int(row["id"])),
                )
                return False
            conn.execute(
                "INSERT INTO user_style_map (user_id, situation, style, count, ts) "
                "VALUES (?, ?, ?, 1, ?)",
                (user_id, scene, text, moment),
            )
        return True

    def get_style_map(self, user_id: str, limit: int = 20) -> list[dict]:
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT id, situation, style, count FROM user_style_map "
                "WHERE user_id = ? ORDER BY count DESC, id DESC LIMIT ?",
                (user_id, max(1, int(limit))),
            ).fetchall()
        return [dict(row) for row in rows]

    def del_style_map(self, user_id: str, style_id: int) -> bool:
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM user_style_map WHERE user_id = ? AND id = ?",
                (user_id, int(style_id)),
            )
        return bool(cur.rowcount)


# 模块级单例：与 userdb 共享全局网关。
memory_repo = MemoryRepo()

reset_registry.register_many(MEMORY_TABLES)
