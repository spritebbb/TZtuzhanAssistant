# -*- coding: utf-8 -*-
"""L1 版本化迁移包：schema 的唯一权威来源。

- ``v051_baseline.sql``：v51 完整 DDL（表 + 索引 + 4 个级联触发器），从
  ``backend/core/userdb.py`` 原样搬出；
- ``runner.py``：连接级 PRAGMA、``schema_migrations`` 台账、基线执行与幂等回填。

对外只暴露这四个入口 + 两个常量，其余（补列/回填细节）留在 runner 内部。
"""
from __future__ import annotations

from .runner import (
    BASELINE_FILENAME,
    BASELINE_NAME,
    BASELINE_PATH,
    SCHEMA_VERSION,
    apply_migrations,
    enable_wal,
    ensure_schema_migrations,
    load_baseline_sql,
    mark_baseline_applied,
)

__all__ = [
    "SCHEMA_VERSION",
    "BASELINE_NAME",
    "BASELINE_FILENAME",
    "BASELINE_PATH",
    "load_baseline_sql",
    "enable_wal",
    "ensure_schema_migrations",
    "mark_baseline_applied",
    "apply_migrations",
]
