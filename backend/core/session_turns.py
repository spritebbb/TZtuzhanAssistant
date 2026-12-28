"""Bind a persisted session row to one model turn without copying the text.

The session database and the model database have independent row IDs. A retry
keeps its user row. Two equal messages in separate rows are separate turns.
"""
from __future__ import annotations

import json
from contextvars import ContextVar
from typing import NamedTuple
from uuid import uuid4

from ..storage.db_gateway import gateway
from . import fact_sources


class Source(NamedTuple):
    uid: str
    session: str
    ts: float
    row_id: int = 0
    replace_id: int = 0
    regenerate: bool = False


# A stream must resolve its own source even when another request has appended.
request_source: ContextVar[Source | tuple[str, str, float] | None] = ContextVar(
    "request_source", default=None
)


def current_source() -> Source | None:
    raw = request_source.get()
    return Source(*raw) if raw else None


def replacing() -> bool:
    source = current_source()
    return bool(source and source.replace_id)


def regenerating() -> bool:
    source = current_source()
    return bool(source and source.regenerate)


def previous_input(uid: str) -> str | None:
    """Read the exact input after the original plugin pass, if the turn started."""
    source = current_source()
    if not source or not source.regenerate:
        return None
    if uid != source.uid:
        raise fact_sources.WithdrawnContext
    with gateway.read() as conn:
        turn = lookup(conn, uid, {"id": source.row_id, "ts": source.ts})
        if not turn:
            return None
        row = conn.execute(
            "SELECT content FROM messages WHERE user_id=? AND id=? AND role='user'",
            (uid, turn["id"]),
        ).fetchone()
        if not row:
            raise fact_sources.WithdrawnContext
        return row[0]


def _check_tail(sessions, source: Source) -> None:
    rows = sessions.execute(
        "SELECT id,role FROM messages WHERE session_id=? ORDER BY id DESC LIMIT 2",
        (source.session,),
    ).fetchall()
    if [(r["id"], r["role"]) for r in rows] != [(source.replace_id, "bot"), (source.row_id, "user")]:
        raise fact_sources.WithdrawnContext


def _key(row) -> str:
    return f"session:turn:{row['id']}:{float(row['ts']).hex()}"


def _state(conn, uid, key):
    row = conn.execute("SELECT value FROM kv_store WHERE user_id=? AND key=?",
                       (uid, key)).fetchone()
    return json.loads(row[0]) if row else None


def lookup(conn, uid, source_row):
    return _state(conn, uid, _key(source_row))


def _put(conn, uid, key, value):
    conn.execute("INSERT OR REPLACE INTO kv_store(user_id,key,value) VALUES(?,?,?)",
                 (uid, key, json.dumps(value)))


def claim(db, uid: str, text: str) -> tuple[str, int, bool] | None:
    from ..session import store
    from .persona_profiles import active_user_id, session_storage_id

    source = current_source()
    if source is None:
        if not store._DB.is_file() or uid != active_user_id():
            return None
        session = session_storage_id(store.CURRENT_SESSION_ID)
    else:
        session, ts = source.session, source.ts
        if uid != source.uid:
            raise fact_sources.WithdrawnContext

    with gateway.transaction() as conn:
        sessions = store._connect()
        try:
            if source is None:
                row = sessions.execute(
                    "SELECT id,ts,role,content FROM messages WHERE session_id=? "
                    "ORDER BY id DESC LIMIT 1", (session,),
                ).fetchone()
                if not row or row["role"] != "user" or row["content"] != text:
                    return None
            else:
                if source.replace_id:
                    _check_tail(sessions, source)
                rows = sessions.execute(
                    "SELECT id,ts FROM messages WHERE session_id=? AND role='user' AND ts=? "
                    "AND (?=0 OR id=?)",
                    (session, ts, source.row_id, source.row_id),
                ).fetchall()
                if len(rows) != 1:
                    raise fact_sources.WithdrawnContext
                row = rows[0]
        finally:
            sessions.close()
        key = _key(row)
        old = _state(conn, uid, key)
        if old:
            # A forgotten turn cannot be reconstructed from the display archive.
            if not conn.execute("SELECT 1 FROM messages WHERE id=? AND user_id=? AND role='user'",
                                (old["id"], uid)).fetchone():
                raise fact_sources.WithdrawnContext
            return key, old["id"], True
        mid = db.add_message(uid, "user", text)
        _put(conn, uid, key, {"id": mid, "accepted": False})
        return key, mid, False


def accept(conn, uid, key, mid):
    """Claim a single learning result. A replacement may only update the reply."""
    state = _state(conn, uid, key)
    if not state or state["id"] != mid:
        raise fact_sources.WithdrawnContext
    if fact_sources._refs(conn, uid, "turn", mid):
        raise fact_sources.WithdrawnContext
    if state["accepted"]:
        return False
    _put(conn, uid, key, {"id": mid, "accepted": True})
    return True


def _drop_answer(conn, uid, mid, targets):
    refs = fact_sources._refs(conn, uid, "turn", mid)
    if refs:
        answer, first, second = refs
        conn.execute("DELETE FROM messages WHERE user_id=? AND id=? AND role='assistant'",
                     (uid, answer))
        conn.execute("DELETE FROM long_memory WHERE user_id=? AND id IN (?,?)",
                     (uid, first, second))
        targets.update({("lm", first), ("lm", second)})
        fact_sources._unlink(conn, uid, "turn", mid)


def _invalidate_context(conn, uid, targets):
    conn.execute("INSERT OR REPLACE INTO kv_store(user_id,key,value) VALUES(?,?,?)",
                 (uid, fact_sources._EPOCH, uuid4().hex))
    if conn.execute("DELETE FROM kv_store WHERE user_id=? AND key IN "
                    "('compact_summary','compact_cursor')", (uid,)).rowcount:
        targets.add(("summary", 0))


def replace_answer(conn, uid, mid):
    """Only retire the old answer inside the transaction inserting its successor."""
    from ..session import store

    source = current_source()
    if not source or not source.replace_id:
        return set()
    if uid != source.uid:
        raise fact_sources.WithdrawnContext
    sessions = store._connect()
    try:
        _check_tail(sessions, source)
    finally:
        sessions.close()
    targets = set()
    gateway.withdraw_backups(uid)
    _drop_answer(conn, uid, mid, targets)
    _invalidate_context(conn, uid, targets)
    return targets


def truncate(uid: str, rows, keep: int) -> None:
    """Remove only linked raw copies. Keep independently curated facts (v1)."""
    sources = [(_key(r), True) for r in rows[keep:] if r["role"] == "user"]
    if keep and rows[keep - 1]["role"] == "user" and rows[keep]["role"] == "bot":
        sources.append((_key(rows[keep - 1]), False))
    targets = set()
    with gateway.transaction() as conn:
        gateway.withdraw_backups(uid)
        for key, drop_user in sources:
            state = _state(conn, uid, key)
            if not state:
                continue  # No guessing from identical strings in legacy sessions.
            mid = state["id"]
            _drop_answer(conn, uid, mid, targets)
            if drop_user:
                conn.execute("DELETE FROM messages WHERE user_id=? AND id=? AND role='user'",
                             (uid, mid))
                fact_sources._unlink(conn, uid, "review", mid)
                conn.execute("DELETE FROM kv_store WHERE user_id=? AND key=?", (uid, key))
        _invalidate_context(conn, uid, targets)
    fact_sources.purge_vectors(uid, targets)
