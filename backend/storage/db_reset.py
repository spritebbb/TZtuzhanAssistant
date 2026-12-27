# -*- coding: utf-8 -*-
"""L1 重置执行器：把 ``bot.db`` 重新落成一份干净的 v51 基线库。

Phase 1 Slice 1.3a 从 ``userdb.reset()`` 里抽出。抽出的理由不是「函数太长」，
而是它**必须拥有连接**：先关连接、删文件、再开新连接、补 PRAGMA、跑基线 DDL。
这段逻辑和 ``DatabaseGateway`` 的职责是同一件事（连接生命周期），留在门面里
就只能靠 ``db._conn = ...`` 这类越界赋值实现，门面也就永远瘦不下来。

两条路径与原实现逐条对齐：

1. **删文件重建**（正常路径）：删掉 ``bot.db`` → 新连接 → 基线 DDL + 迁移台账；
2. **就地清表**（降级路径）：文件被别的进程占用（Windows ``WinError 32``／
   ``PermissionError``）时删不掉，退化为「按注册表把每张表 DELETE 一遍」。

第 2 条的表清单来自 ``reset_registry``（不再手抄一份 80 表元组）：
任一仓储登记的 ``TableSpec`` 都会被清到，新增表忘了同步清单这类「重置留残渣」
问题从此结构性消失。

层约束：本模块属于 L1，可依赖 L0（backend.foundation）、storage 自身与
``backend.maintenance.schema_backup``（后者与 ``db_gateway`` 是同一既有口径）；
不得导入 ``backend.repositories``（注册表已由调用方 import 时填好）与
``backend.api`` / ``backend.orchestration``。
"""
from __future__ import annotations

import time
from typing import Iterable

from ..foundation.reset_registry import reset_registry
from ..maintenance.schema_backup import mark_schema_current
from . import runtime
from .connect import connect_database
from .db_gateway import DatabaseGateway
from .restore_guard import withdrawing
from .migrations import (
    SCHEMA_VERSION,
    enable_wal,
    load_baseline_sql,
    mark_baseline_applied,
)

__all__ = ["reset_database", "registered_tables"]

#: 删文件失败时的重试次数与间隔（Windows 上杀毒/索引器会短暂持有句柄）。
_UNLINK_ATTEMPTS = 3
_UNLINK_BACKOFF = 0.3


def registered_tables() -> list[str]:
    """注册表里登记过的全部表名（降级清表路径用）。

    调用方必须是**已经 import 过** ``backend.repositories`` 的模块（``userdb``
    就是），否则注册表里是空的——这里不 import 仓储包，避免 storage 反向依赖 L1
    的仓储包。
    """
    return list(reset_registry.table_names())


def reset_database(gw: DatabaseGateway,
                   tables: Iterable[str] | None = None) -> None:
    """把网关指向的库重置成一份干净的基线库（连接、锁、加密态都由网关决定）。

    ``tables`` 不给时读 ``reset_registry``；给了就按给定列表清（测试夹具用）。
    """
    with gw._lock, withdrawing(gw.data_dir):
        # 先确保库能打开（与惰性化之前的旧语义一致：reset 先碰一次连接，锁定/
        # 加密态由网关判定并抛错），再关连接准备重建。
        gw._ensure_connected()
        # 事务深度归零：重置之后旧事务的提交/回滚不再作用到新连接上。
        gw._tx_depth = 0
        if gw._conn is not None:
            try:
                gw._conn.execute("PRAGMA busy_timeout = 5000")
                gw._conn.commit()
            finally:
                gw._conn.close()
                gw._conn = None

        path = gw.db_path
        deleted = False
        for _ in range(_UNLINK_ATTEMPTS):
            try:
                path.unlink()
                deleted = True
                break
            except FileNotFoundError:
                # 从来没建过库文件（未连接过的网关）：等同「删成功」，走建表路径。
                deleted = True
                break
            except PermissionError:
                time.sleep(_UNLINK_BACKOFF)

        # 就地重建连接：加密模式沿用当前 MK（reset 不退出加密态）
        conn = connect_database(
            path,
            check_same_thread=False,
            timeout=30.0,
            row_factory=True,
            encrypted_key=runtime.database_key_or_none(),
        )
        gw._conn = conn
        gw._template_fast_open = False
        conn.execute("PRAGMA busy_timeout = 5000")
        enable_wal(conn)
        conn.execute("PRAGMA synchronous = NORMAL")
        if deleted:
            # 基线脚本已含表、索引与级联触发器：一次 executescript 就够，
            # 再补迁移台账与 user_version，避免下次连接重复跑迁移。
            conn.executescript(load_baseline_sql())
            mark_baseline_applied(conn)
            mark_schema_current(conn, SCHEMA_VERSION)
        else:
            # 文件删不掉（被占用）时退化的清空路径：覆盖注册表里的全部表。
            for table in (tables if tables is not None else registered_tables()):
                conn.execute(f"DELETE FROM {table}")
        conn.commit()
