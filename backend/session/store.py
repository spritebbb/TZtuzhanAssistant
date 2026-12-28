# -*- coding: utf-8 -*-
"""会话持久化：SQLite 实现。

单一会话模式：全局只有一个固定会话（id 固定为 ``current``），
不再支持新建/切换多会话。会话内容在「结束并归档」时打包存入
archives 表，之后当前会话被清空，等待下一段对话。

结构：
- sessions(id TEXT PK, title, created_at, updated_at)  —— 仅一条 id='current'
- messages(id INTEGER PK AUTOINC, session_id, role, content, image, ts)
- archives(id TEXT PK, title, created_at, message_count, messages_json)

单进程 + asyncio.Lock 串行写；SQLite 同步调用放线程池避免卡事件循环。
数据量小，WAL 模式保证并发读安全。
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from ..core.config import config
from ..core.persona_profiles import active_id, session_storage_id
from ..maintenance.schema_backup import create_pre_upgrade_backup, mark_schema_current
from ..storage.connect import connect_database
from ..storage.connect import OPERATIONAL_ERRORS

_DB: Path = config.data_dir / "sessions.db"
_SCHEMA_VERSION = 1

# 单一会话的固定 id：全局唯一，不再新建
CURRENT_SESSION_ID = "current"

_lock = asyncio.Lock()
# P3-04 E：建表初始化从模块导入期改为首次连接前惰性执行——加密模式下
# 应用锁定时 MK 不在内存，库无法（也不应）在启动期打开。
_initialized = False
_init_lock = threading.Lock()


def _connect() -> sqlite3.Connection:
    global _initialized
    if not _initialized:
        with _init_lock:
            if not _initialized:
                _init()
                _initialized = True
    return _connect_raw()


def _connect_raw() -> sqlite3.Connection:
    """打开连接（不含建表初始化；_init 内部也走这里，避免递归死锁）。"""
    from ..storage import runtime

    key = runtime.database_key_or_none()
    conn = connect_database(_DB, row_factory=True, encrypted_key=key)
    conn.execute("PRAGMA journal_mode=WAL")
    # 与 userdb.py 一致：设置 busy_timeout，避免多连接/未来多进程并发写时
    # 直接撞 "database is locked" 异常而非短暂等待
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _ensure_session(conn: sqlite3.Connection, session_id: str) -> None:
    """Ensure the active persona's private ``current`` row exists."""
    if not session_id.startswith(CURRENT_SESSION_ID):
        return
    now = time.time()
    conn.execute(
        "INSERT OR IGNORE INTO sessions (id, title, created_at, updated_at) VALUES (?,?,?,?)",
        (session_id, "新会话", now, now),
    )


def _init() -> None:
    from ..storage import runtime

    config.data_dir.mkdir(parents=True, exist_ok=True)
    if not runtime.encrypted_mode():
        # 加密库的明文升级前快照无意义（读不出 schema），备份由 F 片接管
        create_pre_upgrade_backup(_DB, config.data_dir / "backups", _SCHEMA_VERSION)
    conn = _connect_raw()
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS sessions ("
            "id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '新会话',"
            "created_at REAL NOT NULL, updated_at REAL NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS messages ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT,"
            "session_id TEXT NOT NULL, role TEXT NOT NULL,"
            "content TEXT NOT NULL DEFAULT '', image TEXT, explanation_json TEXT, ts REAL NOT NULL)"
        )
        try:
            conn.execute("ALTER TABLE messages ADD COLUMN explanation_json TEXT")
        except OPERATIONAL_ERRORS:
            pass
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS archives ("
            "id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '归档',"
            "created_at REAL NOT NULL, message_count INTEGER NOT NULL DEFAULT 0,"
            "messages_json TEXT NOT NULL DEFAULT '[]',"
            "persona_id TEXT NOT NULL DEFAULT 'default')"
        )
        try:
            conn.execute("ALTER TABLE archives ADD COLUMN persona_id TEXT NOT NULL DEFAULT 'default'")
        except OPERATIONAL_ERRORS:
            pass
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_archives_created ON archives(created_at)"
        )
        # 确保单一会话 'current' 始终存在
        now = time.time()
        conn.execute(
            "INSERT OR IGNORE INTO sessions (id, title, created_at, updated_at) VALUES (?,?,?,?)",
            (CURRENT_SESSION_ID, "新会话", now, now),
        )
        mark_schema_current(conn, _SCHEMA_VERSION)
        conn.commit()
    finally:
        conn.close()


# ---- 数据访问（内部同步实现，外部经 async 包装）----

