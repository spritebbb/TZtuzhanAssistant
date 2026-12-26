# -*- coding: utf-8 -*-
"""导入 DAG 守卫：Phase 0 的三条「只减不增」水位线 + 结构性清理断言。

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

## Phase 1 Slice 1.2 新增的三条硬断言

水位线允许「这里少一处、那里多一处」互相抵消，看不出迁移是否真做完。所以
L1 仓储落地时额外加三条**结构性、硬性**（非水位）的检查：

- 已迁移的 9 个模块**零**裸 ``db.conn``（``test_migrated_modules_have_zero_raw_db_conn``）；
- ``backend/repositories/*.py`` 不得 import 上层包（``test_repositories_do_not_import_upper_layers``）；
- ``userdb`` 不得 import ``memory_salience``（``test_userdb_does_not_import_memory_salience``），
  这条是「导入环已切断」的验收锚点：环切断后可预期的连锁反应是 memory_salience
  也不再需要 userdb（它的裸连接已清零）。

## Phase 1 Slice 1.3b：裸连接归零（水位 → 硬 0）

Slice 1.3b 把 ``backend`` 里最后 51 个文件、约 582 处裸连接全部改写为
``gateway.read()`` / ``gateway.transaction()``。于是 ``RAW_DB_CONN_MAX`` 从 600
直接拉到 **0**——它不再是「别涨」的水位，而是「一处都不许有」的硬约束。同时补三条
结构性断言：

- ``backend/core/userdb.py`` 行数 <= 185 且零裸连接
  （``test_userdb_stays_thin_facade``）：门面只转发，业务 SQL 一行都不许回流；
- 9 个仓储文件齐全且**零** ``backend.core.*`` 导入
  （``test_repositories_cover_nine_and_never_import_core``）：L1 不反向依赖 L2；
- 仅 ``db_gateway.py`` 一个文件在裸连接扫描里豁免——它是连接的所有者。

## Phase 1 Slice 1.5a：L4 薄入口行数硬上限

对话流水线按「轮前预处理 / 上下文装配 / 生成执行 / 轮后提交」拆进
``backend/orchestration/``，``backend/core/pipeline.py`` 只留同用户串行锁、两个
入口与向后兼容再导出。于是补一条行数硬上限
（``test_pipeline_stays_slim``，<= 260 行）：它和 ``USERDB_MAX_LINES`` 同性质——
不是「别涨」的水位，而是「薄化没被一点点啃回去」的哨兵。同时留意一条隐性约束：
现有用例大量 ``patch("backend.core.pipeline.xxx")``，再导出名字消失只会让 patch
**静默失效**（测试照绿、实际打的是真模型），所以拆分后这些名字必须仍是本模块属性。

## Phase 1 Slice 1.5b-2：导入环归零（水位 → 结构断言）

1.5b-1 一根一根切断了 core 内部的 2-环（``presence`` ↔ ``sleep_gate``、
``presence`` ↔ ``presence_base``、``initiative`` 门面 ↔ ``initiative_arbiter`` 等）。
切完之后「core 内部强连通分量 = 0」这条事实就可以直接**断言**，不再靠人工审查：

- ``test_core_has_zero_sccs``：对 ``backend/core/**/*.py`` 全量建导入图，跑 **Tarjan**
  求强连通分量（SCC），要求 size > 1 的分量数 **为 0**（2-环也在其中），且没有模块
  自引用；
- ``test_layer_dag_no_reverse_dependencies``：L0/L1/L2 三层不许反向 import——
  foundation 不碰 storage/repositories/core/orchestration/api/plugins，
  repositories 不碰 core/orchestration/api/plugins，core 不碰 api。

**函数内导入同样计入图**，因为它也是运行期依赖：A 在函数里 import B、B 在模块级
import A，导入期不炸，但两者仍然无法单独导入/单独测试/单独复用——正是这次重构要
消灭的结构。为此水位同时下调：``backend/core`` 实测 547（水位 550，原 876）、
全仓水位 880（原 1140）。水位是「别涨」，SCC = 0 是「结构必须成立」，两者互补。

L2 的唯一例外写在 ``REVERSE_DEPENDENCY_EXCEPTIONS`` 里（``reset.py`` 的
``_quiesce_user_writers`` 在**函数内**取 ``backend.api`` 的后台任务表），必须是
「函数内 + 单独登记」；模块级 import 没有任何豁免。
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
BACKEND_CORE = BACKEND / "core"

# Phase 0 Slice 0.3 收尾水位（只许下调）
# 原始水位：全仓 1140 / core 860（Phase 1 各切片逐个切断导入环后持续下降）。
# Slice 1.5b-2 实测：core 547（原 876）→ 水位锁 550；全仓水位同步下调到 880。
# 数字按实测值上取整，既留极小余量，又不给「顺手再塞几个函数内 import」留口子。
IN_FUNCTION_IMPORT_TOTAL_MAX = 880   # backend/**/*.py 合计
IN_FUNCTION_IMPORT_CORE_MAX = 550    # backend/core/**/*.py 合计
# 裸连接：Phase 0 收尾 713 → Slice 1.2 迁移九模块后 589 → Slice 1.3a 门面化后 582
# → Phase 1 Slice 1.3b **归零**。这里已是硬 0，不再是水位：全仓任何一处新增裸
# db.conn 都会让这条失败，数据访问只能走 backend/repositories 或 gateway 上下文。
RAW_DB_CONN_MAX = 0                   # backend/**/*.py（仅豁免网关自身）

# 权威数据层：只有 db_gateway 自己持有连接，按文件名豁免。
# 注意 userdb.py **不在**豁免名单里——它已退化成网关门面，裸连接同样是 0。
DB_CONN_AUTHORITY_FILES = frozenset({"db_gateway.py"})

# Phase 1 Slice 1.2 已迁移模块：这些文件必须**零**裸连接（不是水位，是硬 0）。
# 新增数据访问只能进 backend/repositories，或经 gateway.read()/transaction()。
#
# Prune-1（2026-10 极简地基）：``backend/core/watchers.py``（汇率与盯梢）与
# ``backend/core/focus_wrapup.py``（专注收尾）两个模块已随所属功能整片物理删除，
# 故从迁移名单移除——这是「模块整体下线」，不是「删文件变绿」：名单里其余 7 个
# 模块仍然逐个断言存在且零裸连接。
DB_CONN_MIGRATED_MODULES = (
    "backend/core/memory_salience.py",
    "backend/core/user_preferences.py",
    "backend/core/learning_pipeline.py",
    "backend/core/cost_guard.py",
    "backend/core/persona_evolution.py",
    "backend/core/experience_metrics.py",
    "backend/core/context_registry.py",
)

REPOSITORIES = BACKEND / "repositories"

# Slice 1.3a/b 之后的九个 L1 仓储：少一个就说明某条数据访问路径又绕过仓储直连了。
REPOSITORY_MODULES = (
    "activity_repo.py",
    "conversation_repo.py",
    "initiative_repo.py",
    "keepsake_repo.py",
    "knowledge_repo.py",
    "memory_repo.py",
    "ops_repo.py",
    "relationship_repo.py",
    "user_state_repo.py",
)

# userdb 只剩门面职责（连接/锁/事务转发 + 向后兼容透传）。业务 SQL 若回流，
# 行数会先顶穿这条线——所以行数是「薄化没被一点点啃回去」的廉价哨兵。
USERDB_MAX_LINES = 185

# Phase 1 Slice 1.5a：对话流水线拆进 backend/orchestration/，L4 只留「加锁 + 转交」。
# 260 行是拆分完成时的实测值（约 171 行）再留出再导出区的余量；它不是「别涨」
# 的水位而是硬上限——想在这里加业务逻辑，先回答「它属于哪个阶段组件」。
PIPELINE_MAX_LINES = 260

# L1 仓储只允许碰这些 backend 包（标准库之外）。
# ``backend.repositories`` 自身允许（同级模块互相引用不影响分层）。
ALLOWED_L1_IMPORT_PREFIXES = (
    "backend.foundation",
    "backend.storage.db_gateway",
    "backend.repositories",
)

# 明确禁止：仓储长出对业务层/接口层/编排层的依赖（那就是分层反向）。
FORBIDDEN_L1_IMPORT_PREFIXES = (
    "backend.core",
    "backend.api",
    "backend.orchestration",
    "backend.agent",
    "backend.plugins",
    "backend.tools",
)

# Slice 1.5b-2：L0/L1/L2 三层的「反向依赖」硬规则（(层名, 目录, 禁止前缀)）。
# 每条都是「下层不许认识上层」：一旦反向，上层改业务会拖着下层重编/重测，下层也
# 没法在纯数据/纯工具场景下复用。函数内导入同样算违反（运行期依赖一样强）。
LAYER_DAG_RULES = (
    (
        "L0 backend/foundation",
        BACKEND / "foundation",
        (
            "backend.storage",
            "backend.repositories",
            "backend.core",
            "backend.orchestration",
            "backend.api",
            "backend.plugins",
        ),
    ),
    (
        "L1 backend/repositories",
        BACKEND / "repositories",
        (
            "backend.core",
            "backend.orchestration",
            "backend.api",
            "backend.plugins",
        ),
    ),
    (
        "L2 backend/core",
        BACKEND / "core",
        (
            "backend.api",
        ),
    ),
)

# L2 的唯一例外，且**只对函数内导入**生效：
# ``backend/core/reset.py::_quiesce_user_writers`` 要在函数体里取
# ``backend.api.{agent,chat,remote}`` 的后台任务集合来取消它们（重置前必须先把
# 写库的协程停掉）。这条依赖在模块级会成环（api → core），只能留在函数里；
# 它也不构成导入环，因为 api 从来不在 core 的导入期路径上。
# 想在这里加第二行？先回答「为什么它不能走注入/钩子」（reset 的既有做法是
# register_reset_quiesce_hook，document_import 就是这么挂上去的）。
REVERSE_DEPENDENCY_EXCEPTIONS = {
    "backend/core/reset.py": ("backend.api",),
}


def _relative(path: Path) -> str:
    """统一成 posix 风格相对路径，失败信息里可读且跨平台稳定。"""
    return str(path.relative_to(ROOT)).replace("\\", "/")


def _count_string(path: Path, needle: str) -> int:
    return path.read_text(encoding="utf-8", errors="replace").count(needle)


def _package_of(path: Path) -> tuple[str, ...]:
    """文件所属的包（绝对路径片段）。

    ``backend/repositories/foo.py`` → ``("backend", "repositories")``；
    ``backend/core/memory/__init__.py`` → ``("backend", "core", "memory")``。
    注意 ``__init__.py`` 与普通模块同规则：两者的「包」都是所在目录。
    """
    return tuple(path.parent.relative_to(ROOT).parts)


def _import_nodes(path: Path) -> list[tuple[ast.Import | ast.ImportFrom, bool]]:
    """列出一个文件里所有 import 节点，并标注它是否位于**函数体内**。

    判据与 ``_count_in_function_imports`` 完全一致（任意祖先里有 FunctionDef/
    AsyncFunctionDef 就算）。docstring 里的示例行不是 Import 节点，自然不计。
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[tuple[ast.Import | ast.ImportFrom, bool]] = []

    def visit(node: ast.AST, in_function: bool) -> None:
        for child in ast.iter_child_nodes(node):
            child_in_function = in_function or isinstance(
                child, (ast.FunctionDef, ast.AsyncFunctionDef)
            )
            if isinstance(child, (ast.Import, ast.ImportFrom)):
                found.append((child, child_in_function))
            visit(child, child_in_function)

    visit(tree, False)
    return found


