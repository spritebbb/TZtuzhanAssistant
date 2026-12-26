# -*- coding: utf-8 -*-
"""导入 DAG 守卫：Phase 0 的三条「只减不增」水位线 + 两个结构性清理断言。

为什么用 AST 而不是正则：
- 「函数内导入」是**语法位置**概念（挂在 FunctionDef 里的 Import/ImportFrom），
  正则只能看到缩进，分不清「在函数体里」和「在模块级 try/TYPE_CHECKING 里」，
  也分不清代码和 docstring 里的示例行。用 ast 数节点才是准的。
- 这些都是「结构性事实」，不依赖运行期状态，跑起来只读文件，毫秒级。

## 水位线（watermark）的含义

Phase 0 的目标是「把大文件/深耦合拆开，过程中不要新建新的坏结构」。函数内
导入与裸 db.conn 正是这次重构最容易被顺手引入的两种坏结构：

1. 函数内导入：通常是为了绕开循环依赖。数量只增不减说明模块边界越拆越糊，
   循环依赖没被真正切断（本次重构的验收集）。
2. 裸 db.conn：绕过 userdb 的写锁/迁移门/加密态，直接摸连接。数量只增不减
   说明新的数据访问没走权威路径。

所以这里不追求「降到 0」，而是先**锁住当前值**：新代码不得让计数上升。数字
是 Phase 0 Slice 0.3 收尾时的实测值（向上取整留出极小余量）。等后续切片把
它们真正降下来，再把这个常量一起调小——**只许下调，不许上调**；需要上调就
说明有新的耦合被引入，应当在评审里显式解释，而不是悄悄改常量。
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
BACKEND_CORE = BACKEND / "core"

# Phase 0 Slice 0.3 收尾实测水位（只许下调）
IN_FUNCTION_IMPORT_TOTAL_MAX = 1140   # backend/**/*.py 合计
IN_FUNCTION_IMPORT_CORE_MAX = 860     # backend/core/**/*.py 合计
RAW_DB_CONN_MAX = 713                 # backend/**/*.py（不含权威层文件）

# 权威数据层：这里出现 db.conn 是设计允许的（userdb 自己就是连接持有者；
# db_gateway 是计划中的连接网关）。按文件名排除，避免这两处把水位顶高。
DB_CONN_AUTHORITY_FILES = frozenset({"userdb.py", "db_gateway.py"})


def _backend_py_files() -> list[Path]:
    """backend 下的全部 .py（排序保证失败信息稳定/可复现）。"""
    return sorted(BACKEND.rglob("*.py"))


def _count_in_function_imports(path: Path) -> int:
    """数一个文件里「位于函数体内」的 import 语句个数。

    判据：任意包裹它的祖先里有 FunctionDef/AsyncFunctionDef（嵌套函数、
    函数里的 if/try/with 都算）。模块级 try / TYPE_CHECKING 里的导入不算——
    它们不构成运行期循环依赖，也不是本次要压的结构。
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    count = 0

    def visit(node: ast.AST, in_function: bool) -> None:
        nonlocal count
        for child in ast.iter_child_nodes(node):
            child_in_function = in_function or isinstance(
                child, (ast.FunctionDef, ast.AsyncFunctionDef)
            )
            if child_in_function and isinstance(child, (ast.Import, ast.ImportFrom)):
                count += 1
            visit(child, child_in_function)

    visit(tree, False)
    return count


def test_in_function_import_watermark() -> None:
    """函数内导入总数不得上升（Phase 0 锁定的非递增水位）。"""
    total = 0
    core = 0
    offenders: list[tuple[str, int]] = []
    for path in _backend_py_files():
        n = _count_in_function_imports(path)
        if not n:
            continue
        total += n
        if path.is_relative_to(BACKEND_CORE):
            core += n
        offenders.append((str(path.relative_to(ROOT)).replace("\\", "/"), n))

    worst = sorted(offenders, key=lambda pair: pair[1], reverse=True)[:10]
    assert total <= IN_FUNCTION_IMPORT_TOTAL_MAX, (
        f"函数内导入上升到 {total}（水位 {IN_FUNCTION_IMPORT_TOTAL_MAX}）："
        f"新增的函数内导入通常意味着新的循环依赖。"
        f"最多的文件：{worst}"
    )
    assert core <= IN_FUNCTION_IMPORT_CORE_MAX, (
        f"backend/core 函数内导入 {core}（水位 {IN_FUNCTION_IMPORT_CORE_MAX}）："
        f"core 内部还在靠函数内导入互相绕依赖，模块边界没拆干净。"
        f"最多的文件：{worst}"
    )


def test_raw_db_conn_watermark() -> None:
    """裸 db.conn 出现次数不得上升（必须走 userdb/db_gateway 的权威路径）。"""
    total = 0
    per_file: list[tuple[str, int]] = []
    for path in _backend_py_files():
        if path.name in DB_CONN_AUTHORITY_FILES:
            continue
        hits = path.read_text(encoding="utf-8", errors="replace").count("db.conn")
        if hits:
            total += hits
            per_file.append((str(path.relative_to(ROOT)).replace("\\", "/"), hits))

    worst = sorted(per_file, key=lambda pair: pair[1], reverse=True)[:10]
    assert total <= RAW_DB_CONN_MAX, (
        f"裸 db.conn 上升到 {total}（水位 {RAW_DB_CONN_MAX}）：绕过 userdb 直接摸连接"
        f"会绕过写锁/迁移门/加密态。最多的文件：{worst}"
    )


def test_no_backend_evals_package() -> None:
    """评测工具不能留在运行期包内：backend/evals 已迁到 scripts/evals。"""
    assert not (BACKEND / "evals").exists(), (
        "backend/evals 不应存在：评测代码不是运行期依赖，已迁到 scripts/evals"
    )
    assert (ROOT / "scripts" / "evals").is_dir(), "scripts/evals 应存在"
    assert (ROOT / "scripts" / "evals" / "__init__.py").is_file(), (
        "scripts/evals 需要 __init__.py 才可 `from scripts.evals import ...`"
    )
    assert (ROOT / "scripts" / "__init__.py").is_file(), (
        "scripts 需要 __init__.py 才是可导入包（tests 里按 scripts.evals.* 导入）"
    )


def test_no_mem0_runtime_references() -> None:
    """Mem0 通道已删除：实现文件与依赖都不许回来。"""
    assert not (BACKEND / "core" / "memory" / "memory_manager.py").exists(), (
        "memory_manager.py 不应存在：Mem0 通道已于 Phase 0 Slice 0.3 删除"
    )
    requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    deps = [
        line.strip() for line in requirements.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    mem0_deps = [dep for dep in deps if dep.lower().startswith("mem0")]
    assert not mem0_deps, f"requirements.txt 不应再依赖 Mem0：{mem0_deps}"