def _get_messages_sync(session_id: str, *, with_ids: bool = False,
                       resolved: bool = False, request_rows: tuple[int, int] | None = None,
                       tail_only: bool = False) -> list[dict] | None:
    if not resolved:
        session_id = session_storage_id(session_id)
    conn = _connect()
    try:
        _ensure_session(conn, session_id)
        conn.commit()
        exists = conn.execute("SELECT 1 FROM sessions WHERE id=?", (session_id,)).fetchone()
        if exists is None:
            return None
        query = "SELECT id, role, content, image, explanation_json, ts FROM messages WHERE session_id=?"
        if request_rows is not None:
            rows = conn.execute(query + " AND id IN (?,?) ORDER BY id", (session_id, *request_rows))
        elif tail_only:
            rows = reversed(conn.execute(query + " ORDER BY id DESC LIMIT 2", (session_id,)).fetchall())
        else:
            rows = conn.execute(query + " ORDER BY id", (session_id,))
        result = []
        for r in rows:
            try:
                explanation = json.loads(r["explanation_json"]) if r["explanation_json"] else None
            except (json.JSONDecodeError, TypeError):
                explanation = None
            result.append({
                **({"id": r["id"]} if with_ids else {}),
                "role": r["role"], "content": r["content"], "image": r["image"],
                "explanation": explanation, "ts": r["ts"],
            })
        return result
    finally:
        conn.close()


def _message_count_sync(session_id: str) -> int:
    """当前会话的消息条数（用于判断是否该建议归档）。"""
    session_id = session_storage_id(session_id)
    conn = _connect()
    try:
        _ensure_session(conn, session_id)
        conn.commit()
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM messages WHERE session_id=?", (session_id,)
        ).fetchone()
        return int(row["c"]) if row else 0
    finally:
        conn.close()


def _append_sync(session_id: str, messages: list[dict]) -> bool:
    return _write_rows(session_storage_id(session_id), messages) is not None


def _write_rows(session_id: str, messages: list[dict], replace_id: int = 0) -> int | None:
    """Write to the already resolved session. A failed replacement leaves the old row intact."""
    conn = _connect()
    try:
        _ensure_session(conn, session_id)
        row = conn.execute("SELECT title FROM sessions WHERE id=?", (session_id,)).fetchone()
        if row is None:
            return None
        if replace_id:
            deleted = conn.execute(
                "DELETE FROM messages WHERE id=? AND session_id=? AND role='bot' "
                "AND id=(SELECT max(id) FROM messages WHERE session_id=?)",
                (replace_id, session_id, session_id),
            )
            if deleted.rowcount != 1:
                return None
        last_id = 0
        for m in messages:
            cursor = conn.execute(
                "INSERT INTO messages (session_id, role, content, image, explanation_json, ts) VALUES (?,?,?,?,?,?)",
                (
                    session_id, m.get("role", ""), m.get("content", ""), m.get("image"),
                    json.dumps(m["explanation"], ensure_ascii=False) if m.get("explanation") else None,
                    m.get("ts", time.time()),
                ),
            )
            last_id = cursor.lastrowid
        # 标题：取第一条用户消息前 20 字
        if row["title"] == "新会话":
            for m in messages:
                if m.get("role") == "user" and m.get("content", "").strip():
                    t = m["content"].strip().replace("\n", " ")
                    conn.execute("UPDATE sessions SET title=?, updated_at=? WHERE id=?", (t[:20], time.time(), session_id))
                    break
            else:
                conn.execute("UPDATE sessions SET updated_at=? WHERE id=?", (time.time(), session_id))
        else:
            conn.execute("UPDATE sessions SET updated_at=? WHERE id=?", (time.time(), session_id))
        conn.commit()
        return last_id
    finally:
        conn.close()


# ---- 截断（NP-08 消息重发最小切片：只对 current 会话，删 keep_count 之后的消息）----

