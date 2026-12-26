# -*- coding: utf-8 -*-
"""M1 过期事实自然衰减：只清理到期且未固定的事实。"""
from __future__ import annotations

import asyncio
from datetime import datetime

from ..repositories.memory_repo import memory_repo
from ..storage.db_gateway import gateway
from . import fact_lifecycle, memory_salience
from .log import logger


def decay_expired_facts(user_id: str, *, now: datetime | None = None) -> list[int]:
    """物理删除已到期的 active 事实，返回成功删除的根事实 ID。

    选择条件与召回闸门保持一致：``expires_at <= now`` 即不再可召回。
    ``pinned=1`` 永远不会被自动衰减。实际删除统一走 fact_lifecycle，确保
    冲突候选、关系事件、pending thought 与向量缓存一起收敛。
    """
    now_dt = now or datetime.now()
    if now_dt.tzinfo is not None:
        now_dt = now_dt.astimezone().replace(tzinfo=None)
    moment = now_dt.isoformat(timespec="seconds")
    # 扫描和捕获版本使用同一个只读快照，释放后再逐条申请写事务。
    with gateway.transaction() as conn:
        if not conn.in_transaction:
            conn.execute("BEGIN")
        rows = conn.execute(
            "SELECT * FROM facts WHERE user_id = ? AND status = 'active' "
            "AND pinned = 0 AND expires_at IS NOT NULL AND expires_at <= ? "
            "ORDER BY id",
            (user_id, moment),
        ).fetchall()
        versions = {row["id"]: memory_salience.fact_version(row) for row in rows}
        policy_ids = sorted(memory_salience.policy_expired_ids(user_id, now=now_dt))
        for start in range(0, len(policy_ids), 500):
            for row in memory_repo.facts_with_policy(user_id, policy_ids[start:start + 500]):
                versions[row["id"]] = memory_salience.fact_version(row)

    deleted = []
    for fact_id, version in sorted(versions.items()):
        try:
            if fact_lifecycle.delete_fact_everywhere(
                user_id, fact_id, expected_version=version, expired_at=now_dt
            ):
                deleted.append(fact_id)
        except fact_lifecycle.FactVersionConflict:
            continue
    if deleted:
        logger.info("[事实衰减] {} 清理 {} 条过期事实", user_id, len(deleted))
    return deleted


async def decay_expired_facts_async(user_id: str) -> list[int]:
    """事件循环友好的清理入口。"""
    return await asyncio.to_thread(decay_expired_facts, user_id)
