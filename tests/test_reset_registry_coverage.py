# -*- coding: utf-8 -*-
"""Phase 1 Slice 1.3a 守卫：九仓储的重置登记必须与 v51 基线 schema 逐表对齐。

Slice 1.2 只落地了四个仓储（33 张表），重置清单还有两份手抄副本
（``userdb.reset()`` 的降级分支与 ``core/reset.py`` 的 ``_TABLES``）。本切片
把剩下五域补齐并让两条重置路径都只读 ``reset_registry``，于是「注册表 = 真相」
成为整个重置语义的前提——注册表漏一张表，重置就会留残渣；注册表多一张不存在
的表，重置会撞 ``no such table`` 把整段回滚掉。

本文件守住三条：

1. **全覆盖**：``v051_baseline.sql`` 里的每一张表都登记了 ``TableSpec``；
2. **无幽灵**：注册表里不得出现 schema 里不存在的表；
3. **作用域正确**：``job_runs`` 是全局短生命周期表（无 user_id 列，按
   ``scope_key`` 清），不能被当成 per_user；``core/reset.py`` 的两份清单必须
   由注册表推导而不是另抄一份。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BASELINE = ROOT / "backend" / "storage" / "migrations" / "v051_baseline.sql"


def _schema_tables() -> set[str]:
    """基线脚本里的全部表名（与 backend/storage/migrations/v051_baseline.sql 同源）。"""
    src = BASELINE.read_text(encoding="utf-8")
    return set(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", src))


def test_every_baseline_table_is_registered() -> int:
    """全覆盖：schema 的每张表都在 reset_registry 里（漏登记=重置留残渣）。"""
    from backend.foundation.reset_registry import reset_registry
    from backend import repositories  # noqa: F401 —— import 期九仓储各自登记

    schema = _schema_tables()
    assert len(schema) == 84, f"基线 schema 应为 84 张表，实际 {len(schema)}"
    registered = set(reset_registry.table_names())
    missing = sorted(schema - registered)
    assert not missing, f"这些表没登记重置面（重置会留残渣）：{missing}"
    print(f"[OK] 重置登记全覆盖：{len(schema)} 张基线表全部登记")
    return 0


def test_no_ghost_tables_registered() -> int:
    """无幽灵：注册表里不得出现 schema 里没有的表（会撞 no such table）。"""
    from backend.foundation.reset_registry import reset_registry
    from backend import repositories  # noqa: F401

    schema = _schema_tables()
    ghosts = sorted(set(reset_registry.table_names()) - schema)
    assert not ghosts, f"注册表登记了 schema 里不存在的表：{ghosts}"
    print("[OK] 无幽灵表：注册表是基线 schema 的子集")
    return 0


def test_job_runs_is_global_scope() -> int:
    """job_runs 无 user_id 列：必须按全局短生命周期登记，不能进 per_user 清单。"""
    from backend import repositories  # noqa: F401
    from backend.core import reset as reset_mod
    from backend.foundation.reset_registry import SCOPE_PER_USER, reset_registry

    spec = reset_registry.get("job_runs")
    assert spec is not None, "job_runs 必须登记（后台任务认领记录）"
    assert spec.scope != SCOPE_PER_USER, "job_runs 没有 user_id 列，不能按 per_user 清"
    assert not spec.user_id_column, "job_runs 的 user_id_column 应为空"
    assert "job_runs" not in reset_mod._TABLES, "_TABLES 是 per_user 清单，不该含 job_runs"
    assert "job_runs" not in reset_mod._TABLES_NO_USER, (
        "job_runs 不整表删：reset_everything 按 persona::<id> 只清当前人格的认领记录"
    )
    print("[OK] job_runs：全局短生命周期，按 scope_key 清")
    return 0


def test_reset_tables_derive_from_registry() -> int:
    """core/reset.py 的两份清单由注册表推导：与注册表作用域逐项一致。"""
    from backend import repositories  # noqa: F401
    from backend.core import reset as reset_mod
    from backend.foundation.reset_registry import SCOPE_PER_USER, reset_registry

    specs = reset_registry.specs()
    if not specs:  # 注册表被别的用例 reset_for_test() 清空：本断言无意义
        print("[SKIP] 注册表为空（被其它用例清空），跳过同源断言")
        return 0
    expected_per_user = {
        spec.name for spec in specs
        if spec.scope == SCOPE_PER_USER and spec.user_id_column
    }
    expected_global = {
        spec.name for spec in specs
        if spec.scope != SCOPE_PER_USER and spec.name != "job_runs"
    }
    assert set(reset_mod._TABLES) == expected_per_user, (
        "reset._TABLES 必须等于注册表里的 per_user 表集合"
    )
    assert set(reset_mod._TABLES_NO_USER) == expected_global, (
        "reset._TABLES_NO_USER 必须等于注册表里的全局表集合（job_runs 除外）"
    )
    print(f"[OK] 清单同源：per_user {len(expected_per_user)} 张 / 全局 {len(expected_global)} 张")
    return 0


def main() -> int:
    failed = (
        test_every_baseline_table_is_registered()
        + test_no_ghost_tables_registered()
        + test_job_runs_is_global_scope()
        + test_reset_tables_derive_from_registry()
    )
    if failed:
        print(f"\n=== 重置登记守卫：{failed} 项失败 ===")
        return 1
    print("\n=== 重置登记守卫：全部通过 ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
