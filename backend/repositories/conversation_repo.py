# -*- coding: utf-8 -*-
"""L1 对话语料仓储：messages / context_lifecycle / wrapup_outbox / tavern_sessions。

职责边界（Phase 1 Slice 1.2）：

- 只做表 ↔ SQL 的翻译，不含业务规则（sticky/cooldown 怎么算、收尾该不该发，
  都是 core 层的事）；
- 读走 ``gateway.read()``、写走 ``gateway.transaction()``；
- 少数方法带 ``_locked`` 后缀：**不提交**，假设调用方已经在自己的事务/锁里
  （例如 ``focus.complete_focus`` 要求「完成事件 + 收尾入箱」同一事务落盘）。
  这类方法只借连接，退出时不 commit，回滚与否由最外层事务决定。

层约束（硬性）：只允许标准库、``backend.foundation.*``、``backend.storage.db_gateway``。
"""
from __future__ import annotations

from datetime import date, datetime

from backend.foundation.reset_registry import SCOPE_PER_USER, TableSpec, reset_registry
from backend.storage.db_gateway import DatabaseGateway, gateway

__all__ = ["ConversationRepo", "conversation_repo", "CONVERSATION_TABLES"]

_OWNER = "conversation"

#: 本仓储负责的表。context_lifecycle / wrapup_outbox 是运行态（不进关系包，
#: 但随重置清空）；messages 与 tavern_sessions 进对应关系包类别。
CONVERSATION_TABLES: tuple[TableSpec, ...] = (
    TableSpec(name="messages", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="conversations", owner=_OWNER),
    TableSpec(name="context_lifecycle", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="", owner=_OWNER),
    TableSpec(name="wrapup_outbox", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="", owner=_OWNER),
    TableSpec(name="tavern_sessions", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="life", owner=_OWNER),
)

