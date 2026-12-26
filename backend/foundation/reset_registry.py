# -*- coding: utf-8 -*-
"""L0 重置注册表：谁的表要跟着「用户重置」一起清，写在表自己这里。

为什么不是一张硬编码清单（Phase 1 Slice 1.1）：重置清单原先散在
``userdb.reset()`` 的方法体里，新增一张用户数据表时只要忘了同步那份清单，
重置就会留残渣（重跑用例才发现「幽灵数据」）。改成注册表后，每个域在定义
表时自己登记，重置流程只读注册表。

本切片只提供注册表本身。Phase 1 Slice 1.3a 起两条重置路径都**只读注册表**：
``userdb.reset()`` 的降级清空（``backend/storage/db_reset.py``）与
``backend/core/reset.py`` 的 ``reset_everything``。per_user 表按 user_id 清、
global 表整表清、``job_runs`` 这类全局短生命周期表按 scope_key 清。新增用户
数据表只要在自己的仓储里登记 ``TableSpec``，两条路径同时覆盖。

层约束（硬性）：本模块属于 L0，**不得**导入 ``backend.core`` / ``backend.storage``
/ ``backend.api`` / ``backend.repositories`` / ``backend.orchestration``。
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Tuple

__all__ = [
    "TableSpec",
    "ResetRegistry",
    "reset_registry",
    "SCOPE_PER_USER",
    "SCOPE_GLOBAL",
    "SCOPE_GLOBAL_EPHEMERAL",
]

# 作用域（scope）取值：per_user = 每人格/每用户一份；global = 全局单份
SCOPE_PER_USER = "per_user"
SCOPE_GLOBAL = "global"

#: 全局短生命周期表：语义上属于 global（没有 user_id 列），但重置时**不能**当
#: 「整机全局」无脑全删——它们按业务作用域键（如 ``scope_key = persona::<id>``）
#: 精确清理，否则会顺手清掉别人格的认领记录。取值与 ``SCOPE_GLOBAL`` 相同，
#: 单独给个名字只是为了让登记处和重置流程都能自解释（job_runs 就是这么用的）。
SCOPE_GLOBAL_EPHEMERAL = SCOPE_GLOBAL


@dataclass(frozen=True)
class TableSpec:
    """一张参与重置（并可选参与关系包导出）的表。

    - ``name``：表名（注册表内唯一，重复注册以后者为准）；
    - ``scope``：``per_user``（有 user_id 列，按用户清）或 ``global_``；
    - ``user_id_column``：归属列名，供重置按 user_id 过滤（全局表留空）；
    - ``bundle_category``：关系包导出类别；空串 = 不进关系包（运行态/派生态）；
    - ``owner``：登记域（core / memory / relationship / activity …），
      ``unregister_owner()`` 按它整批撤销。
    """

    name: str
    scope: str = SCOPE_PER_USER
    user_id_column: str = "user_id"
    bundle_category: str = ""
    owner: str = "core"


class ResetRegistry:
    """表登记簿：注册、查询、按域撤销。

    线程安全（注册表在 import 期由各域填充，运行时只读为主，但仍加锁）。
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._specs: Dict[str, TableSpec] = {}

    # ---- 注册 ----
    def register(self, spec: TableSpec) -> TableSpec:
        """登记一张表；同名重复登记以新 spec 覆盖（幂等，便于重载模块）。"""
        if not isinstance(spec, TableSpec):
            raise TypeError("register 只接受 TableSpec")
        if not spec.name:
            raise ValueError("TableSpec.name 不能为空")
        with self._lock:
            self._specs[spec.name] = spec
        return spec

    def register_many(self, specs: Iterable[TableSpec]) -> List[TableSpec]:
        """批量登记，返回实际登记成功的 spec 列表。"""
        registered: List[TableSpec] = []
        for spec in specs:
            registered.append(self.register(spec))
        return registered

    # ---- 查询 ----
    def specs(self) -> Tuple[TableSpec, ...]:
        """全部 spec 快照（按表名排序，结果稳定便于断言/写文档）。"""
        with self._lock:
            return tuple(self._specs[name] for name in sorted(self._specs))

    def table_names(self) -> List[str]:
        """全部表名（排序后的列表）。"""
        with self._lock:
            return sorted(self._specs)

    def get(self, name: str) -> Optional[TableSpec]:
        """按表名取 spec；未登记返回 None。"""
        with self._lock:
            return self._specs.get(name)

    def for_owner(self, owner: str) -> Tuple[TableSpec, ...]:
        """某登记域的全部 spec。"""
        with self._lock:
            return tuple(
                spec for name, spec in sorted(self._specs.items()) if spec.owner == owner
            )

    def bundle_specs(self, category: str | None = None) -> Tuple[TableSpec, ...]:
        """进了关系包（``bundle_category`` 非空）的 spec，可按类别过滤。"""
        with self._lock:
            selected = [
                spec
                for name, spec in sorted(self._specs.items())
                if spec.bundle_category
                and (category is None or spec.bundle_category == category)
            ]
        return tuple(selected)

    # ---- 撤销 ----
    def unregister_owner(self, owner: str) -> int:
        """撤销某登记域的全部表，返回撤销数量。"""
        with self._lock:
            doomed = [name for name, spec in self._specs.items() if spec.owner == owner]
            for name in doomed:
                self._specs.pop(name, None)
        return len(doomed)

    def reset_for_test(self) -> None:
        """清空注册表（测试夹具用；生产代码不应调用）。"""
        with self._lock:
            self._specs.clear()

    # ---- 便捷 ----
    def __len__(self) -> int:
        with self._lock:
            return len(self._specs)

    def __contains__(self, name: object) -> bool:
        with self._lock:
            return name in self._specs

    def __iter__(self):
        return iter(self.specs())


# 模块级单例：各域在自身模块 import 期登记。
reset_registry = ResetRegistry()