def _truncate_sync(session_id: str, keep_count: int) -> int | None:
    """保留会话前 keep_count 条消息，删除其余。

    返回删除条数；会话不存在返回 None；keep_count 越界（<0 或 > 条数）抛 ValueError。
    注意：被删消息此前已被感知层提取的记忆/事实不回滚（拍板语义，v1 不做事实回滚）。
    """
    if keep_count < 0:
        raise ValueError("keep_count 不能为负")
    session_id = session_storage_id(session_id)
    conn = _connect()
    try:
        _ensure_session(conn, session_id)
        conn.commit()
        rows = conn.execute(
            "SELECT id, role, ts FROM messages WHERE session_id=? ORDER BY id ASC", (session_id,)
        ).fetchall()
        if rows is None:
            return None
        total = len(rows)
        if keep_count > total:
            raise ValueError(f"keep_count={keep_count} 超过现有消息数 {total}")
        if keep_count == total:
            return 0
        from ..core.persona_profiles import scoped_user_id
        from ..core.session_turns import truncate

        profile_id = session_id.partition("::persona::")[2] or "default"
        truncate(scoped_user_id(profile_id=profile_id), rows, keep_count)
        cutoff = rows[keep_count]["id"]
        cur = conn.execute(
            "DELETE FROM messages WHERE session_id=? AND id >= ?", (session_id, cutoff)
        )
        if not keep_count:
            conn.execute("UPDATE sessions SET title='新会话' WHERE id=?", (session_id,))
        conn.execute("UPDATE sessions SET updated_at=? WHERE id=?", (time.time(), session_id))
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


# ---- 重命名（NP-03：自动命名撞车后的可导航性兜底）----

def _rename_sync(session_id: str, title: str) -> bool:
    """重命名：session_id='current' 改当前会话标题，否则视为归档 id 改归档标题。

    自定义标题上限 60 字（与自动标题的 20 字上限区分）。
    返回是否有行被更新；标题为空属于调用方（API 层）校验失误，防御性返回 False。
    """
    title = (title or "").strip()[:60]
    if not title:
        return False
    conn = _connect()
    try:
        if session_id == CURRENT_SESSION_ID:
            cur = conn.execute(
                "UPDATE sessions SET title=?, updated_at=? WHERE id=?",
                (title, time.time(), session_storage_id(session_id)),
            )
        else:
            cur = conn.execute("UPDATE archives SET title=? WHERE id=?", (title, session_id))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


# ---- 归档（单一会话模式下，会话结束 → 打包存入 archives）----

def _archive_current_sync() -> dict | None:
    """把当前会话（id='current'）的所有消息打包归档，并清空当前会话。

    返回归档信息；若当前会话无消息则返回 None（不产生空归档）。
    """
    persona_id = active_id()
    session_id = session_storage_id(CURRENT_SESSION_ID)
    conn = _connect()
    try:
        _ensure_session(conn, session_id)
        rows = conn.execute(
            "SELECT role, content, image, explanation_json, ts FROM messages"
            " WHERE session_id=? ORDER BY id ASC",
            (session_id,),
        ).fetchall()
        if not rows:
            return None
        msgs = []
        for r in rows:
            try:
                explanation = json.loads(r["explanation_json"]) if r["explanation_json"] else None
            except (json.JSONDecodeError, TypeError):
                explanation = None
            msgs.append({
                "role": r["role"], "content": r["content"], "image": r["image"],
                "explanation": explanation, "ts": r["ts"],
            })
        # 归档标题：取第一条用户消息前 20 字
        title = "归档"
        for m in msgs:
            if m.get("role") == "user" and (m.get("content") or "").strip():
                title = m["content"].strip().replace("\n", " ")[:20]
                break
        aid = uuid.uuid4().hex[:12]
        now = time.time()
        conn.execute(
            "INSERT INTO archives (id, title, created_at, message_count, messages_json, persona_id) VALUES (?,?,?,?,?,?)",
            (aid, title, now, len(msgs), json.dumps(msgs, ensure_ascii=False), persona_id),
        )
        conn.execute("DELETE FROM messages WHERE session_id=?", (session_id,))
        conn.execute(
            "UPDATE sessions SET title='新会话', updated_at=? WHERE id=?",
            (now, session_id),
        )
        conn.commit()
        return {"id": aid, "title": title, "created_at": now, "message_count": len(msgs)}
    finally:
        conn.close()


def _list_archives_sync() -> list[dict]:
    persona_id = active_id()
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id, title, created_at, message_count FROM archives WHERE persona_id=? ORDER BY created_at DESC",
            (persona_id,),
        ).fetchall()
        return [
            {
                "id": r["id"],
                "title": r["title"],
                "created_at": r["created_at"],
                "message_count": r["message_count"],
            }
            for r in rows
        ]
    finally:
        conn.close()


def _get_archive_sync(archive_id: str) -> dict | None:
    persona_id = active_id()
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT id, title, created_at, message_count, messages_json FROM archives WHERE id=? AND persona_id=?",
            (archive_id, persona_id),
        ).fetchone()
        if row is None:
            return None
        try:
            msgs = json.loads(row["messages_json"])
        except (json.JSONDecodeError, TypeError):
            msgs = []
        return {
            "id": row["id"],
            "title": row["title"],
            "created_at": row["created_at"],
            "message_count": row["message_count"],
            "messages": msgs,
        }
    finally:
        conn.close()


