# -*- coding: utf-8 -*-
"""Phase 1 Slice 1.1 回归：L0 基础层 + L1 数据库网关。

覆盖两块新地基（都不依赖业务模块，故用例自己判自己）：

1. L0 ``backend/foundation/``：时间源（clock）、领域事件总线（events）、重置
   注册表（reset_registry）。这里守住三条契约——
   - ``override_now`` 钉死「现在」且可嵌套、退出后恢复；
   - 事件总线同步/异步分发都能送达到处理函数，``unsubscribe`` 之后不再收到，
     ``reset_for_test`` 清空订阅；
   - 注册表按表名唯一登记、可按域（owner）整批撤销。
   另外加一条静态守卫：L0 不得 import 任何上层（core/storage/api/...）。

2. L1 ``backend/storage/db_gateway.py``：连接所有权、读上下文、可重入事务、
   关闭安全、迁移台账。事务语义是本切片最容易回归的部分（嵌套层提前提交会
   让「回滚」变成假回滚），因此每个方向都单独断言。

每个用例自己建 ``DatabaseGateway(data_dir_provider=...)``，数据目录落在
``tmp_path`` 下——不碰真实 ``data/``，也不与模块级单例 ``db`` 抢连接。
"""
from __future__ import annotations

import ast
import asyncio
import sqlite3
from dataclasses import FrozenInstanceError
from datetime import date, datetime
from pathlib import Path

import pytest

from backend.foundation.clock import iso_now, now, override_now, reset_for_test, today
from backend.foundation.events import (
    EventBus,
    TurnStarted,
    UserResetRequested,
    event_bus,
)
from backend.foundation.reset_registry import ResetRegistry, TableSpec, reset_registry
from backend.storage.db_gateway import DatabaseGateway
from backend.storage.migrations import SCHEMA_VERSION

ROOT = Path(__file__).resolve().parents[1]
FOUNDATION_DIR = ROOT / "backend" / "foundation"

FORBIDDEN_FOUNDATION_IMPORTS = (
    "backend.core",
    "backend.storage",
    "backend.api",
    "backend.repositories",
    "backend.orchestration",
)


# ---------------------------------------------------------------- L0 静态守卫