_LIFECYCLE_COLUMNS = (
    "entry_id, last_committed_turn, sticky_until_turn, cooldown_until_turn"
)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class ConversationRepo:
    """对话语料域的表级读写。"""

    def __init__(self, gw: DatabaseGateway | None = None) -> None:
        self._gateway = gw if gw is not None else gateway

    @property
    def gateway(self) -> DatabaseGateway:
        return self._gateway

    # ---- messages ----

    def add_message(self, user_id: str, role: str, content: str,
                    *, ts: str | None = None) -> int:
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO messages (user_id, role, content, ts) VALUES (?, ?, ?, ?)",
                (user_id, role, content, ts or _now()),
            )
        return int(cur.lastrowid)

    def recent_messages(self, user_id: str, limit: int = 12,
                        *, roles: list[str] | None = None) -> list[dict]:
        """最近 N 条（默认全部角色），按 id 倒序返回。"""
        sql = "SELECT id, role, content, ts FROM messages WHERE user_id = ?"
        params: list = [user_id]
        if roles:
            sql += f" AND role IN ({','.join('?' for _ in roles)})"
            params.extend(roles)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with self._gateway.read() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def messages_by_ids(self, user_id: str, message_ids: list[int],
                        *, role: str | None = None) -> list[dict]:
        """按 id 批量取本人格消息（role 可选过滤）；一次 SQL，id 升序。"""
        clean = sorted({int(value) for value in message_ids})
        if not clean:
            return []
        placeholders = ",".join("?" for _ in clean)
        sql = (
            f"SELECT id, content, ts FROM messages WHERE user_id = ? "
            f"AND id IN ({placeholders})"
        )
        params: list = [user_id, *clean]
        if role is not None:
            sql += " AND role = ?"
            params.append(role)
        sql += " ORDER BY id"
        with self._gateway.read() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def message_exists(self, user_id: str, message_id: int) -> bool:
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT 1 FROM messages WHERE id = ? AND user_id = ?",
                (int(message_id), user_id),
            ).fetchone()
        return row is not None

    def message_ts(self, user_id: str, message_id: int) -> str | None:
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT ts FROM messages WHERE user_id = ? AND id = ?",
                (user_id, int(message_id)),
            ).fetchone()
        return str(row["ts"]) if row is not None else None

    def max_message_id(self, user_id: str) -> int:
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(id), 0) FROM messages WHERE user_id = ?", (user_id,)
            ).fetchone()
        return int(row[0] or 0)

    # ---- 以下为 Phase 1 Slice 1.3a 从 userdb 迁入的存量方法 ----
    # ``recent_messages`` 这个名字已被上面的仓储版占用（倒序 + 可用 roles 过滤，
    # learning_pipeline 依赖倒序），旧语义「按时间正序、只取 role/content」
    # 因此叫 ``recent_messages_chronological``。门面把 ``db.recent_messages``
    # 显式指到它，两边语义都不动。

    def recent_messages_chronological(self, user_id: str, limit: int = 12):
        """最近 N 条（按 id 升序）—— 短上下文/去重比对的旧语义。"""
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT role, content FROM messages WHERE user_id = ? "
                "ORDER BY id DESC LIMIT ?",
                (user_id, max(1, int(limit))),
            ).fetchall()
        return rows[::-1]

    def recent_messages_with_ids(self, user_id: str, limit: int = 12):
        """最近 N 条（含 id，按 id 升序）。供需要推进游标的场景。"""
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT id, role, content, ts FROM messages WHERE user_id = ? "
                "ORDER BY id DESC LIMIT ?",
                (user_id, max(1, int(limit))),
            ).fetchall()
        return rows[::-1]

    def messages_between(self, user_id: str, start: date, end: date):
        """时间窗内的全部消息（按 ``date(ts)`` 比较，id 升序）。"""
        with self._gateway.read() as conn:
            return conn.execute(
                "SELECT id, role, content, ts FROM messages WHERE user_id = ? "
                "AND date(ts) BETWEEN ? AND ? ORDER BY id",
                (user_id, start.isoformat(), end.isoformat()),
            ).fetchall()

    def messages_after(self, user_id: str, after_id: int, limit: int):
        """游标之后的 N 条（提炼/压缩的增量读取）。"""
        with self._gateway.read() as conn:
            return conn.execute(
                "SELECT id, role, content FROM messages "
                "WHERE user_id = ? AND id > ? ORDER BY id LIMIT ?",
                (user_id, int(after_id), int(limit)),
            ).fetchall()

    def last_message_ts(self, user_id: str) -> str | None:
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT ts FROM messages WHERE user_id = ? ORDER BY id DESC LIMIT 1",
                (user_id,),
            ).fetchone()
        return row["ts"] if row is not None else None

    def earliest_message_day(self, user_id: str) -> str | None:
        """该用户最早一条消息的 ``YYYY-MM-DD``（无消息返回 None）。

        跨天补跑用它替代「从最后已处理日往回扫」：老库可能一天批处理都没跑过，
        只能从最早消息日起算（``affection.on_message`` 的补跑区间下界）。
        """
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT MIN(substr(ts, 1, 10)) AS day FROM messages WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        return (row["day"] or None) if row is not None else None

    def last_assistant_message(self, user_id: str) -> str | None:
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT content FROM messages WHERE user_id = ? AND role = 'assistant' "
                "ORDER BY id DESC LIMIT 1",
                (user_id,),
            ).fetchone()
        return row["content"] if row is not None else None

    # ---- context_lifecycle（P1-02 语境注册表生命周期）----

    def load_lifecycle(self, user_id: str) -> dict[str, dict]:
        """该人格的生命周期行：{entry_id: {last, sticky_until, cooldown_until}}。"""
        with self._gateway.read() as conn:
            rows = conn.execute(
                f"SELECT {_LIFECYCLE_COLUMNS} FROM context_lifecycle WHERE user_id = ?",
                (user_id,),
            ).fetchall()
        return {
            str(row["entry_id"]): {
                "last": int(row["last_committed_turn"]),
                "sticky_until": int(row["sticky_until_turn"]),
                "cooldown_until": int(row["cooldown_until_turn"]),
            }
            for row in rows
        }

    def upsert_lifecycle(self, user_id: str, entry_id: str, turn_id: int,
                         sticky_until: int, cooldown_until: int,
                         *, now: str | None = None) -> None:
        """按成功提交的回合刷新 sticky/cooldown（同 user+entry 唯一行）。"""
        with self._gateway.transaction() as conn:
            conn.execute(
                "INSERT INTO context_lifecycle "
                "(user_id, entry_id, last_committed_turn, sticky_until_turn, "
                " cooldown_until_turn, updated_at) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(user_id, entry_id) DO UPDATE SET "
                "last_committed_turn = excluded.last_committed_turn, "
                "sticky_until_turn = excluded.sticky_until_turn, "
                "cooldown_until_turn = excluded.cooldown_until_turn, "
                "updated_at = excluded.updated_at",
                (user_id, entry_id, int(turn_id), int(sticky_until),
                 int(cooldown_until), now or _now()),
            )

    def invalidate_lifecycle(self, user_id: str, entry_id: str,
                             cooldown_until: int, *, now: str | None = None) -> None:
        """源被关闭/取消/删除：sticky 立即归零并进入长冷却。"""
        with self._gateway.transaction() as conn:
            conn.execute(
                "INSERT INTO context_lifecycle "
                "(user_id, entry_id, last_committed_turn, sticky_until_turn, "
                " cooldown_until_turn, updated_at) VALUES (?, ?, 0, 0, ?, ?) "
                "ON CONFLICT(user_id, entry_id) DO UPDATE SET "
                "sticky_until_turn = 0, "
                "cooldown_until_turn = excluded.cooldown_until_turn, "
                "updated_at = excluded.updated_at",
                (user_id, entry_id, int(cooldown_until), now or _now()),
            )

    # ---- wrapup_outbox（F04 专注收尾投递箱）----

    def enqueue_wrapup_locked(self, user_id: str, activity_id: int,
                              candidate_text: str, delivery_id: str,
                              now: str) -> None:
        """入箱（幂等：同 user/activity 一条）。**不提交**，随调用方事务落盘。"""
        with self._gateway.read() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO wrapup_outbox "
                "(user_id, activity_id, status, candidate_text, attempt, delivery_id, "
                "created_at, updated_at) VALUES (?, ?, 'pending', ?, 0, ?, ?, ?)",
                (user_id, int(activity_id), candidate_text, delivery_id, now, now),
            )

    def cancel_wrapup_locked(self, user_id: str, activity_id: int, now: str) -> int:
        """取消一个活动的待投递收尾。**不提交**，随调用方事务落盘。"""
        with self._gateway.read() as conn:
            cur = conn.execute(
                "UPDATE wrapup_outbox SET status = 'cancelled', updated_at = ? "
                "WHERE user_id = ? AND activity_id = ? AND status = 'pending'",
                (now, user_id, int(activity_id)),
            )
        return int(cur.rowcount or 0)

    def get_wrapup(self, user_id: str, activity_id: int) -> dict | None:
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT * FROM wrapup_outbox WHERE user_id = ? AND activity_id = ?",
                (user_id, int(activity_id)),
            ).fetchone()
        return dict(row) if row is not None else None

    def claim_wrapup(self, user_id: str, activity_id: int, max_attempts: int,
                     *, now: str | None = None) -> dict | None:
        """认领一条待投递收尾并自增尝试次数；无可认领行返回 None。"""
        moment = now or _now()
        with self._gateway.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM wrapup_outbox WHERE user_id = ? AND activity_id = ? "
                "AND status = 'pending' AND attempt < ?",
                (user_id, int(activity_id), int(max_attempts)),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE wrapup_outbox SET attempt = attempt + 1, updated_at = ? "
                "WHERE id = ?",
                (moment, int(row["id"])),
            )
        return dict(row)

    def finish_wrapup(self, user_id: str, activity_id: int, status: str,
                      *, now: str | None = None) -> int:
        """把收尾标记为终态（sent / failed / cancelled）。"""
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "UPDATE wrapup_outbox SET status = ?, updated_at = ? "
                "WHERE user_id = ? AND activity_id = ?",
                (status, now or _now(), user_id, int(activity_id)),
            )
        return int(cur.rowcount or 0)

    def pending_wrapups(self, user_id: str) -> list[dict]:
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT * FROM wrapup_outbox WHERE user_id = ? AND status = 'pending' "
                "ORDER BY id",
                (user_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    # ---- tavern_sessions ----

    def add_tavern_session(self, session_id: str, user_id: str, card_name: str,
                           summary: str, turns_json: str, played_at: str,
                           *, created_at: str | None = None) -> str:
        with self._gateway.transaction() as conn:
            conn.execute(
                "INSERT INTO tavern_sessions "
                "(id, user_id, card_name, summary, turns_json, played_at, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (session_id, user_id, card_name, summary, turns_json, played_at,
                 created_at or _now()),
            )
        return session_id

    def list_tavern_sessions(self, user_id: str, limit: int = 20) -> list[dict]:
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT * FROM tavern_sessions WHERE user_id = ? "
                "ORDER BY played_at DESC LIMIT ?",
                (user_id, max(1, int(limit))),
            ).fetchall()
        return [dict(row) for row in rows]


# 模块级单例：与 userdb 共享全局网关。
conversation_repo = ConversationRepo()

reset_registry.register_many(CONVERSATION_TABLES)