# 归档搜索：单次返回上限 + 查询词长度上限，避免超长/泛词一次拉回大量数据
_SEARCH_LIMIT = 50
_SEARCH_QUERY_MAX = 200
_SEARCH_PREVIEW_CHARS = 80


def _search_archives_sync(q: str) -> list[dict]:
    """按关键词搜索归档（标题 + 消息内容，LIKE 大小写不敏感），返回「列表摘要」。

    只返回列表展示所需字段（id/title/created_at/message_count/preview），
    不含完整 messages_json，点进详情再走 get_archive 拉完整内容，避免
    归档多或搜索词泛时一次拉回大量数据。带 limit + 查询词长度上限。
    """
    q = q.strip()
    if not q:
        return []
    if len(q) > _SEARCH_QUERY_MAX:
        q = q[:_SEARCH_QUERY_MAX]
    # LIKE 中的 % 和 _ 是通配符；搜索框应按用户输入的字面内容匹配。
    escaped = q.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")
    pattern = f"%{escaped}%"
    persona_id = active_id()
    conn = _connect()
    try:
        # 标题命中：直接 LIKE 匹配
        title_rows = conn.execute(
            "SELECT id, title, created_at, message_count, messages_json"
            " FROM archives WHERE persona_id=? AND title COLLATE NOCASE LIKE ? ESCAPE '\\'"
            " ORDER BY created_at DESC LIMIT ?",
            (persona_id, pattern, _SEARCH_LIMIT),
        ).fetchall()
        # 内容命中：messages_json 是 JSON 文本，同样用 LIKE 匹配其字符串形式
        content_rows = conn.execute(
            "SELECT id, title, created_at, message_count, messages_json"
            " FROM archives WHERE persona_id=? AND messages_json COLLATE NOCASE LIKE ? ESCAPE '\\'"
            " ORDER BY created_at DESC LIMIT ?",
            (persona_id, pattern, _SEARCH_LIMIT),
        ).fetchall()
        # 按 id 去重（标题与内容可能同时命中），保持 created_at 降序
        seen: dict[str, dict] = {}
        for r in title_rows + content_rows:
            if r["id"] in seen:
                continue
            seen[r["id"]] = {
                "id": r["id"],
                "title": r["title"],
                "created_at": r["created_at"],
                "message_count": r["message_count"],
                "preview": _preview_for(r["messages_json"], q),
            }
        results = sorted(seen.values(), key=lambda d: d["created_at"], reverse=True)
        return results[:_SEARCH_LIMIT]
    finally:
        conn.close()


