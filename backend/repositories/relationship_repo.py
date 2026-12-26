# -*- coding: utf-8 -*-
"""L1 关系域仓储：特殊日子 / 约定 / 关系事件与派生的关系账本。

负责的表（Phase 1 Slice 1.3a）：

- ``important_dates``：情感记忆的特殊日子（生日/纪念日/一次性日子）；
- ``promises``：双方许下、到点要跟进的约定（owner 对称）；
- ``relationship_events``：关系事件原文主表；
- ``relationship_dimension_ledger``：两维入账流水（事件幂等的权威判据）；
- ``relationship_style_evidence``：关系风格证据；
- ``domain_trust_events`` / ``domain_trust_snapshot``：领域信任事件与快照；
- ``event_chains`` / ``reunion_arcs``：事件链与重逢弧；
- ``source_links``：事件/产物的来源引用（跨表追溯）。

职责边界：

- **只做表 ↔ SQL 的翻译**。到期状态机（``due_at`` 已过 → expired）、add/commit
  的顺序、入账规则（哪类事件加多少分）、关系阶段判定全在 core
  （``initiative_prepare`` / ``affection`` / ``relationship_events``），本仓储
  只保证「一条 SQL 一个方法」且全部走 gateway。
- **入账回调不在这里**：``mark_promise_done`` 原先在 userdb 里直接
  ``from .affection import apply_relationship_event``——那是 L1 反向依赖 L2。
  现在本仓储只把「这行属于谁」返回给门面，由 core 侧（``userdb`` 门面的薄钩子）
  决定入账与否，L1 不再认识 ``affection``。

层约束（硬性）：只允许标准库、``backend.foundation.*``、``backend.storage.db_gateway``。
"""
from __future__ import annotations

import hashlib
import unicodedata
from datetime import date, datetime

from backend.foundation.reset_registry import SCOPE_PER_USER, TableSpec, reset_registry
from backend.storage.db_gateway import DatabaseGateway, gateway

__all__ = [
    "RelationshipRepo",
    "relationship_repo",
    "RELATIONSHIP_TABLES",
    "normalize_promise_hash",
]

_OWNER = "relationship"

#: 本仓储负责的表。bundle_category 与 E03 关系包 CATEGORIES 对齐：
#: 特殊日子进 milestones（情感里程碑）、约定进 tasks（待跟进）、
#: 事件/账本/信任进 events、重逢与来源留痕进 life。
RELATIONSHIP_TABLES: tuple[TableSpec, ...] = (
    TableSpec(name="important_dates", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="milestones", owner=_OWNER),
    TableSpec(name="promises", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="tasks", owner=_OWNER),
    TableSpec(name="relationship_events", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="events", owner=_OWNER),
    TableSpec(name="relationship_dimension_ledger", scope=SCOPE_PER_USER,
              user_id_column="user_id", bundle_category="events", owner=_OWNER),
    TableSpec(name="relationship_style_evidence", scope=SCOPE_PER_USER,
              user_id_column="user_id", bundle_category="events", owner=_OWNER),
    TableSpec(name="domain_trust_events", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="events", owner=_OWNER),
    TableSpec(name="domain_trust_snapshot", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="events", owner=_OWNER),
    TableSpec(name="event_chains", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="events", owner=_OWNER),
    TableSpec(name="reunion_arcs", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="life", owner=_OWNER),
    TableSpec(name="source_links", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="life", owner=_OWNER),
)