def _import_edges(
    path: Path,
    package: tuple[str, ...] | None = None,
    *,
    known: frozenset[str] | set[str] | None = None,
) -> list[tuple[str, int, bool]]:
    """列出文件里所有 import 的 ``(绝对模块名, 行号, 是否函数内)``。

    - 相对导入按 ``package`` 还原成绝对名（缺省按文件所在目录算，见
      ``_package_of``）；越界相对导入返回 ``<越界相对导入 level=N>`` 标记，
      由调用方当作违规处理。
    - ``known`` 给出「存在的模块名」集合时，再把 ``from A import b`` 里形如
      ``A.b`` 的子模块也算一条边（``from .memory import vector_store`` 打的是
      子模块，不能只记 ``backend.core.memory``）。
    """
    base = list(package if package is not None else _package_of(path))
    edges: list[tuple[str, int, bool]] = []
    for node, in_function in _import_nodes(path):
        if isinstance(node, ast.Import):
            for alias in node.names:
                edges.append((alias.name, node.lineno, in_function))
            continue
        module = node.module or ""
        if not node.level:
            target = module
        else:
            # level=1 → 当前包；level=2 → 上一级，依此类推
            drop = node.level - 1
            if drop >= len(base):
                edges.append(
                    (f"<越界相对导入 level={node.level}>", node.lineno, in_function)
                )
                continue
            prefix = ".".join(base[: len(base) - drop])
            target = f"{prefix}.{module}" if module else prefix
        edges.append((target, node.lineno, in_function))
        if known is not None:
            for alias in node.names:
                submodule = f"{target}.{alias.name}"
                if submodule in known:
                    edges.append((submodule, node.lineno, in_function))
    return edges