def _preview_for(messages_json: str, q: str) -> str:
    """从 messages_json 里抽一段含命中词的摘要文本（供列表展示）。"""
    try:
        msgs = json.loads(messages_json)
    except (json.JSONDecodeError, TypeError):
        return ""
    # 优先取第一条「内容命中 q」的消息文本，其次取第一条非空消息文本
    hit = ""
    for m in msgs:
        content = (m.get("content") or "").strip()
        if not content:
            continue
        if q.lower() in content.lower():
            hit = content
            break
        if not hit:
            hit = content
    # 截取命中词附近的一段，避免超长
    low = hit.lower().find(q.lower())
    if low >= 0:
        start = max(0, low - _SEARCH_PREVIEW_CHARS // 2)
        hit = hit[start:start + _SEARCH_PREVIEW_CHARS]
        if start > 0:
            hit = "…" + hit
        if len(hit) >= _SEARCH_PREVIEW_CHARS:
            hit = hit + "…"
    else:
        hit = hit[:_SEARCH_PREVIEW_CHARS]
    return hit


# ---- 异步对外接口 ----

async def get_messages(session_id: str, *, with_ids: bool = False,
                       resolved: bool = False, request_rows: tuple[int, int] | None = None,
                       tail_only: bool = False) -> list[dict] | None:
    async with _lock:
        return await asyncio.to_thread(_get_messages_sync, session_id, with_ids=with_ids, resolved=resolved,
                                       request_rows=request_rows, tail_only=tail_only)


async def save_chat_message(session_id: str, message: dict, *, replace_id: int = 0) -> int:
    """Return the exact row ID without racing a subsequent append."""
    async with _lock:
        row_id = await asyncio.to_thread(_write_rows, session_id, [message], replace_id)
    if not row_id:
        raise ValueError("会话已变化，请刷新会话")
    return row_id


async def message_count(session_id: str) -> int:
    """当前会话消息条数（判断是否该建议归档）。"""
    async with _lock:
        return await asyncio.to_thread(_message_count_sync, session_id)


async def append_messages(session_id: str, messages: list[dict]) -> bool:
    async with _lock:
        return await asyncio.to_thread(_append_sync, session_id, messages)


async def rename_session(session_id: str, title: str) -> bool:
    async with _lock:
        return await asyncio.to_thread(_rename_sync, session_id, title)


async def truncate_session(session_id: str, keep_count: int) -> int | None:
    async with _lock:
        return await asyncio.to_thread(_truncate_sync, session_id, keep_count)


def _append_proactive_sync(session_id: str, text: str, image: str | None = None) -> bool:
    """追加一条 bot 主动消息（content+image 幂等，支持主动发图）。"""
    session_id = session_storage_id(session_id)
    conn = _connect()
    try:
        _ensure_session(conn, session_id)
        row = conn.execute("SELECT title FROM sessions WHERE id=?", (session_id,)).fetchone()
        if row is None:
            return False
        # 幂等去重：主动消息可能因「SSE 首帧推送 + 队列残留」重复到达，
        # 若当前会话最后一条 bot 消息内容相同，则跳过本次落库，避免出现两条相同气泡。
        last = conn.execute(
            "SELECT content, image FROM messages WHERE session_id=? ORDER BY id DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        if last and last["content"] == text and (last["image"] or None) == (image or None):
            return False
        conn.execute(
            "INSERT INTO messages (session_id, role, content, image, ts) VALUES (?,?,?,?,?)",
            (session_id, "bot", text, image, time.time()),
        )
        conn.execute("UPDATE sessions SET updated_at=? WHERE id=?", (time.time(), session_id))
        conn.commit()
        return True
    finally:
        conn.close()


async def append_proactive_message(session_id: str, text: str, image: str | None = None) -> bool:
    """幂等追加一条 bot 主动消息（走 async 锁，不阻塞事件循环）。"""
    async with _lock:
        return await asyncio.to_thread(_append_proactive_sync, session_id, text, image)


def _clear_current_sync(session_id: str) -> int:
    """清空当前会话的全部消息（不归档、不保留）。返回删除条数。

    用于「彻底失忆/重新开始」：重置时不需要像归档那样把对话存进 archives，
    而是直接把当前气泡连同标题一起抹掉，让会话回到全新空白态。
    """
    conn = _connect()
    try:
        _ensure_session(conn, session_id)
        cur = conn.execute(
            "DELETE FROM messages WHERE session_id=?", (session_id,)
        )
        deleted = cur.rowcount
        now = time.time()
        conn.execute(
            "UPDATE sessions SET title='新会话', updated_at=? WHERE id=?",
            (now, session_id),
        )
        conn.commit()
        return int(deleted)
    finally:
        conn.close()


async def clear_current(*, persona_id: str | None = None) -> int:
    """在等锁和切到工作线程之前绑定目标，避免重置途中切换人格。"""
    session_id = session_storage_id(CURRENT_SESSION_ID, profile_id=persona_id)
    async with _lock:
        return await asyncio.to_thread(_clear_current_sync, session_id)


def _delete_archives_sync(persona_id: str) -> int:
    """删除某人格的全部归档，返回删除条数（供「彻底清除」深度模式调用）。"""
    conn = _connect()
    try:
        cur = conn.execute("DELETE FROM archives WHERE persona_id=?", (persona_id,))
        conn.commit()
        return max(0, int(cur.rowcount or 0))
    finally:
        conn.close()


async def delete_archives(persona_id: str) -> int:
    """删除某人格的全部归档（走 async 锁，不阻塞事件循环）。"""
    async with _lock:
        return await asyncio.to_thread(_delete_archives_sync, persona_id)


async def archive_current() -> dict | None:
    """归档当前会话（打包消息存入 archives，清空当前会话）。无消息返回 None。"""
    async with _lock:
        return await asyncio.to_thread(_archive_current_sync)


async def list_archives() -> list[dict]:
    async with _lock:
        return await asyncio.to_thread(_list_archives_sync)


async def get_archive(archive_id: str) -> dict | None:
    async with _lock:
        return await asyncio.to_thread(_get_archive_sync, archive_id)


async def search_archives(q: str) -> list[dict]:
    """按关键词搜索归档（标题 + 内容），返回摘要列表（不含完整消息）。"""
    async with _lock:
        return await asyncio.to_thread(_search_archives_sync, q)


def init() -> None:
    """显式初始化入口（幂等；_connect 也会自动确保）。"""
    global _initialized
    if _initialized:
        return
    with _init_lock:
        if not _initialized:
            _init()
            _initialized = True
