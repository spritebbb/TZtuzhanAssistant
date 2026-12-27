# -*- coding: utf-8 -*-
"""事实记忆生命周期：SQLite 是权威源，向量索引只是可重建的派生缓存。"""
from __future__ import annotations

from datetime import datetime

from ..foundation.events import FactMutated, event_bus
from ..repositories.memory_repo import memory_repo
from ..storage.db_gateway import gateway
from . import fact_sources, memory_salience
from .features import memory_expiry_gate
from .log import logger
from .userdb import delete_fact_cascade, resolve_fact_conflict, update_fact


class FactVersionConflict(RuntimeError):
    """发起操作时看到的事实已变化。"""


def _mutation_target(conn, user_id: str, fact_id: int, expected_version: str | None):
    # 网关的可重入锁覆盖进程内写者。SQLite 默认到第一条 DML 才开事务，
    # 这里在读版本前先取得写事务，避免跨连接检查与写入之间的窗口。
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    row = memory_repo.get_fact(user_id, fact_id)
    if row and expected_version is not None and memory_salience.fact_version(row) != expected_version:
        raise FactVersionConflict("记忆已发生变化")
    return row


def _still_expired(user_id: str, row: dict, now: datetime) -> bool:
    if row["pinned"] or row["status"] != "active":
        return False
    deadline = row["expires_at"]
    if deadline is not None:
        return bool(deadline and deadline <= now.isoformat(timespec="seconds"))
    # 分层可能在候选扫描后已被重新评定。只复查这一条，沿用扫描的判定规则。
    return memory_expiry_gate() and row["id"] in memory_repo.policy_expired_ids(
        user_id, now=now, fact_id=row["id"]
    )


def _delete_vectors(user_id: str, fact_ids: list[int]) -> None:
    from .vector_store import delete as vec_delete

    failed = False
    for fact_id in fact_ids:
        try:
            vec_delete(user_id, "facts", fact_id)
        except Exception:
            failed = True
    if failed:
        logger.warning("[记忆生命周期] 向量删除失败，召回层将按 SQLite 状态阻断残留")


def _index_vector(user_id: str, fact_id: int, content: str) -> None:
    try:
        from .vector_store import index as vec_index

        vec_index(user_id, fact_id, content, "facts")
    except Exception:
        logger.warning("[记忆生命周期] 向量更新失败，后续迁移任务可从 SQLite 重建")


def _fact_content(user_id: str, fact_id: int) -> str:
    row = memory_repo.get_fact(user_id, fact_id)
    return str(row["content"]) if row else ""


def _record_correction_event(
    user_id: str, fact_id: int, *, action: str, old_content: str, new_content: str
) -> None:
    try:
        from .relationship_events import record_memory_corrected

        record_memory_corrected(
            user_id, fact_id, action=action,
            old_content=old_content, new_content=new_content,
        )
    except Exception:
        logger.warning("[记忆生命周期] memory_corrected 事件记录失败：fact_id={}", fact_id)


def delete_fact_everywhere(
    user_id: str, fact_id: int, *, expected_version: str | None = None,
    expired_at: datetime | None = None, require_recallable: bool = False,
) -> bool:
    """硬删除事实、依赖它的待确认候选及所有对应向量；事件库同步作废。"""
    from .relationship_events import invalidate_for_source

    with gateway.transaction() as conn:
        row = _mutation_target(conn, user_id, fact_id, expected_version)
        if row is None or (expired_at is not None and not _still_expired(user_id, row, expired_at)):
            return False
        if require_recallable and (
            row["pinned"] or fact_id not in memory_repo.recallable_fact_ids(user_id, [fact_id])
        ):
            return False
        old_content = row["content"]
        # 过期清理只处理到期事实，不把自然衰减当成用户主动撤销对话。
        targets = set()
        if expired_at is None:
            pending = conn.execute(
                "SELECT * FROM facts WHERE user_id=? AND conflicts_with_fact_id=? "
                "AND status='pending_confirmation'", (user_id, fact_id)
            ).fetchall()
            targets = fact_sources.retract(conn, user_id, [row, *pending])
        deleted_ids = delete_fact_cascade(user_id, fact_id)
        for deleted_id in deleted_ids:
            invalidate_for_source(user_id, "fact", deleted_id, commit=False)
    # 提交后才清理派生索引、发布事件；冲突路径无副作用。
    if not deleted_ids:
        return False
    fact_sources.purge_vectors(user_id, targets)
    for deleted_id in deleted_ids:
        try:
            from .pending_thoughts import forget_thoughts_for_source

            forget_thoughts_for_source(user_id, "fact", deleted_id)
        except Exception:
            logger.warning("[记忆生命周期] 心事级联清理失败：fact_id={}", deleted_id)
    _delete_vectors(user_id, deleted_ids)
    try:
        event_bus.publish(
            FactMutated(user_id=user_id, fact_id=fact_id, action="delete", content=old_content)
        )
    except Exception:
        logger.warning("[记忆生命周期] 事实删除事件发布失败：fact_id={}", fact_id)
    return True


def update_fact_everywhere(
    user_id: str, fact_id: int, content: str, *, expected_version: str | None = None,
) -> bool:
    """改写事实并重建向量；数据库同时作废基于旧内容的冲突候选。"""
    content = content.strip()[:100]
    with gateway.transaction() as conn:
        row = _mutation_target(conn, user_id, fact_id, expected_version)
        if row is None or not update_fact(user_id, fact_id, content):
            return False
        old_content = row["content"]
        targets = set()
        if old_content != content:
            targets = fact_sources.retract(conn, user_id, [row])
            # 纠正保留本地审计记录，但只允许最新值参与后续推理。
            conn.execute("UPDATE relationship_events SET object=?, payload_json='{}' "
                         "WHERE user_id=? AND source_type='fact' AND source_id=?",
                         (content, user_id, fact_id))
            conn.execute("UPDATE pending_thoughts SET status='dismissed', content='' "
                         "WHERE user_id=? AND source_type='fact' AND source_id=?",
                         (user_id, fact_id))
            conn.execute("UPDATE facts SET source_message_ids='[]' WHERE id=? AND user_id=?",
                         (fact_id, user_id))
            conn.execute("UPDATE memory_policy SET source_message_ids='[]' WHERE fact_id=? AND user_id=?",
                         (fact_id, user_id))
    fact_sources.purge_vectors(user_id, targets)
    _record_correction_event(
        user_id, fact_id,
        action="rewrite", old_content=old_content, new_content=content,
    )
    _delete_vectors(user_id, [fact_id])
    _index_vector(user_id, fact_id, content)
    return True


def resolve_fact_conflict_everywhere(
    user_id: str,
    fact_id: int,
    *,
    accept_new: bool,
) -> dict | None:
    """原子切换事实状态后同步索引；残留索引会被 SQLite 召回闸门拦截。"""
    old_content = _fact_content(user_id, fact_id)
    result = resolve_fact_conflict(user_id, fact_id, accept_new)
    if result is None:
        return None
    _record_correction_event(
        user_id, result["fact_id"],
        action="conflict_accept" if result["accepted"] else "conflict_keep",
        old_content=old_content, new_content=str(result.get("content") or ""),
    )
    if result["accepted"]:
        ids = [result["fact_id"]]
        if result["old_fact_id"] is not None:
            ids.append(result["old_fact_id"])
        _delete_vectors(user_id, ids)
        _index_vector(user_id, result["fact_id"], result["content"])
    else:
        _delete_vectors(user_id, [result["fact_id"]])
    return result
