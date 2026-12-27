# -*- coding: utf-8 -*-
"""L1 数据库网关：连接生命周期、事务边界与迁移触发点的唯一入口。

Phase 1 Slice 1.1 之前，这四件事全塞在 ``UserDB`` 里：惰性开库、迁移闸门、
金模板快开、事务提交/回滚。于是「谁能开库」和「业务怎么用库」绑死在一个类里，
任何进程内组件（后台任务、维护循环、未来的 repository）想拿连接只能 import
userdb。

本模块把连接所有权单独拿出来：``DatabaseGateway`` 拥有连接与锁，``UserDB``
退化为「借用网关的仓储门面」（``self._gateway``）。语义与旧实现逐条对齐：

- 惰性开库：首次 ``conn`` 访问才连；
- 迁移闸门期（``runtime.migration_gate_engaged()``）拒绝新连接，防止闸门窗口
  内后台任务重连写库把数据带进加密副本；
- 明文模式开库前先做升级前快照（``create_pre_upgrade_backup``），加密模式由
  F 片接管（对 SQLCipher 文件做 SQLite 备份只会得到「非数据库」错误）；
- 金模板快开：``rebind_data_dir`` 从已含 v51 的模板库拷出 ``bot.db`` 时置位，
  下次连接只补连接级 PRAGMA，跳过整套迁移（测试里这是主要耗时）；
- 关闭后惰性重连（应用锁解锁后用同一条路径恢复）。

线程模型：一把 ``RLock`` 守护连接与事务深度。事务按**深度计数**实现可重入——
只有最外层提交/回滚，内层``transaction()`` 嵌套不会提前把半截事务落盘。

层约束：本模块属于 L1，可依赖 L0（backend.foundation）与 storage 自身；不得
导入 ``backend.api`` / ``backend.repositories`` / ``backend.orchestration``。
"""
from __future__ import annotations

import sqlite3
import shutil
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator

from ..core.config import config
from ..maintenance.schema_backup import create_pre_upgrade_backup
from .connect import connect_database
from .restore_guard import require_live_root, withdrawing
from .migrations import SCHEMA_VERSION, apply_migrations, enable_wal

__all__ = ["DatabaseGateway", "gateway"]