def test_foundation_has_no_upper_layer_imports() -> None:
    """L0 硬约束：foundation 里的模块不得依赖任何上层包（含跨包相对导入）。"""
    violations: list[str] = []
    for path in sorted(FOUNDATION_DIR.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    for forbidden in FORBIDDEN_FOUNDATION_IMPORTS:
                        if alias.name == forbidden or alias.name.startswith(forbidden + "."):
                            violations.append(f"{path.name}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                if node.level and node.level >= 2:
                    # ``from ..x import y`` 已经跳出 foundation 包
                    violations.append(
                        f"{path.name}: {'.' * node.level}{node.module or ''}（越出 L0 包）"
                    )
                    continue
                module = node.module or ""
                for forbidden in FORBIDDEN_FOUNDATION_IMPORTS:
                    if module == forbidden or module.startswith(forbidden + "."):
                        violations.append(f"{path.name}: from {module} import ...")
    assert not violations, f"L0 foundation 出现了上层依赖：{violations}"


# ---------------------------------------------------------------- L0 时间源


def test_clock_override_nested_and_reset() -> None:
    before = now()
    pinned = datetime(2024, 5, 20, 8, 30, 0)
    with override_now(pinned):
        assert now() == pinned
        assert today() == date(2024, 5, 20)
        assert iso_now() == "2024-05-20T08:30:00"
        with override_now(datetime(2025, 1, 1, 0, 0, 0)):
            assert now().year == 2025
        # 内层退出恢复到外层覆盖值，而不是直接放行
        assert now() == pinned
    assert now() >= before
    reset_for_test()
    assert isinstance(now(), datetime)
    assert isinstance(today(), date)
    assert isinstance(iso_now(), str)


def test_clock_override_rejects_non_datetime() -> None:
    with pytest.raises(TypeError):
        with override_now("2024-05-20"):  # type: ignore[arg-type]
            pass


# ---------------------------------------------------------------- L0 事件总线


def test_event_bus_sync_dispatch_and_unsubscribe() -> None:
    bus = EventBus()
    seen: list[str] = []

    def on_turn(event: TurnStarted) -> str:
        seen.append(event.turn_id)
        return "handled"

    bus.subscribe(TurnStarted, on_turn)
    # 重复订阅同一函数只保留一份（幂等）
    bus.subscribe(TurnStarted, on_turn)
    assert bus.handler_count(TurnStarted) == 1

    assert bus.publish(TurnStarted(user_id="u1", turn_id="t1")) == ["handled"]
    assert seen == ["t1"]

    assert bus.unsubscribe(TurnStarted, on_turn) is True
    assert bus.publish(TurnStarted(user_id="u1", turn_id="t2")) == []
    assert seen == ["t1"]
    # 注销已注销的处理函数返回 False（不抛错）
    assert bus.unsubscribe(TurnStarted, on_turn) is False


def test_event_bus_async_dispatch() -> None:
    bus = EventBus()
    seen: list[str] = []

    async def handler(event: UserResetRequested) -> str:
        seen.append(event.user_id)
        return "async-ok"

    bus.subscribe(UserResetRequested, handler)
    results = asyncio.run(bus.publish_async(UserResetRequested(user_id="u9")))
    assert results == ["async-ok"]
    assert seen == ["u9"]

    # 同步 publish 遇到协程处理函数：不 await、不抛错，结果记 None
    assert bus.publish(UserResetRequested(user_id="u9")) == [None]
    assert seen == ["u9"]


def test_event_bus_reset_for_test() -> None:
    bus = EventBus()
    bus.subscribe(TurnStarted, lambda event: None)
    assert bus.handler_count() == 1
    bus.reset_for_test()
    assert bus.handler_count() == 0
    assert bus.publish(TurnStarted(user_id="x")) == []


def test_module_singletons_are_shared_instances() -> None:
    from backend.foundation import event_bus as bus_singleton
    from backend.foundation import reset_registry as registry_singleton

    assert isinstance(bus_singleton, EventBus)
    assert bus_singleton is event_bus
    assert isinstance(registry_singleton, ResetRegistry)
    assert registry_singleton is reset_registry


# ---------------------------------------------------------------- L0 重置注册表


def test_table_spec_is_frozen_with_expected_defaults() -> None:
    spec = TableSpec(name="messages")
    assert spec.scope == "per_user"
    assert spec.user_id_column == "user_id"
    assert spec.bundle_category == ""
    assert spec.owner == "core"
    with pytest.raises(FrozenInstanceError):
        spec.name = "other"  # type: ignore[misc]


def test_reset_registry_register_query_unregister() -> None:
    reg = ResetRegistry()
    reg.register(TableSpec(name="messages"))
    reg.register_many(
        [
            TableSpec(name="facts", bundle_category="memory"),
            TableSpec(name="job_runs", scope="global_", user_id_column=""),
        ]
    )
    assert reg.table_names() == ["facts", "job_runs", "messages"]
    assert len(reg) == 3
    assert "facts" in reg and "nope" not in reg

    facts = reg.get("facts")
    assert facts is not None and facts.bundle_category == "memory"
    assert reg.get("nope") is None
    assert [spec.name for spec in reg.bundle_specs()] == ["facts"]
    assert [spec.name for spec in reg.for_owner("core")] == ["facts", "job_runs", "messages"]

    # 同名重复登记以最后一次为准（幂等），不会产生两条
    reg.register(TableSpec(name="messages", owner="memory"))
    assert len(reg) == 3
    assert [spec.name for spec in reg.for_owner("memory")] == ["messages"]

    assert reg.unregister_owner("core") == 2
    assert reg.table_names() == ["messages"]
    assert reg.unregister_owner("core") == 0

    reg.reset_for_test()
    assert len(reg) == 0


# ---------------------------------------------------------------- L1 网关


def _make_gateway(tmp_path: Path) -> DatabaseGateway:
    """每个用例一条独立连接，数据目录钉在 tmp_path 下。"""
    return DatabaseGateway(data_dir_provider=lambda: tmp_path / "gwdata")


def test_gateway_creates_schema_and_records_migration(tmp_path: Path) -> None:
    gateway = _make_gateway(tmp_path)
    try:
        with gateway.read() as conn:
            tables = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            assert {"users", "messages", "facts", "schema_migrations"} <= tables

            row = conn.execute(
                "SELECT version, name FROM schema_migrations ORDER BY version DESC LIMIT 1"
            ).fetchone()
            assert row is not None
            assert row[0] == SCHEMA_VERSION
            assert row[1] == "v051_baseline"
            assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION

            triggers = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='trigger'"
                )
            }
            assert len(triggers) == 4

            assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"

        assert (tmp_path / "gwdata" / "bot.db").is_file()
    finally:
        gateway.close()