def _import_targets(path: Path,
                    package: tuple[str, ...] | None = None
                    ) -> list[tuple[str, int]]:
    """列出一个文件里所有 import 的**绝对模块名**（相对导入按包名还原）。

    与 ``_count_in_function_imports`` 不同，这里要覆盖函数内导入：仓储如果
    在函数体里 ``from ...core.x import y``，分层同样被破坏，必须一起拦。

    ``package`` 是该文件所在的包；缺省按文件路径推导（``backend/repositories/foo.py``
    → ``("backend", "repositories")``）。
    """
    return [(module, lineno) for module, lineno, _ in _import_edges(path, package)]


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
    """裸 db.conn 全仓归零（Slice 1.3b 起是硬 0，不再是「别涨」的水位）。

    裸连接绕过网关的写锁/迁移门/加密态，也不在事务深度计数里；归零之后
    数据访问只剩两条权威路径：``backend/repositories/*.py``（L1）或
    ``gateway.read()`` / ``gateway.transaction()``。扫描范围是 backend 全部
    .py（含 userdb.py），仅豁免连接持有者 db_gateway.py。
    """
    per_file: list[tuple[str, int]] = []
    total = 0
    for path in _backend_py_files():
        if path.name in DB_CONN_AUTHORITY_FILES:
            continue
        hits = path.read_text(encoding="utf-8", errors="replace").count("db.conn")
        if hits:
            total += hits
            per_file.append((str(path.relative_to(ROOT)).replace("\\", "/"), hits))

    worst = sorted(per_file, key=lambda pair: pair[1], reverse=True)[:10]
    assert total <= RAW_DB_CONN_MAX, (
        f"全仓仍有 {total} 处裸 db.conn（上限 {RAW_DB_CONN_MAX}）：{worst}。"
        f"数据访问请走 backend/repositories/*.py（L1）或 gateway.read()/"
        f"gateway.transaction()；裸连接会绕过网关的写锁、迁移门与加密态。"
    )


