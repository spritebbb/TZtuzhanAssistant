# -*- coding: utf-8 -*-
"""Schema upgrades create a consistent snapshot that can be restored offline."""
from __future__ import annotations

import sqlite3
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.maintenance.schema_backup import (
    create_pre_upgrade_backup,
    mark_schema_current,
    restore_sqlite_backup,
    schema_version,
)


def main() -> None:
    # ignore_cleanup_errors：Windows 下 SQLite 连接关闭后文件句柄偶发滞留
    # （杀软/索引器扫描新建库），会让 TemporaryDirectory 清理抛 WinError 32；
    # 该异常与被测逻辑无关，不应让版本守卫测试假红。
    with tempfile.TemporaryDirectory(prefix="tz_schema_backup_",
                                     ignore_cleanup_errors=True) as raw:
        root = Path(raw)
        database = root / "bot.db"
        conn = sqlite3.connect(database)
        conn.execute("CREATE TABLE marker (value TEXT NOT NULL)")
        conn.execute("INSERT INTO marker VALUES ('before-upgrade')")
        conn.commit()
        conn.close()

        snapshot = create_pre_upgrade_backup(database, root / "backups", 1)
        assert snapshot is not None and snapshot.is_file()
        assert snapshot.parent.parent == root / "backups"

        conn = sqlite3.connect(database)
        conn.execute("DELETE FROM marker")
        conn.execute("ALTER TABLE marker ADD COLUMN migrated INTEGER NOT NULL DEFAULT 1")
        mark_schema_current(conn, 1)
        conn.commit()
        assert schema_version(conn) == 1
        conn.close()

        # Current schemas do not generate redundant pre-upgrade snapshots.
        assert create_pre_upgrade_backup(database, root / "backups", 1) is None

        restored = restore_sqlite_backup(snapshot, root / "restore" / "bot.db")
        conn = sqlite3.connect(restored)
        assert schema_version(conn) == 0
        assert conn.execute("SELECT value FROM marker").fetchone()[0] == "before-upgrade"
        columns = [row[1] for row in conn.execute("PRAGMA table_info(marker)")]
        assert columns == ["value"]
        conn.close()

        try:
            restore_sqlite_backup(snapshot, restored)
        except FileExistsError:
            pass
        else:
            raise AssertionError("restore must never overwrite an existing database")

        # Integration smoke: importing each database owner upgrades an existing
        # v0 file only after snapshotting it.  The marker proves the backup is a
        # real pre-migration image rather than an empty placeholder.
        runtime = root / "runtime"
        runtime.mkdir()
        from backend.core.userdb import _SCHEMA_VERSION

        versions = {"bot.db": _SCHEMA_VERSION, "sessions.db": 1, "agent_tasks.db": 3}
        for name in versions:
            conn = sqlite3.connect(runtime / name)
            conn.execute("CREATE TABLE pre_upgrade_marker (value TEXT NOT NULL)")
            conn.execute("INSERT INTO pre_upgrade_marker VALUES (?)", (name,))
            conn.commit()
            conn.close()

        os.environ["TZTUZHAN_DATA_DIR"] = str(runtime)
        os.environ["MEMORY_V2"] = "0"
        os.environ["MEMORY_MEM0"] = "0"
        # P3-04 E 惰性化后 config 实例在 import 期就固化了 data_dir，此刻再改 env
        # 已经太晚（首次连接会去升级另一个库）；必须把权威路径指到本测试的
        # runtime 目录，下面的版本守卫断言的才是这里造出来的库。
        #
        # Slice 0.2 驳回 #2：**必须走 db.rebind_data_dir()**，不能只改
        # config.data_dir——
        #   1) rebind 会先关掉 conftest 夹具留下的连接。只改 config 的话
        #      `_ensure_connected()` 看到 _conn 非空直接返回，runtime/bot.db
        #      永远停在 v0（断言 0 == 51 的根因）；
        #   2) rebind 不带 template_db → `_template_fast_open` 为 False，
        #      首次连接才会跑完整 `_prepare_schema`，把 v0 库真升级到 v51
        #      并留下升级前快照。
        from backend.core.userdb import db
        from backend.session import store
        from backend.agent import session

        db.rebind_data_dir(runtime)

        # store / agent.session 的库路径是 import 期固化的模块常量（只改
        # config.data_dir 不会跟着走），且建表只在模块级 _initialized 为 False
        # 时执行一次。这里把两处一起指到本测试的 runtime 目录并清掉初始化位，
        # 否则 runtime/ 里造出来的 v0 库永远不会被打开升级、也就没有升级前快照。
        store._DB = runtime / "sessions.db"
        store._initialized = False
        session._DB = runtime / "agent_tasks.db"
        session._initialized = False

        # P3-04 E 惰性化：导入不再立即开库/升级，需显式触发首次连接
        # （升级前快照逻辑随首次连接执行，语义不变）
        db._ensure_connected()
        store.init()
        session._connect().close()

        for name, expected_version in versions.items():
            conn = sqlite3.connect(runtime / name)
            assert schema_version(conn) == expected_version
            if name == "bot.db":
                fact_columns = {row[1] for row in conn.execute("PRAGMA table_info(facts)")}
                assert {
                    "source_type", "source_message_ids", "confidence", "verified_at",
                    "expires_at", "pinned", "surface_policy",
                    "status", "conflicts_with_fact_id",
                } <= fact_columns
                tables = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    )
                }
                assert {
                    "activity_viewpoints", "activity_goals", "goal_progress",
                    "relationship_events", "artifacts", "future_letters",
                    "relationship_snapshots", "dual_perspectives",
                    "reunion_arcs",
                    "knowledge_opinions", "knowledge_opinion_sources",
                    "relationship_style_evidence", "memory_policy",
                    "memory_annotations", "first_occurrences",
                } <= tables
                # v6（M3.2 专注陪伴）：activities 复用计时字段，旧库自动补齐
                activity_columns = {row[1] for row in conn.execute("PRAGMA table_info(activities)")}
                assert {"planned_minutes", "remaining_seconds", "ends_at"} <= activity_columns
            conn.close()
            matches = list((runtime / "backups").glob(
                f"schema-{Path(name).stem}-v0-to-v{expected_version}-*/{name}"
            ))
            assert len(matches) == 1, f"missing pre-upgrade snapshot for {name}"
            conn = sqlite3.connect(matches[0])
            assert schema_version(conn) == 0
            assert conn.execute("SELECT value FROM pre_upgrade_marker").fetchone()[0] == name
            conn.close()

        from backend.maintenance.loop import backup
        periodic = backup()
        assert periodic is not None
        assert {path.name for path in periodic.glob("*.db")} == {
            "bot.db", "sessions.db", "agent_tasks.db",
        }

        # 用 db.close() 而不是 db.conn.close()：前者把 _conn 置回 None，
        # 后者留下一个「已关闭但仍非 None」的连接对象（下一次 .conn 会抛错）。
        db.close()

    print("[OK] schema upgrade snapshot + integrity check + conservative restore")


def test_main() -> None:
    """原生入口：验证库结构升级前快照、完整性校验与不覆盖的保守恢复。"""
    main()


if __name__ == "__main__":
    main()