def test_gateway_transaction_commits_on_exit(tmp_path: Path) -> None:
    gateway = _make_gateway(tmp_path)
    try:
        with gateway.transaction() as conn:
            conn.execute("INSERT INTO users (user_id) VALUES ('t-commit')")
        with gateway.read() as conn:
            count = conn.execute(
                "SELECT count(*) FROM users WHERE user_id='t-commit'"
            ).fetchone()[0]
        assert count == 1
    finally:
        gateway.close()


def test_gateway_transaction_rolls_back_on_exception(tmp_path: Path) -> None:
    gateway = _make_gateway(tmp_path)
    try:
        with pytest.raises(RuntimeError):
            with gateway.transaction() as conn:
                conn.execute("INSERT INTO users (user_id) VALUES ('t-rollback')")
                raise RuntimeError("boom")
        with gateway.read() as conn:
            count = conn.execute(
                "SELECT count(*) FROM users WHERE user_id='t-rollback'"
            ).fetchone()[0]
        assert count == 0, "异常必须回滚整段事务"
    finally:
        gateway.close()


def test_gateway_nested_transaction_is_reentrant(tmp_path: Path) -> None:
    gateway = _make_gateway(tmp_path)
    try:
        with gateway.transaction() as outer:
            outer.execute("INSERT INTO users (user_id) VALUES ('t-outer')")
            with gateway.transaction() as inner:
                # 嵌套层拿到同一条连接，且不会提前提交
                assert inner is outer
                inner.execute("INSERT INTO users (user_id) VALUES ('t-inner')")
            outer.execute("INSERT INTO users (user_id) VALUES ('t-tail')")
        with gateway.read() as conn:
            rows = {
                row[0]
                for row in conn.execute(
                    "SELECT user_id FROM users WHERE user_id LIKE 't-%'"
                )
            }
        assert rows == {"t-outer", "t-inner", "t-tail"}

        # 内层抛错 → 冒泡到最外层 → 整段（含外层已写的行）回滚
        with pytest.raises(RuntimeError):
            with gateway.transaction() as outer:
                outer.execute("INSERT INTO users (user_id) VALUES ('t-nested-outer')")
                with gateway.transaction() as inner:
                    inner.execute("INSERT INTO users (user_id) VALUES ('t-nested-inner')")
                    raise RuntimeError("nested boom")
        with gateway.read() as conn:
            leftover = {
                row[0]
                for row in conn.execute(
                    "SELECT user_id FROM users WHERE user_id LIKE 't-nested-%'"
                )
            }
        assert leftover == set(), "嵌套事务回滚必须落到最外层（不能只回滚内层）"
    finally:
        gateway.close()


def test_gateway_close_is_idempotent_and_reconnects_lazily(tmp_path: Path) -> None:
    gateway = _make_gateway(tmp_path)
    with gateway.read() as conn:
        assert conn.execute("SELECT 1").fetchone()[0] == 1

    gateway.close()
    gateway.close()  # 幂等：重复关闭不抛错
    assert gateway._conn is None

    # 关闭后再次访问：惰性重连（应用锁解锁后的语义），库文件还在原位置
    with gateway.read() as conn:
        assert conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] > 0
    assert gateway._conn is not None
    gateway.close()


def test_gateway_rebind_with_template_uses_fast_open(tmp_path: Path, _golden_template_db) -> None:
    """金模板快开：拷一份已含 v51 的库过去时，只补 PRAGMA、不再跑整套迁移。"""
    gateway = _make_gateway(tmp_path)
    try:
        # path=None：用 provider 给的目录，且不改动全局 config（测试间零副作用）
        data_dir = gateway.rebind_data_dir(
            None, template_db=_golden_template_db.bot
        )
        assert (data_dir / "bot.db").is_file()
        assert gateway.template_fast_open is True

        with gateway.read() as conn:
            # 模板库自带 v51 结构与台账行：证明没被重建成空库、也没重复迁移
            assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
            row = conn.execute(
                "SELECT version FROM schema_migrations ORDER BY version DESC LIMIT 1"
            ).fetchone()
            assert row is not None and row[0] == SCHEMA_VERSION
        # 快开位是一次性的：连上之后即复位，后续改目录不会误跳过迁移
        assert gateway.template_fast_open is False
    finally:
        gateway.close()


def test_gateway_conn_is_sqlite_connection(tmp_path: Path) -> None:
    gateway = _make_gateway(tmp_path)
    try:
        assert isinstance(gateway.conn, sqlite3.Connection)
        # conn 属性与 read() 里 yield 的是同一条连接
        with gateway.read() as conn:
            assert conn is gateway.conn
    finally:
        gateway.close()