def test_migrated_modules_have_zero_raw_db_conn() -> None:
    """Slice 1.2 迁移过的模块必须是硬 0（不是水位）——它们只经仓储/网关用库。

    这条是「迁移做完了」的判定：水位可以掩盖回归（少一处多一处互相抵消），
    硬 0 不能。以后往这些模块加数据访问，要么调 backend/repositories，
    要么用 gateway.read()/gateway.transaction()。
    """
    offenders = {
        relative: _count_string(ROOT / relative, "db.conn")
        for relative in DB_CONN_MIGRATED_MODULES
    }
    dirty = {relative: hits for relative, hits in offenders.items() if hits}
    assert not dirty, (
        f"这些模块应已零裸 db.conn，实测仍有：{dirty}。"
        f"数据访问请走 backend/repositories/*.py（L1）或 gateway 上下文。"
    )
    # 文件缺失同样算失败：迁移名单是既成事实，不许靠删文件「变绿」。
    missing = [relative for relative in DB_CONN_MIGRATED_MODULES
               if not (ROOT / relative).is_file()]
    assert not missing, f"迁移名单里的模块不存在：{missing}"


def test_repositories_do_not_import_upper_layers() -> None:
    """L1 硬约束：backend/repositories/*.py 只许 stdlib + foundation + db_gateway。

    仓储是「表 ↔ SQL」的翻译层。一旦它开始 import core（业务规则）或 api/
    orchestration（编排），分层就反了：上层改业务会拖着仓储一起改，仓储也
    没法在纯数据场景复用。函数体内的导入同样算违反（运行时依赖一样强）。
    """
    assert REPOSITORIES.is_dir(), "backend/repositories 应存在（Slice 1.2）"
    files = sorted(REPOSITORIES.glob("*.py"))
    assert files, "backend/repositories 下应有仓储模块"

    violations: list[str] = []
    for path in files:
        for module, lineno in _import_targets(path):
            if module.startswith("<越界相对导入"):
                violations.append(f"{path.name}:{lineno} {module}")
                continue
            if not module.startswith("backend"):
                continue  # 标准库/第三方
            if any(module == prefix or module.startswith(prefix + ".")
                   for prefix in FORBIDDEN_L1_IMPORT_PREFIXES):
                violations.append(f"{path.name}:{lineno} from {module} import ...")
                continue
            if not any(module == prefix or module.startswith(prefix + ".")
                       for prefix in ALLOWED_L1_IMPORT_PREFIXES):
                violations.append(f"{path.name}:{lineno} 未列入允许范围：{module}")
    assert not violations, (
        f"L1 仓储出现了越界依赖：{violations}。"
        f"只允许 backend.foundation.* 与 backend.storage.db_gateway（含 stdlib）。"
    )


