# -*- coding: utf-8 -*-
"""P3-05B 本地质量统计：只记必要统计，默认本地、可关可清。

契约（docs/Zcode技术指导.md P3-05 + 总纲批次 12）：

- 2026-09-30 观测账本合并后职责边界：**延迟与全链路事件流归 telemetry**
  （chat_completed.duration_bucket 等档位）；本表只记 telemetry 没有的
  三类质量细粒度计数——失败规则（rule_failure）、重复率命中（repetition）、
  语境来源选择（source_pick）——不复制聊天/日记正文当遥测；
- 临时轮（ephemeral）不写统计；用户可在设置里关闭（`experience_metrics_enabled`
  flag）与清理（按 user 清空）；
- 一次统计变化不自动改人格；问题候选交审，系统不以留存/依赖为目标自调参；
- 运行质量统计**不属于关系包**（不进 relationship_export），reset 清空。

Phase 1 Slice 1.2：``experience_metrics`` 的 SQL 搬进 ``ops_repo``（L1）。
"""
from __future__ import annotations

from datetime import datetime

from ..repositories.ops_repo import ops_repo
from .log import logger

KINDS: tuple[str, ...] = (
    "rule_failure",   # value=规则名
    "repetition",     # value=命中去重窗口
    "source_pick",    # value=来源 entry id
)
_MAX_RECENT = 200  # 每用户内存保留的最近计数窗（防止无限增长）


def enabled() -> bool:
    try:
        from .features import flag

        return flag("experience_metrics_enabled")
    except Exception:
        return False


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def record(user_id: str, kind: str, value: str, *, count: int = 1) -> bool:
    """记一条统计（计数聚合，不存正文）。kind 不在白名单/功能关闭时静默丢弃。"""
    if kind not in KINDS or not value:
        return False
    if not enabled():
        return False
    ops_repo.record_metric(
        user_id, kind, str(value)[:120], count=int(count),
        day=datetime.now().date().isoformat(), now=_now(),
    )
    return True


def summary(user_id: str, *, days: int = 30) -> list[dict]:
    """聚合计数（给质量面板复用既有入口；不含任何正文）。"""
    return ops_repo.metric_summary(
        user_id, cutoff_day=datetime.now().date().isoformat(), days=int(days),
    )


def clear_user(user_id: str) -> int:
    """用户主动清理：清空本人格全部统计。"""
    removed = ops_repo.clear_metrics(user_id)
    logger.info("[统计] 已清理 {} 的 {} 条统计", user_id, removed)
    return removed