class DatabaseGateway:
    """拥有一个 SQLite 连接的网关（每个实例一把锁、一条连接）。

    ``data_dir_provider`` 默认读全局 ``config.data_dir``；测试可传入自己的
    provider 拿到与全局配置解耦的独立网关（``UserDB()`` 就是这么用的）。
    """

    def __init__(self, data_dir_provider: Callable[[], Path] | None = None) -> None:
        # 写锁：pipeline 按用户串行，但 daily/profile/mood/greeting/agent 等
        # 模块也直接写同一连接，统一加锁避免并发写竞态
        self._lock = threading.RLock()
        # P3-04 E：连接惰性化——加密模式下应用锁定时 MK 不在内存，库要等
        # 解锁后首次访问才打开（明文模式行为与惰性化前一致：首次访问即连）。
        self._conn: sqlite3.Connection | None = None
        # 金模板快开：rebind_data_dir 从一份已含 v51 schema 的库拷出 bot.db 时
        # 置位，下次连接只补连接级 PRAGMA，跳过整套迁移。
        self._template_fast_open = False
        # 事务嵌套深度：0=无事务，1=最外层（提交/回滚由它负责）
        self._tx_depth = 0
        self._withdrawals: set[str] = set()
        self._data_dir_provider: Callable[[], Path] = (
            data_dir_provider if data_dir_provider is not None else (lambda: config.data_dir)
        )

    # ---- 路径 ----
    @property
    def data_dir(self) -> Path:
        """当前数据目录（每次都问 provider，测试改 config 后立即生效）。"""
        return Path(self._data_dir_provider())

    @property
    def db_path(self) -> Path:
        """当前 ``bot.db`` 路径。"""
        return self.data_dir / "bot.db"

    @property
    def template_fast_open(self) -> bool:
        """是否处于金模板快开态（下一次连接跳过迁移）。"""
        return self._template_fast_open

    # ---- 连接 ----
    @property
    def conn(self) -> sqlite3.Connection:
        """当前连接（首次访问触发惰性开库；锁定+加密态抛 DatabaseLockedError）。"""
        # P3-4：取连接与惰性建连在同一把锁内完成——close()（锁端点并发）可能
        # 在两步之间把 _conn 置 None，无锁缝隙会拿到已关闭连接或竞态重连。
        with self._lock:
            self._ensure_connected()
            if self._conn is None:
                from .runtime import DatabaseLockedError

                raise DatabaseLockedError("数据库连接已关闭（应用锁定中）")
            return self._conn

    def _ensure_connected(self) -> None:
        if self._conn is not None:
            return
        with self._lock:
            if self._conn is not None:
                return
            from . import runtime

            # P3-04 E 迁移门收口：闸门期（enable/备份的一致快照窗口）不许开
            # 新连接，否则闸门后才该有的数据会被带进加密副本。
            if runtime.migration_gate_engaged():
                raise RuntimeError("迁移闸门期：数据库连接暂不可用（稍后重试）")
            key = runtime.database_key_or_none()
            data_dir = self.data_dir
            require_live_root(data_dir)
            data_dir.mkdir(parents=True, exist_ok=True)
            path = data_dir / "bot.db"
            # 先判断再连：connect_database 会顺手建出空库文件，连完再判断就永远
            # 为真，模板拷贝失败时会被误当成「已含 schema 的库」跳过建表。
            template_fast_open = self._template_fast_open and path.exists()
            if key is None:
                # 明文模式维持升级前快照语义；加密库的备份由 F 片接管，
                # 明文快照流程对 SQLCipher 文件只会得到「非数据库」错误。
                create_pre_upgrade_backup(path, data_dir / "backups", SCHEMA_VERSION)
            self._conn = connect_database(
                path, check_same_thread=False, timeout=30.0, row_factory=True,
                encrypted_key=key,
            )
            if template_fast_open:
                # 金模板已是 v51 最终形态：只补连接级 PRAGMA，不跑建表/ALTER。
                self._conn.execute("PRAGMA busy_timeout = 5000")
                enable_wal(self._conn)
                self._conn.execute("PRAGMA synchronous = NORMAL")
                self._template_fast_open = False
            else:
                apply_migrations(self._conn)

    # ---- 使用面 ----
    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        """读上下文：持锁 + 保证已连接，yield 当前连接（不提交、不回滚）。"""
        with self._lock:
            self._ensure_connected()
            yield self.conn

    def withdraw_backups(self, user_id: str) -> None:
        """Mark the current write. Nested repositories share the outer commit."""
        with self._lock:
            if not self._tx_depth:
                raise RuntimeError("撤销备份必须在写事务内")
            self._withdrawals.add(user_id)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """写事务上下文：最外层退出时提交，异常时回滚；嵌套层不提交。

        深度计数保证嵌套语义：内层退出什么都不做（外层还握着事务），内层抛错
        则异常继续上抛，由最外层回滚整段。回滚失败（连接已被关闭等）不覆盖
        原始异常。
        """
        with self._lock:
            self._ensure_connected()
            conn = self.conn
            self._tx_depth += 1
            try:
                yield conn
                if self._tx_depth == 1:
                    if self._withdrawals:
                        with withdrawing(self.data_dir, self._withdrawals):
                            conn.commit()
                    else:
                        conn.commit()
            except BaseException:
                if self._tx_depth == 1:
                    try:
                        conn.rollback()
                    except Exception:  # noqa: BLE001 - 别覆盖真正的失败原因
                        pass
                raise
            finally:
                self._tx_depth -= 1
                if not self._tx_depth:
                    self._withdrawals.clear()

    # ---- 生命周期 ----
    def close(self) -> None:
        """关闭并丢弃当前连接（应用锁锁定时由 runtime 调用；解锁后惰性重连）。"""
        with self._lock:
            self._tx_depth = 0
            if self._conn is not None:
                try:
                    self._conn.close()
                finally:
                    self._conn = None

    def rebind_data_dir(
        self,
        path: str | Path | None = None,
        *,
        template_db: str | Path | None = None,
    ) -> Path:
        """把库切到新数据目录（测试夹具用），可选从金模板库拷出一份 bot.db。

        - 先关掉当前连接，避免旧目录的连接被后续写入复用；
        - path 为 None 时沿用当前 ``data_dir``（不重复 rebind）；
        - template_db 是文件时：清掉目标目录里残留的 bot.db-wal/-shm（旧 WAL
          帧对不上新主库，SQLite 会直接报错），拷成 bot.db，并置金模板快开位。
        """
        with self._lock:
            self._tx_depth = 0
            if self._conn is not None:
                try:
                    self._conn.close()
                finally:
                    self._conn = None
            target_dir = (
                Path(config.rebind_data_dir(path)) if path is not None else Path(self.data_dir)
            )
            target_dir.mkdir(parents=True, exist_ok=True)
            template = Path(template_db) if template_db is not None else None
            if template is not None and template.is_file():
                for stale in ("bot.db-wal", "bot.db-shm"):
                    stale_path = target_dir / stale
                    if stale_path.exists():
                        stale_path.unlink()
                shutil.copyfile(template, target_dir / "bot.db")
                self._template_fast_open = True
            else:
                self._template_fast_open = False
            return target_dir


# 模块级单例：进程内默认库（userdb 的 ``db`` 复用它）。
gateway = DatabaseGateway()
