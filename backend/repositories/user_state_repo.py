# -*- coding: utf-8 -*-
"""L1 用户状态仓储：users / user_meta / kv_store / affection_log / mood_log / unlocks。

职责边界（Phase 1 Slice 1.2）：

- **只做表 ↔ SQL 的翻译**：不判断业务规则（例如「好感度到多少算恋人」），
  不读功能开关，不碰 LLM。core 层决定改哪张表，本仓储只保证写法统一且
  全部走网关（连接所有权 / 写锁 / 迁移门 / 加密态都由 ``DatabaseGateway`` 兜住）。
- **读用** ``gateway.read()``（持锁 + 惰性连接，不提交）；**写用**
  ``gateway.transaction()``（最外层提交、异常回滚；嵌套时自动并入调用方事务，
  所以 core 里「先写事件再写 outbox」这类多步写仍然是一个原子事务）。
- 表在 import 期登记进 ``reset_registry``：重置流程只读注册表，新增表忘了
  同步清单导致「重置留残渣」的老问题在这里被结构性解决。

层约束（硬性）：只允许标准库、``backend.foundation.*``、``backend.storage.db_gateway``。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from backend.foundation.reset_registry import SCOPE_PER_USER, TableSpec, reset_registry
from backend.storage.db_gateway import DatabaseGateway, gateway

__all__ = ["UserStateRepo", "user_state_repo", "USER_STATE_TABLES"]

_OWNER = "user_state"

#: 本仓储负责的表（scope/bundle 与 userdb.reset 双清单、E03 关系包类别对齐）。
USER_STATE_TABLES: tuple[TableSpec, ...] = (
    TableSpec(name="users", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="identity", owner=_OWNER),
    TableSpec(name="user_meta", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="identity", owner=_OWNER),
    # kv_store 是运行态标记（问候 web_last_seen、主动 daily 标记等），不进关系包
    TableSpec(name="kv_store", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="", owner=_OWNER),
    TableSpec(name="affection_log", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="milestones", owner=_OWNER),
    TableSpec(name="mood_log", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="milestones", owner=_OWNER),
    TableSpec(name="unlocks", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="milestones", owner=_OWNER),
)

# 允许 set_user_fields() 更新的列（白名单，避免拼 SQL 时被上层传入任意列名）。
_USER_WRITABLE_COLUMNS = frozenset({
    "affection", "nickname_pref", "lover_confirm", "first_chat_done",
    "last_chat_date", "last_batch_date", "style_profile", "mood_value",
    "mood_updated_at", "trust", "intimacy",
})

_META_WRITABLE_COLUMNS = frozenset({"last_fact_msg_id", "last_profile_msg_id"})


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class UserStateRepo:
    """用户状态域的表级读写（users / user_meta / kv_store / 两个日志 / unlocks）。"""

    def __init__(self, gw: DatabaseGateway | None = None) -> None:
        # 默认用进程级单例网关：与 userdb 共享同一条连接与同一把锁，
        # 测试夹具的 rebind_data_dir/close 因此自动对仓储生效。
        self._gateway = gw if gw is not None else gateway

    @property
    def gateway(self) -> DatabaseGateway:
        return self._gateway

    # ---- users ----

    def get_user(self, user_id: str) -> dict | None:
        """整行读用户；不存在返回 None。"""
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()
        return dict(row) if row is not None else None

    def user_exists(self, user_id: str) -> bool:
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT 1 FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()
        return row is not None

    def ensure_user(self, user_id: str) -> dict | None:
        """建用户行（幂等）并按老语义补一条初始心情；返回最新整行。"""
        now = _now()
        with self._gateway.transaction() as conn:
            conn.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (user_id,))
            conn.execute(
                "INSERT INTO mood_log (user_id, value, ts) "
                "SELECT ?, 60, ? WHERE NOT EXISTS "
                "(SELECT 1 FROM mood_log WHERE user_id = ?)",
                (user_id, now, user_id),
            )
        return self.get_user(user_id)

    def set_user_fields(self, user_id: str, **fields: Any) -> int:
        """按列白名单更新 users 行；返回受影响行数（未知列直接报错）。"""
        unknown = set(fields) - _USER_WRITABLE_COLUMNS
        if unknown:
            raise ValueError(f"users 表不接受这些列：{sorted(unknown)}")
        if not fields:
            return 0
        assignments = ", ".join(f"{name} = ?" for name in fields)
        params = list(fields.values()) + [user_id]
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                f"UPDATE users SET {assignments} WHERE user_id = ?", params
            )
        return int(cur.rowcount or 0)

    def set_nickname(self, user_id: str, name: str) -> int:
        return self.set_user_fields(user_id, nickname_pref=name)

    def set_affection(self, user_id: str, value: int) -> int:
        return self.set_user_fields(user_id, affection=int(value))

    def set_style_profile(self, user_id: str, style: str) -> int:
        return self.set_user_fields(user_id, style_profile=style)

    # ---- 以下为 Phase 1 Slice 1.3a 从 userdb 迁入的存量方法 ----
    # 名字与签名保持与 ``db.<method>`` 完全一致（门面靠 __getattr__ 直接暴露），
    # 返回类型也与迁入前一致：原来返回 Row 的仍返回 Row（dict 化会破坏按
    # 位置取值/len() 的旧调用点），原来返回 dict 的仍返回 dict。

    def get_mood(self, user_id: str) -> tuple[int, str | None]:
        """读取心情值与上次更新时刻 (mood, updated_at)；无行时回落 (60, None)。"""
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT mood_value, mood_updated_at FROM users WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        if row is None:
            return 60, None
        value = 60 if row["mood_value"] is None else int(row["mood_value"])
        return value, row["mood_updated_at"]

    def set_mood(self, user_id: str, mood: int) -> None:
        """写入心情值（夹在 0-100）并记一条 mood_log 趋势点。"""
        value = max(0, min(100, round(int(mood))))
        moment = _now()
        with self._gateway.transaction() as conn:
            conn.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (user_id,))
            conn.execute(
                "UPDATE users SET mood_value = ?, mood_updated_at = ? WHERE user_id = ?",
                (value, moment, user_id),
            )
            conn.execute(
                "INSERT INTO mood_log (user_id, value, ts) VALUES (?, ?, ?)",
                (user_id, value, moment),
            )

    def set_style(self, user_id: str, style: str) -> None:
        """记录 LLM 提炼的对方说话风格（随聊天逐渐更新）。"""
        self.set_user_fields(user_id, style_profile=style)

    def get_style(self, user_id: str) -> str:
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT style_profile FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()
        return (row["style_profile"] or "") if row is not None else ""

    def update_affection(self, user_id: str, delta: int, reason: str) -> None:
        """legacy 互动统计：只记 affection_log，不改写关系数值（P2-01 起）。

        两维（trust/intimacy）只经 ``apply_relationship_event``（事件入账）与
        ``set_affection_absolute``（调试入口）变化；旧频次奖励路径调本方法
        仅留痕（reason 加 ``[legacy]`` 前缀），不再刷分。
        """
        moment = _now()
        with self._gateway.transaction() as conn:
            conn.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (user_id,))
            row = conn.execute(
                "SELECT affection FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()
            conn.execute(
                "INSERT INTO affection_log (user_id, delta, reason, ts, value) "
                "VALUES (?, ?, ?, ?, ?)",
                (user_id, delta, f"[legacy] {reason}", moment,
                 int((row["affection"] if row is not None else 0) or 0)),
            )

    def set_affection_absolute(self, user_id: str, value: int) -> None:
        """手动设置好感度（0-100）：两维同值、affection 同步，并留一条流水。

        「到 75 自动置恋人确认」是 userdb 时代就有的既有语义，随迁入保留；
        阶段/羁绊名字之类的展示规则仍在 core.affection。
        """
        absolute = max(0, min(100, int(value)))
        self.ensure_user(user_id)
        current = self.get_user(user_id)
        before = int((current["affection"] if current is not None else 0) or 0)
        with self._gateway.transaction() as conn:
            conn.execute(
                "UPDATE users SET trust = ?, intimacy = ?, affection = ? WHERE user_id = ?",
                (absolute, absolute, absolute, user_id),
            )
            conn.execute(
                "INSERT INTO affection_log (user_id, delta, reason, ts, value) "
                "VALUES (?, ?, ?, ?, ?)",
                (user_id, absolute - before, "手动设置（两维同值）", _now(), absolute),
            )
        fresh = self.get_user(user_id)
        if fresh is not None and int(fresh["affection"] or 0) >= 75 and not fresh["lover_confirm"]:
            self.set_lover_confirm(user_id)

    def set_lover_confirm(self, user_id: str) -> None:
        self.set_user_fields(user_id, lover_confirm=1)

    def clear_lover_confirm(self, user_id: str) -> None:
        """二次确认称呼完成 → 清除标志，停止 persona 的「记得确认」注入。"""
        self.set_user_fields(user_id, lover_confirm=0)

    def set_first_chat_done(self, user_id: str) -> None:
        self.set_user_fields(user_id, first_chat_done=1)

    def set_chat_date(self, user_id: str, day: str,
                      batch_day: str | None = None) -> None:
        """推进「上次聊天日」；给了 batch_day 时一并推进「每日总结已执行」日。"""
        if batch_day is not None:
            self.set_user_fields(user_id, last_chat_date=day, last_batch_date=batch_day)
        else:
            self.set_user_fields(user_id, last_chat_date=day)

    def set_batch_date(self, user_id: str, day: str) -> None:
        """单独推进 batch 日期（批量实际完成后再标记，避免提前标记丢任务）。"""
        self.set_user_fields(user_id, last_batch_date=day)

    # ---- user_meta ----

    def get_meta(self, user_id: str) -> dict | None:
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT * FROM user_meta WHERE user_id = ?", (user_id,)
            ).fetchone()
        return dict(row) if row is not None else None

    def set_meta(self, user_id: str, **fields: int) -> int:
        """更新 user_meta 的两个游标列（缺行时先建行）。"""
        unknown = set(fields) - _META_WRITABLE_COLUMNS
        if unknown:
            raise ValueError(f"user_meta 表不接受这些列：{sorted(unknown)}")
        if not fields:
            return 0
        assignments = ", ".join(f"{name} = ?" for name in fields)
        params = [int(value) for value in fields.values()] + [user_id]
        with self._gateway.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO user_meta (user_id) VALUES (?)", (user_id,)
            )
            cur = conn.execute(
                f"UPDATE user_meta SET {assignments} WHERE user_id = ?", params
            )
        return int(cur.rowcount or 0)

    def set_last_fact_msg_id(self, user_id: str, message_id: int) -> int:
        return self.set_meta(user_id, last_fact_msg_id=int(message_id))

    def set_last_profile_msg_id(self, user_id: str, message_id: int) -> int:
        return self.set_meta(user_id, last_profile_msg_id=int(message_id))

    def get_last_fact_msg_id(self, user_id: str) -> int:
        meta = self.get_meta(user_id)
        return int(meta["last_fact_msg_id"] or 0) if meta else 0

    def get_last_profile_msg_id(self, user_id: str) -> int:
        meta = self.get_meta(user_id)
        return int(meta["last_profile_msg_id"] or 0) if meta else 0

    # ---- kv_store ----

    def kv_get(self, user_id: str, key: str) -> str | None:
        """读运行态标记；不存在返回 None（与 userdb.kv_get 同语义）。"""
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT value FROM kv_store WHERE user_id = ? AND key = ?",
                (user_id, key),
            ).fetchone()
        return str(row["value"]) if row is not None else None

    def kv_set(self, user_id: str, key: str, value: str) -> None:
        with self._gateway.transaction() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO kv_store (user_id, key, value) VALUES (?, ?, ?)",
                (user_id, key, str(value)),
            )

    def kv_delete(self, user_id: str, key: str) -> bool:
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM kv_store WHERE user_id = ? AND key = ?", (user_id, key)
            )
        return bool(cur.rowcount)

    def kv_del(self, user_id: str, key: str) -> bool:
        """``kv_delete`` 的旧名（``userdb.kv_del`` 的历史拼写，门面仍按此名暴露）。"""
        return self.kv_delete(user_id, key)

    def kv_prefix(self, user_id: str, prefix: str) -> dict[str, str]:
        """按前缀取一组标记（如 ``greeting:`` / ``cost:``），返回 {key: value}。"""
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT key, value FROM kv_store WHERE user_id = ? AND key LIKE ?",
                (user_id, f"{prefix}%"),
            ).fetchall()
        return {str(row["key"]): str(row["value"]) for row in rows}

    # ---- affection_log / mood_log ----

    def add_affection_log(self, user_id: str, delta: int, reason: str,
                          *, value: int | None = None, ts: str | None = None) -> int:
        moment = ts or _now()
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO affection_log (user_id, delta, reason, ts, value) "
                "VALUES (?, ?, ?, ?, ?)",
                (user_id, int(delta), reason, moment,
                 None if value is None else int(value)),
            )
        return int(cur.lastrowid)

    def recent_affection_log(self, user_id: str, limit: int = 20) -> list[dict]:
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT * FROM affection_log WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                (user_id, max(1, int(limit))),
            ).fetchall()
        return [dict(row) for row in rows]

    def add_mood_log(self, user_id: str, value: int, *, ts: str | None = None) -> int:
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO mood_log (user_id, value, ts) VALUES (?, ?, ?)",
                (user_id, int(value), ts or _now()),
            )
        return int(cur.lastrowid)

    def recent_mood_log(self, user_id: str, limit: int = 20) -> list[dict]:
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT * FROM mood_log WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                (user_id, max(1, int(limit))),
            ).fetchall()
        return [dict(row) for row in rows]

    # ---- unlocks ----

    def enqueue_unlock(self, user_id: str, key: str, kind: str, title: str,
                       anchors_json: str, *, ts: str | None = None) -> int:
        """登记一次解锁（同 key 一生只解锁一次：INSERT OR IGNORE）。"""
        with self._gateway.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO unlocks "
                "(user_id, key, kind, title, anchors, enqueued_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (user_id, key, kind, title, anchors_json, ts or _now()),
            )
            row = conn.execute(
                "SELECT id FROM unlocks WHERE user_id = ? AND key = ?", (user_id, key)
            ).fetchone()
        return int(row["id"]) if row is not None else 0

    def unlock_exists(self, user_id: str, key: str) -> bool:
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT 1 FROM unlocks WHERE user_id = ? AND key = ?", (user_id, key)
            ).fetchone()
        return row is not None

    def list_unlocks(self, user_id: str, *, pending_only: bool = False) -> list[dict]:
        sql = "SELECT * FROM unlocks WHERE user_id = ?"
        if pending_only:
            sql += " AND delivered_at IS NULL"
        sql += " ORDER BY id"
        with self._gateway.read() as conn:
            rows = conn.execute(sql, (user_id,)).fetchall()
        return [dict(row) for row in rows]

    def mark_unlock_delivered(self, user_id: str, key: str, content: str,
                              *, ts: str | None = None) -> int:
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "UPDATE unlocks SET delivered_at = ?, content = ? "
                "WHERE user_id = ? AND key = ? AND delivered_at IS NULL",
                (ts or _now(), content, user_id, key),
            )
        return int(cur.rowcount or 0)


# 模块级单例：进程内共享全局网关（与 userdb 同一条连接）。
user_state_repo = UserStateRepo()

# import 期登记：重置流程只读注册表，不再依赖手写清单。
reset_registry.register_many(USER_STATE_TABLES)