def test_repositories_cover_nine_and_never_import_core() -> None:
    """九个 L1 仓储必须齐全，且**零** ``backend.core.*`` 依赖（含函数内导入）。

    行数只是表象，依赖方向才是结构：仓储一旦 import core（业务规则/LLM/配置
    判定），就没法在纯数据场景复用，也会把上层改动反向拖进 L1。这里对九个
    仓储逐个 AST 扫全部 import（模块级 + 函数内），一条 ``backend.core`` 都不许有。
    """
    missing = [name for name in REPOSITORY_MODULES
               if not (REPOSITORIES / name).is_file()]
    assert not missing, (
        f"L1 仓储缺少文件：{missing}。九个仓储是 Slice 1.3a/b 的既成事实，"
        f"不许靠删文件「变绿」。"
    )

    violations: list[str] = []
    for name in REPOSITORY_MODULES:
        path = REPOSITORIES / name
        for module, lineno in _import_targets(path):
            if module == "backend.core" or module.startswith("backend.core."):
                violations.append(f"{name}:{lineno} from {module} import ...")
    assert not violations, (
        f"L1 仓储出现了对 backend.core 的依赖：{violations}。"
        f"仓储只做「表 ↔ SQL」；业务判定留在 L2，需要时用注入（如 MemoryRepo.expiry_gate）。"
    )


def test_userdb_stays_thin_facade() -> None:
    """userdb 必须保持门面形状：行数 <= 185，且裸连接为 0。

    Slice 1.3a 把业务 SQL 全搬进九仓储，1.3b 把最后一处裸连接（入账失败的手写
    rollback）也交给了网关事务。行数上限是「薄化没被一点点啃回去」的哨兵：
    想在这里加业务逻辑，先问为什么它不属于某个 ``*_repo.py``。
    """
    userdb_path = BACKEND_CORE / "userdb.py"
    assert userdb_path.is_file(), "backend/core/userdb.py 应存在（网关门面）"
    line_count = len(userdb_path.read_text(encoding="utf-8").splitlines())
    assert line_count <= USERDB_MAX_LINES, (
        f"userdb.py 已涨到 {line_count} 行（上限 {USERDB_MAX_LINES}）："
        f"它只该做连接/锁/事务转发与向后兼容透传，业务 SQL 请放 backend/repositories/。"
    )
    assert _count_string(userdb_path, "db.conn") == 0, (
        "userdb.py 是网关门面，不该再有裸 db.conn；"
        "入账等需要回滚的写入请包进 gateway.transaction()。"
    )


def test_pipeline_stays_slim() -> None:
    """Slice 1.5a：``backend/core/pipeline.py`` 行数 <= 260（L4 只留加锁与转交）。

    为什么锁行数而不是只锁「函数内导入」：拆分之前 ``_process_locked`` 是 800 余行
    的平铺串行逻辑，行数正是它「什么都往里塞」的直接症状。行数是廉价的回归哨兵
    ——想在这里加第 N 个分支，先顶穿这条线，然后在评审里解释「它属于哪个阶段组件」。

    真正的职责落地在 ``backend/orchestration/``：轮前预处理、上下文装配、生成执行、
    轮后提交四个单职责组件。本模块只保留同用户串行锁（接口层与截断用例直接依赖）、
    ``process`` / ``_process_locked`` 两个入口，以及向后兼容再导出（现有用例大量
    ``patch("backend.core.pipeline.xxx")``，这些名字一个都不能消失，否则 patch 只是
    静默失效——比报错更难发现）。
    """
    pipeline_path = BACKEND_CORE / "pipeline.py"
    assert pipeline_path.is_file(), "backend/core/pipeline.py 应存在（L4 薄入口）"
    line_count = len(pipeline_path.read_text(encoding="utf-8").splitlines())
    assert line_count <= PIPELINE_MAX_LINES, (
        f"pipeline.py 已涨到 {line_count} 行（上限 {PIPELINE_MAX_LINES}）："
        f"它只该做「加锁 + 转交编排层」，业务逻辑请放进 "
        f"backend/orchestration/（turn_preprocessor / context_assembler / "
        f"generation_runner / post_turn_committer）。"
    )


