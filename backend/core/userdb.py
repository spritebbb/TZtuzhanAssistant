# -*- coding: utf-8 -*-
"""SQLite 数据层**兼容门面**：连接/锁/事务转发给 L1 网关，业务方法转发给九仓储。

Phase 1 Slice 1.3a 起本模块不含业务 SQL——表读写全在 ``backend/repositories/``
（九个仓储）。这里只剩：连接门面（``_lock`` / ``_conn`` / ``conn`` /
``_ensure_connected`` / ``read`` / ``transaction`` / ``close`` /
``rebind_data_dir`` 全部转发给 ``DatabaseGateway``）、``reset()``（委托
``backend.storage.db_reset``，表清单来自 ``reset_registry``）、以及向后兼容
（类/实例/模块三级 ``__getattr__`` 按方法名透传，``db.<method>`` 与
``from .userdb import kv_get`` 都照旧可用，既有调用点一行不改）。

两处**显式**保留：``mark_promise_done`` 的入账钩子（按 promise id 入账是 L2 判断，
不能进 L1；入账整段包在 ``gateway.transaction()`` 里，失败由网关回滚）与
``MemoryRepo.expiry_gate`` 注入（闸门开关属于 ``core.features``，仓储拿判定函数
但不认识 core）。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Iterator

from .config import config  # noqa: F401 —— 兼容旧引用：conftest / 测试夹具走 userdb.config
from .features import memory_expiry_gate
from .hooks import fire_promise_done, register_promise_done_hook  # noqa: F401 —— 上游注入点
from .log import logger
from ..foundation.reset_registry import reset_registry
from ..foundation.text import bigrams as _bigrams  # noqa: F401 —— 兼容 userdb._bigrams
from ..repositories import (ActivityRepo, ConversationRepo, InitiativeRepo, KeepsakeRepo,
                            KnowledgeRepo, MemoryRepo, OpsRepo, RelationshipRepo, UserStateRepo,
                            activity_repo, conversation_repo, initiative_repo, keepsake_repo,
                            knowledge_repo, memory_repo, ops_repo, relationship_repo,
                            user_state_repo)
from ..storage.db_gateway import DatabaseGateway
from ..storage.db_gateway import gateway as _gateway_singleton
from ..storage.db_reset import reset_database
from ..storage.migrations import SCHEMA_VERSION, apply_migrations, load_baseline_sql

_SCHEMA_VERSION = SCHEMA_VERSION

# 兼容别名：test_memory_salience / test_watchers 拿完整建表脚本造旧库再删列验证升级路径。
_SCHEMA = load_baseline_sql()

# 门面按此顺序查找方法（同名冲突以先出现者为准）；九仓储的类从单例反推。
_REPO_SINGLETONS = (user_state_repo, conversation_repo, memory_repo, ops_repo,
                    relationship_repo, activity_repo, knowledge_repo, keepsake_repo,
                    initiative_repo)

#: ``recent_messages`` 在仓储里是「倒序 + 可按角色过滤」（learning_pipeline 依赖
#: 倒序），``db.recent_messages`` 的历史语义却是「按时间正序」——旧语义单独命名。
_ALIASES = {"recent_messages": "recent_messages_chronological"}


def _resolve(name: str):
    target = _ALIASES.get(name, name)
    for repo in _REPO_SINGLETONS:
        attr = getattr(repo, target, None)
        if callable(attr):
            return attr
    return None


class _RepoFacadeMeta(type):
    def __getattr__(cls, name: str):
        if not name.startswith("_"):
            attr = _resolve(name)
            if attr is not None:
                return attr
        raise AttributeError(f"{cls.__name__} 没有 {name!r}")


class UserDB(metaclass=_RepoFacadeMeta):
    """每用户数据仓储门面：连接、锁、事务全部委托给 L1 ``DatabaseGateway``。

    ``gw`` 不给就**新建独立网关**：``UserDB()`` 拿到自洽的一把锁 + 一条连接
    （测试夹具要的正是这种隔离），九个仓储随之绑定到它。
    """

    def __init__(self, gw: DatabaseGateway | None = None) -> None:
        self._gateway = gw if gw is not None else DatabaseGateway()
        # 写锁：pipeline 按用户串行，但 daily/profile/mood/greeting 等模块也直接
        # 写同一连接，统一加锁避免并发写竞态（就是网关那把 RLock）。
        self._lock = self._gateway._lock
        # 九个仓储全部绑定这条网关：UserDB() 的隔离实例不会碰模块级单例。
        self._repos = tuple(type(repo)(self._gateway) for repo in _REPO_SINGLETONS)

    # ---- 连接：全部转发给网关 ----
    @property
    def _conn(self) -> sqlite3.Connection | None:
        """当前连接句柄（None=未连接或已关闭）；读与写都落到网关。"""
        return self._gateway._conn

    @_conn.setter
    def _conn(self, value: sqlite3.Connection | None) -> None:
        self._gateway._conn = value

    @property
    def conn(self) -> sqlite3.Connection:
        """当前连接（首次访问触发惰性开库；锁定+加密态抛 DatabaseLockedError）。"""
        return self._gateway.conn

    def _ensure_connected(self) -> None:
        self._gateway._ensure_connected()

    def read(self) -> Iterator[sqlite3.Connection]:
        return self._gateway.read()

    def transaction(self) -> Iterator[sqlite3.Connection]:
        return self._gateway.transaction()

    def close(self) -> None:
        self._gateway.close()

    def rebind_data_dir(self, path: str | Path | None = None, *,
                        template_db: str | Path | None = None) -> Path:
        """把库切到新数据目录（测试夹具用），可选从金模板库拷出一份 bot.db。"""
        return self._gateway.rebind_data_dir(path, template_db=template_db)

    def _prepare_schema(self) -> None:
        apply_migrations(self.conn)

    def reset(self) -> None:
        with self._lock:
            reset_database(self._gateway, reset_registry.table_names())

    # ---- 领域方法：按名透传给九仓储（100% 保持 db.<method>(...) 可用） ----
    def __getattr__(self, name: str):
        try:
            repos = object.__getattribute__(self, "_repos")
        except AttributeError:  # 未完成 __init__（反序列化/深拷贝探测）：按缺属性处理
            raise AttributeError(name) from None
        target = _ALIASES.get(name, name)
        for repo in repos:
            method = getattr(repo, target, None)
            if callable(method):
                return method
        raise AttributeError(f"{type(self).__name__} 没有 {name!r}（九仓储也没有同名方法）")


# L2 → L1 注入：到期闸门开关属于 core.features，仓储不 import core。
MemoryRepo.expiry_gate = memory_expiry_gate


def mark_promise_done(promise_id: int) -> None:
    """把约定标记完成；用户自己的约定完成要按 promise id 幂等入账（P2-03）。

    SQL 归仓储；入账（``affection``）是 L2 判断，只能留在门面这层薄钩子里。
    实现方由 ``affection`` 在导入期经 ``register_promise_done_hook`` 注入——本模块
    **零 import affection**（Slice 1.5b-1：core 内不许有导入环），钩子实现见 ``hooks``。
    """
    user_owner = relationship_repo.complete_promise(int(promise_id))
    if user_owner is None:
        return
    try:
        # 入账的 INSERT 与 commit 之间出错会在共享连接上留半提交事务，烧掉幂等键。
        # 整段包进网关事务：块内提交被深度计数吸收，最外层退出才落盘；异常自动
        # 回滚，不需要再手写 rollback。
        with db.transaction():
            fire_promise_done(user_owner[0], int(promise_id))
    except Exception:
        logger.warning("[promises] 约定入账失败（已回滚）：id={}", promise_id)


# 模块级单例：复用 L1 网关的单例连接（其它模块也经 userdb.db 共享这一条连接）。
db = UserDB(_gateway_singleton)


def rebind_data_dir(path: str | Path | None = None, *,
                    template_db: str | Path | None = None) -> Path:
    """模块级便捷入口：委托 ``db.rebind_data_dir``（测试夹具用）。"""
    return db.rebind_data_dir(path, template_db=template_db)


def __getattr__(name: str):
    """PEP 562：模块级函数名透传到仓储（``from .userdb import kv_get`` 依旧成立）。"""
    if not name.startswith("_"):
        attr = _resolve(name)
        if attr is not None:
            return attr
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
