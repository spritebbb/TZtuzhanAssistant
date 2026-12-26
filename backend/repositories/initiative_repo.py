# -*- coding: utf-8 -*-
"""L1 主动性域仓储：待说出口的念头、话题上下文、她的生活事件与主动触达素材。

负责的表（Phase 1 Slice 1.3a）：

- ``pending_thoughts`` / ``thought_context_receipts``：想说的话及其上下文回执
  （念头是「素材 + 过期时间」，回执防重复投递）；
- ``open_questions``：悬而未决的问题（问过没答、约定要追问）；
- ``companion_requests``：陪伴请求（她想被陪着做点什么）；
- ``character_life_events``：她自己生活里发生的事（与用户无关的那半边）；
- ``greeting_variant_usage``：问候变体使用记录（防同一句式连发）；
- ``situation_files``：情境文件索引（生成素材）；
- ``humor_usage``：玩笑用法记录（历史侧表，写入方已随 Slice M-1 的幽默记忆
  模块删除，表保留在基线里以兼容存量库与关系包导出）；
- ``interest_feeds`` / ``interest_feed_items``：授权兴趣源与拉取到的素材。

职责边界：什么时候该开口、额度与冷却、投递排序全在 core（``initiative_*`` /
``pending_thoughts`` / ``open_questions`` / ``companion_requests`` /
``interest_feed``）；本仓储只做表 ↔ SQL 的翻译，本切片迁入
兴趣源的读写（原 ``userdb`` 里的七个方法）。

层约束（硬性）：只允许标准库、``backend.foundation.*``、``backend.storage.db_gateway``。
"""
from __future__ import annotations

from datetime import datetime

from backend.foundation.reset_registry import SCOPE_PER_USER, TableSpec, reset_registry
from backend.storage.db_gateway import DatabaseGateway, gateway

__all__ = ["InitiativeRepo", "initiative_repo", "INITIATIVE_TABLES"]

_OWNER = "initiative"

#: 本仓储负责的表。bundle_category 与 E03 关系包对齐；运行态表（回执/使用记录/
#: 情境索引/兴趣源）留空：它们可再生产，且兴趣源含外部网络内容，不宜进可分享备份。
INITIATIVE_TABLES: tuple[TableSpec, ...] = (
    TableSpec(name="pending_thoughts", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="events", owner=_OWNER),
    TableSpec(name="thought_context_receipts", scope=SCOPE_PER_USER,
              user_id_column="user_id", bundle_category="", owner=_OWNER),
    TableSpec(name="open_questions", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="tasks", owner=_OWNER),
    TableSpec(name="companion_requests", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="life", owner=_OWNER),
    TableSpec(name="character_life_events", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="life", owner=_OWNER),
    TableSpec(name="greeting_variant_usage", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="", owner=_OWNER),
    TableSpec(name="situation_files", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="", owner=_OWNER),
    TableSpec(name="humor_usage", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="events", owner=_OWNER),
    TableSpec(name="interest_feeds", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="", owner=_OWNER),
    TableSpec(name="interest_feed_items", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="", owner=_OWNER),
)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class InitiativeRepo:
    """主动性域的表级读写（本切片迁入兴趣源读写）。"""

    def __init__(self, gw: DatabaseGateway | None = None) -> None:
        self._gateway = gw if gw is not None else gateway

    @property
    def gateway(self) -> DatabaseGateway:
        return self._gateway

    # ================= interest_feeds（38项#22 兴趣源） =================

    def add_interest_feed(self, user_id: str, keywords: str,
                          label: str = "") -> int | None:
        """登记一个授权兴趣源；同 user+keywords 重复返回 None（INSERT OR IGNORE）。"""
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO interest_feeds (user_id, keywords, label, created_at) "
                "VALUES (?, ?, ?, ?)",
                (user_id, keywords.strip()[:60], label.strip()[:40], _now()),
            )
            return cur.lastrowid if cur.rowcount else None

    def list_interest_feeds(self, user_id: str, *,
                            only_enabled: bool = False) -> list[dict]:
        sql = ("SELECT id, keywords, label, enabled, last_pull_at, created_at "
               "FROM interest_feeds WHERE user_id = ?")
        if only_enabled:
            sql += " AND enabled = 1"
        with self._gateway.read() as conn:
            rows = conn.execute(sql + " ORDER BY id", (user_id,)).fetchall()
        return [dict(row) for row in rows]

    def remove_interest_feed(self, user_id: str, feed_id: int) -> bool:
        """撤掉一个兴趣源，连同它拉到的素材一起删（不留孤儿条目）。"""
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM interest_feeds WHERE user_id = ? AND id = ?",
                (user_id, int(feed_id)),
            )
            conn.execute(
                "DELETE FROM interest_feed_items WHERE user_id = ? AND feed_id = ?",
                (user_id, int(feed_id)),
            )
        return bool(cur.rowcount)

    def set_feed_pulled(self, feed_id: int) -> None:
        """记一次拉取时刻（节流判据在 core，本方法只写时间戳）。"""
        with self._gateway.transaction() as conn:
            conn.execute(
                "UPDATE interest_feeds SET last_pull_at = ? WHERE id = ?",
                (_now(), int(feed_id)),
            )

    def add_feed_items(self, user_id: str, feed_id: int, contents: list[str]) -> int:
        """批量落拉取到的素材（正文截断到 80 字），返回写入条数。"""
        moment = _now()
        with self._gateway.transaction() as conn:
            conn.executemany(
                "INSERT INTO interest_feed_items (user_id, feed_id, content, created_at) "
                "VALUES (?, ?, ?, ?)",
                [(user_id, int(feed_id), str(item)[:80], moment) for item in contents],
            )
        return len(contents)

    def unused_feed_items(self, user_id: str, *, max_age_days: int = 5,
                          limit: int = 3) -> list[dict]:
        """未分享且仍在保鲜期内的素材（出牌候选，按入库顺序取最早的）。"""
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT i.id, i.content, f.keywords FROM interest_feed_items i "
                "JOIN interest_feeds f ON f.id = i.feed_id "
                "WHERE i.user_id = ? AND i.used_at IS NULL "
                "AND date(i.created_at) >= date('now', ?) ORDER BY i.id LIMIT ?",
                (user_id, f"-{int(max_age_days)} days", max(1, int(limit))),
            ).fetchall()
        return [dict(row) for row in rows]

    def mark_feed_item_used(self, user_id: str, item_id: int) -> None:
        """素材已用过，不再作为出牌候选（幂等：重复标记只刷新时刻）。"""
        with self._gateway.transaction() as conn:
            conn.execute(
                "UPDATE interest_feed_items SET used_at = ? WHERE user_id = ? AND id = ?",
                (_now(), user_id, int(item_id)),
            )


# 模块级单例：与 userdb 共享全局网关。
initiative_repo = InitiativeRepo()

reset_registry.register_many(INITIATIVE_TABLES)