def test_userdb_does_not_import_memory_salience() -> None:
    """userdb → memory_salience 的导入必须是历史：环的另一端已经搬进仓储。

    Slice 1.2 之前 ``userdb.recallable_fact_ids`` 在函数体里 import
    memory_salience 取 ``policy_expired_ids``，而 memory_salience 又反过来用
    userdb 的连接——双向环让两个模块都无法单独导入/测试。现在到期判定的 SQL
    在 ``memory_repo``，userdb 直接调它，环已切断，这条 import 不许回来。
    """
    userdb_path = BACKEND_CORE / "userdb.py"
    hits = [
        f"userdb.py:{lineno} {module}"
        for module, lineno in _import_targets(userdb_path, package=("backend", "core"))
        if "memory_salience" in module
    ]
    assert not hits, (
        f"userdb 不应 import memory_salience（导入环已切断）：{hits}"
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


# --------------------------------------------------------------------------- #
# Slice 1.5b-2：core 内部零导入环（Tarjan SCC）+ L0/L1/L2 分层 DAG
# --------------------------------------------------------------------------- #


def _module_name(path: Path) -> str:
    """文件 → 绝对模块名（``backend/core/memory/__init__.py`` → ``backend.core.memory``）。"""
    parts = list(path.relative_to(ROOT).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _backend_module_names() -> frozenset[str]:
    """backend 下所有模块的绝对名（供 ``from .. import x`` 这类别名展开用）。"""
    return frozenset(_module_name(path) for path in BACKEND.rglob("*.py"))


def _core_module_graph() -> dict[str, list[str]]:
    """``backend/core/**/*.py`` 的导入图：节点=模块，边=import（模块级 + 函数内）。

    边只保留落在 core 内部的那些：指向 ``backend/orchestration``、``backend.api``
    或标准库的边不影响「core 内部有没有环」，分层方向由下一条用例单独管。
    """
    files = {_module_name(path): path for path in sorted(BACKEND_CORE.rglob("*.py"))}
    nodes = frozenset(files)
    graph: dict[str, set[str]] = {name: set() for name in nodes}
    for name, path in files.items():
        for target, _lineno, _in_function in _import_edges(path, known=nodes):
            if target in nodes:
                graph[name].add(target)
    return {name: sorted(targets) for name, targets in graph.items()}


def _tarjan_sccs(graph: dict[str, list[str]]) -> list[list[str]]:
    """Tarjan 强连通分量（迭代实现，避免深递归打爆 Python 栈）。

    返回全部分量；调用方只关心 size > 1 的那些。节点/出边按字典序走，
    失败信息可复现。
    """
    index_of: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    on_stack: set[str] = set()
    component_stack: list[str] = []
    sccs: list[list[str]] = []
    counter = 0

    for root in sorted(graph):
        if root in index_of:
            continue
        index_of[root] = lowlink[root] = counter
        counter += 1
        component_stack.append(root)
        on_stack.add(root)
        # 帧：[模块名, 下一条待访问出边的下标]——显式栈替代递归
        frames: list[list] = [[root, 0]]
        while frames:
            node, cursor = frames[-1]
            successors = graph.get(node, ())
            if cursor < len(successors):
                frames[-1][1] = cursor + 1
                successor = successors[cursor]
                if successor not in index_of:
                    index_of[successor] = lowlink[successor] = counter
                    counter += 1
                    component_stack.append(successor)
                    on_stack.add(successor)
                    frames.append([successor, 0])
                elif successor in on_stack:
                    lowlink[node] = min(lowlink[node], index_of[successor])
                continue
            frames.pop()
            if frames:
                parent = frames[-1][0]
                lowlink[parent] = min(lowlink[parent], lowlink[node])
            if lowlink[node] == index_of[node]:
                component: list[str] = []
                while True:
                    member = component_stack.pop()
                    on_stack.discard(member)
                    component.append(member)
                    if member == node:
                        break
                sccs.append(component)
    return sccs


def _format_cycles(cycles: list[list[str]], graph: dict[str, list[str]]) -> str:
    """把成环的分量渲染成「模块 + 环上的边」，失败时可直接照着砍。"""
    rendered: list[str] = []
    for component in sorted(cycles, key=lambda names: (-len(names), sorted(names))):
        members = set(component)
        internal_edges = [
            f"{source} → {target}"
            for source in sorted(members)
            for target in graph.get(source, ())
            if target in members
        ]
        rendered.append(
            f"（{len(component)} 个模块）{'、'.join(sorted(members))}"
            f" ｜ 环上的边：{'；'.join(internal_edges)}"
        )
    return " ‖ ".join(rendered)


def test_core_has_zero_sccs() -> None:
    """``backend/core`` 内部必须零导入环：Tarjan 的强连通分量全为单点。

    Slice 1.5b-1 把 core 里最后一根 2-环（``presence`` ↔ ``sleep_gate``、
    ``presence`` ↔ ``presence_base``、``initiative`` 门面 ↔ ``initiative_arbiter``）
    切断之后，「内部无环」就从「人工审查的结论」变成「可断言的结构事实」。

    统计口径包含**函数内导入**：A 在函数体里 import B、B 在模块级 import A，
    导入期不炸，但两个模块仍然无法单独导入/单独测试/单独复用——这正是要消灭的
    结构。失败信息会列出成环的模块与环上的边，照着砍掉其中一条即可（通常是
    把共用判定下沉成独立一层，或改成运行时按名取，见 ``deferred.module``）。
    """
    graph = _core_module_graph()
    assert graph, "backend/core 下应能解析出模块"

    self_references = sorted(name for name, targets in graph.items() if name in targets)
    cycles = [component for component in _tarjan_sccs(graph) if len(component) > 1]

    problems: list[str] = []
    if self_references:
        problems.append(f"模块 import 了自己：{self_references}")
    if cycles:
        problems.append(f"强连通分量 {len(cycles)} 个：{_format_cycles(cycles, graph)}")
    assert not problems, (
        "backend/core 内部存在导入环（要求 SCC = 0）："
        + "；".join(problems)
        + "。切断办法：把共用判定下沉成独立一层（如 presence_base），"
        "或改用运行时按名取（deferred.module），不要靠函数内导入绕环。"
    )


def test_layer_dag_no_reverse_dependencies() -> None:
    """L0/L1/L2 三层不许反向 import（函数内导入同样算违反）。

    - L0 ``backend/foundation``：纯工具/时钟/事件原语，不许认识 storage 以上的任何一层；
    - L1 ``backend/repositories``：只做「表 ↔ SQL」，不许认识 core/orchestration/api/plugins；
    - L2 ``backend/core``：业务规则层，不许认识 api（接口层只能反过来依赖 core）。

    反向依赖的代价是具体的：上层改业务会拖着下层重编/重测，下层也没法在纯数据、
    纯工具场景下单独复用。唯一例外登记在 ``REVERSE_DEPENDENCY_EXCEPTIONS``
    （只对函数内导入生效，见常量注释）。
    """
    violations: list[str] = []
    known = _backend_module_names()
    for label, directory, forbidden in LAYER_DAG_RULES:
        assert directory.is_dir(), f"{label} 目录不存在：{directory}"
        files = sorted(directory.rglob("*.py"))
        assert files, f"{label} 下应有模块"
        for path in files:
            relative = _relative(path)
            allow_in_function = REVERSE_DEPENDENCY_EXCEPTIONS.get(relative, ())
            for module, lineno, in_function in _import_edges(path, known=known):
                if module.startswith("<越界相对导入"):
                    violations.append(f"[{label}] {relative}:{lineno} {module}")
                    continue
                prefix = next(
                    (
                        candidate
                        for candidate in forbidden
                        if module == candidate or module.startswith(candidate + ".")
                    ),
                    None,
                )
                if prefix is None:
                    continue
                if in_function and prefix in allow_in_function:
                    continue
                scope = "函数内" if in_function else "模块级"
                violations.append(f"[{label}] {relative}:{lineno}（{scope}）import {module}")

    assert not violations, (
        "出现分层反向依赖：" + "；".join(violations)
        + "。下层不许认识上层——共用的东西请下沉（L0 foundation / L1 repositories）；"
        "确实需要上层能力时走注入或钩子（如 reset 的 register_reset_quiesce_hook），"
        "并把它登记进 REVERSE_DEPENDENCY_EXCEPTIONS。"
    )