_NAMESPACES = ("user_real", "character_fiction")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def normalize_promise_hash(content: str) -> str:
    """约定规范化哈希（13.2 固定顺序）：NFKC → lower → 去标点 → 压空白 → sha256。

    owner/due_at/action_kind 不参与（14.7）——同内容不同 owner 视为同一条约定，
    因此两人都记同一件事时只留一行（一行一个 owner 的语义在插入时判定）。
    """
    text = unicodedata.normalize("NFKC", str(content or "")).lower()
    text = "".join(ch for ch in text if ch.isalnum() or ch.isspace())
    text = " ".join(text.split())
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class RelationshipRepo:
    """关系域的表级读写（特殊日子 + 约定；其余表本切片只登记重置面）。"""

    def __init__(self, gw: DatabaseGateway | None = None) -> None:
        self._gateway = gw if gw is not None else gateway

    @property
    def gateway(self) -> DatabaseGateway:
        return self._gateway

    # 静态方法：门面的模块级 ``__getattr__`` 按属性取值，挂成属性才能真正取到。
    normalize_promise_hash = staticmethod(normalize_promise_hash)

    # ================= important_dates =================

    def save_important_date(self, user_id: str, date_str: str, label: str,
                            kind: str = "other", year: int | None = None,
                            namespace: str = "user_real") -> bool:
        """保存一个特殊日子（``date_str`` 形如 ``MM-DD``），返回是否新增。

        去重：同用户、同日、同标签已存在时不重复插入（返回 False），仅在信息
        更全时补全。注意 birthday/anniversary 的 year 不补（每年都过），
        只有 kind='other' 的一次性日子才补。
        """
        with self._gateway.transaction() as conn:
            row = conn.execute(
                "SELECT id, kind, year FROM important_dates "
                "WHERE user_id = ? AND date = ? AND label = ?",
                (user_id, date_str, label),
            ).fetchone()
            if row is not None:
                if (not row["kind"] or row["kind"] == "other") and kind != "other":
                    conn.execute(
                        "UPDATE important_dates SET kind = ? WHERE id = ?",
                        (kind, int(row["id"])),
                    )
                if (row["year"] is None and year is not None
                        and kind not in ("birthday", "anniversary")):
                    conn.execute(
                        "UPDATE important_dates SET year = ? WHERE id = ?",
                        (year, int(row["id"])),
                    )
                return False
            conn.execute(
                "INSERT INTO important_dates (user_id, date, label, kind, year, ts, namespace) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (user_id, date_str, label, kind, year, _now(),
                 namespace if namespace in _NAMESPACES else "user_real"),
            )
        return True

    def get_dates_for(self, user_id: str, day: date,
                      namespace: str | None = "user_real") -> list[dict]:
        """查询指定日期的特殊日子（MM-DD 匹配）。

        - birthday / anniversary：每年都过（忽略 year）；
        - other（一次性纪念日）：只在 year 匹配该年（或未标年份）时触发；
        - ``namespace=None`` 取全部命名空间，默认只取 ``user_real``（正典虚构
          纪念日走 calendar_modulation 的独立通道，混进来会被当成真实日子）。
        """
        md = day.strftime("%m-%d")
        ns_sql = "" if namespace is None else "AND namespace = ?"
        params: list = [user_id, md]
        if namespace is not None:
            params.append(namespace)
        params.append(day.year)
        with self._gateway.read() as conn:
            rows = conn.execute(
                f"SELECT * FROM important_dates WHERE user_id = ? AND date = ? "
                f"{ns_sql} "
                "AND (kind IN ('birthday', 'anniversary') OR year IS NULL OR year = ?) "
                "ORDER BY kind",
                params,
            ).fetchall()
        return [dict(row) for row in rows]

    def get_today_important_dates(self, user_id: str,
                                  namespace: str | None = "user_real") -> list[dict]:
        """今天有哪些特殊日子（``get_dates_for`` 的今天特例）。"""
        return self.get_dates_for(user_id, date.today(), namespace=namespace)

    def get_all_important_dates(self, user_id: str) -> list[dict]:
        """该用户的全部特殊日子（按 MM-DD 升序）。"""
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT * FROM important_dates WHERE user_id = ? ORDER BY date",
                (user_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def delete_important_date(self, date_id: int, user_id: str | None = None) -> bool:
        """删除一条特殊日子；给了 user_id 时只删该用户的行（跨用户隔离）。"""
        with self._gateway.transaction() as conn:
            if user_id:
                cur = conn.execute(
                    "DELETE FROM important_dates WHERE id = ? AND user_id = ?",
                    (int(date_id), user_id),
                )
            else:
                cur = conn.execute(
                    "DELETE FROM important_dates WHERE id = ?", (int(date_id),)
                )
        return bool(cur.rowcount)

    # ================= promises =================

    def save_promise(self, user_id: str, content: str, follow_up: str = "",
                     source: str = "", *, owner: str = "user",
                     due_at: str | None = None, action_kind: str | None = None,
                     namespace: str = "user_real",
                     source_message_id: int | None = None) -> int | None:
        """保存一条约定；同用户已有同 hash 的 open 约定时不重复插入（返回 None）。"""
        clean = content.strip()[:100]
        if not clean:
            return None
        if owner not in ("user", "assistant"):
            owner = "user"
        if namespace not in _NAMESPACES:
            namespace = "user_real"
        follow = follow_up.strip()[:10]
        promise_hash = normalize_promise_hash(clean)
        with self._gateway.transaction() as conn:
            row = conn.execute(
                "SELECT id, follow_up FROM promises "
                "WHERE user_id = ? AND promise_hash = ? AND status = 'open'",
                (user_id, promise_hash),
            ).fetchone()
            if row is not None:
                if not row["follow_up"] and follow:
                    conn.execute(
                        "UPDATE promises SET follow_up = ? WHERE id = ?",
                        (follow, int(row["id"])),
                    )
                return None
            cur = conn.execute(
                "INSERT INTO promises (user_id, content, follow_up, source, created_at, "
                "owner, due_at, action_kind, namespace, source_message_id, promise_hash) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (user_id, clean, follow, source[:200], _now(), owner, due_at,
                 action_kind, namespace, source_message_id, promise_hash),
            )
        return int(cur.lastrowid)

    def get_due_promises(self, user_id: str, day: date) -> list[dict]:
        """到点该跟进的约定：open 且 follow_up 已到期（≤ day）。"""
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT * FROM promises WHERE user_id = ? AND status = 'open' "
                "AND follow_up != '' AND follow_up <= ? ORDER BY follow_up",
                (user_id, day.isoformat()),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_open_promises(self, user_id: str, limit: int = 5) -> list[dict]:
        """所有未完成的约定（不限日期）；读取前惰性推进到期状态机。"""
        self.expire_due_promises(user_id, date.today().isoformat())
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT * FROM promises WHERE user_id = ? AND status = 'open' "
                "ORDER BY CASE WHEN follow_up = '' THEN 1 ELSE 0 END, follow_up LIMIT ?",
                (user_id, max(1, int(limit))),
            ).fetchall()
        return [dict(row) for row in rows]

    def expire_due_promises(self, user_id: str, today: str) -> int:
        """到期状态机：due_at 已过且仍 open → expired（用户未做到不算失约）。"""
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "UPDATE promises SET status = 'expired', done_at = ? "
                "WHERE user_id = ? AND status = 'open' "
                "AND due_at IS NOT NULL AND due_at < ?",
                (_now(), user_id, today),
            )
        return int(cur.rowcount or 0)

    def cancel_promise(self, promise_id: int) -> None:
        """取消一条约定（用户主动放弃不扣分，状态机只推进状态）。"""
        with self._gateway.transaction() as conn:
            conn.execute(
                "UPDATE promises SET status = 'cancelled', done_at = ? WHERE id = ?",
                (_now(), int(promise_id)),
            )

    def complete_promise(self, promise_id: int) -> tuple[str, str] | None:
        """把约定标记完成，返回 ``(user_id, owner)``——需要关系入账时才非 None。

        本方法**不入账**：入账（以及失败回滚）是 core 的判断，门面
        （``userdb.mark_promise_done``）拿到返回值后调
        ``affection.apply_relationship_event``。返回 None 表示无需入账
        （行不存在，或约定是她自己的——她做完自己的事不是用户的功劳）。

        名字故意不叫 ``mark_promise_done``：门面按方法名透传，同名会让
        ``db.mark_promise_done(...)`` 意外命中这里而**跳过入账**，是静默记账 bug。
        """
        with self._gateway.transaction() as conn:
            conn.execute(
                "UPDATE promises SET status = 'done', done_at = ? WHERE id = ?",
                (_now(), int(promise_id)),
            )
            row = conn.execute(
                "SELECT user_id, owner FROM promises WHERE id = ?", (int(promise_id),)
            ).fetchone()
        if row is not None and row["owner"] == "user":
            return (str(row["user_id"]), str(row["owner"]))
        return None

    # ================= relationship_dimension_ledger =================

    def dimension_totals_for_day(self, user_id: str, day: str) -> tuple[int, int, int, int]:
        """当天有效（未撤销）入账的两维合计 → ``(t_pos, t_neg, i_pos, i_neg)``。

        只做 SQL 聚合：**每日上限多少、超限怎么截断是 core 的判断**
        （``affection`` 的 ``_DAILY_POSITIVE_CAP`` / ``_DAILY_NEGATIVE_CAP``），
        仓储只回答「今天已经记了多少」，不碰业务口径。
        """
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT trust_delta, intimacy_delta FROM relationship_dimension_ledger "
                "WHERE user_id = ? AND occurred_at LIKE ? AND reverted_at IS NULL",
                (user_id, f"{day}%"),
            ).fetchall()
        t = [int(r["trust_delta"]) for r in rows]
        i = [int(r["intimacy_delta"]) for r in rows]
        return (sum(v for v in t if v > 0), sum(v for v in t if v < 0),
                sum(v for v in i if v > 0), sum(v for v in i if v < 0))


# 模块级单例：与 userdb 共享全局网关。
relationship_repo = RelationshipRepo()

reset_registry.register_many(RELATIONSHIP_TABLES)
