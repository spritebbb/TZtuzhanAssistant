# -*- coding: utf-8 -*-
"""彻底重置（失忆重开）：让菟菚忘记对这个用户积累的一切，回到「初识」全新态。

仅用于用户明确选择「重新开始」时调用。范围：
- userdb（bot.db）：好感度/昵称/恋人确认、messages、long_memory、facts、triples、
  important_dates、stickers、user_profile、user_terms、user_style_map、diary、research_reports、
  affection_log、mood_log、activities、activity_notes、tasks、user_meta、kv_store（含 greeting 的 web_last_seen、
  initiative 的 daily 标记等）→ 全部清空。
- 向量库（memory v2）：按 user 前缀的语义向量 → 全清。
- 当前会话（sessions.db 'current'）：气泡清空、标题复位为「新会话」。
- 用户图片：本次删除行引用、且删除后不再被任何行引用的 imgs 文件 → 删除。
- 物理层：两个库 checkpoint + VACUUM，避免旧内容留在空闲页/WAL 里。

默认不动的数据：archives（用户主动存的会话档案保留，可由侧栏归档区查看/删除）。
`deep=True` 额外删除当前人格归档、语音配置与独占的参考清单。
整机备份、语音缓存和旧版 Mem0 目录仅在同时明确指定 clear_shared 时清理。

实现走「按表 DELETE」而非删 bot.db 文件重建：避免删除动作与正在打开的连接/WAL
冲突（reset() 的降级分支正是这个做法），且无需担心文件被占用。

要清哪些表**不再手抄**（Phase 1 Slice 1.3a）：per_user 表按 user_id 清、无
user_id 列的全局表整表清、job_runs 按 scope_key 清，清单全部来自
``reset_registry``（九仓储在 import 期各自登记），新增表只要在仓储里登记
``TableSpec`` 就自动被覆盖。
"""
from __future__ import annotations

import asyncio
import shutil
import sqlite3
from contextlib import asynccontextmanager

from . import user_preferences
from .config import config
from .hooks import fire_reset_quiesce
from .log import logger
from .memory import vector_store
from .reset_files import PendingFiles
from ..foundation.events import UserResetRequested, event_bus
from ..foundation.reset_registry import SCOPE_PER_USER, reset_registry
from ..storage import media_store
from ..storage.connect import OPERATIONAL_ERRORS, connect_database
from ..storage.db_gateway import gateway as db_gateway
from .. import repositories  # noqa: F401 —— import 期把九仓储的 TableSpec 登记进注册表


def _connect_reset(path, *, timeout: float = 10.0):
    """P2-2：加密态下用 runtime 密钥连接。

    此前图片清扫/引用扫描/物理回收用不带 key 的 connect_database 打开
    SQLCipher 文件——连接是惰性的，connect 本身不报错，首条 SQL 抛
    「file is not a database」被按表粒度的 except sqlite3.Error 吞掉，
    导致清扫删 0 张图、VACUUM 失败，重置却报告成功。明文模式 key=None，
    行为与此前一致。
    """
    from ..storage import runtime

    return connect_database(
        path, timeout=timeout, encrypted_key=runtime.database_key_or_none()
    )

# 重置清单不再手抄：Phase 1 Slice 1.3a 起由 ``reset_registry`` 动态生成。
# 九仓储在 import 期各自登记自己负责的表（见 backend/repositories/*.py），
# 上面 ``from .. import repositories`` 保证它们在本次 import 时已经登记完。
# 「新增用户数据表忘了同步这份清单 → 重置留残渣」由此结构性消失。
# 全局短生命周期表（job_runs）不整表删：它没有 user_id 列，按 scope_key
# 精确清当前人格的认领记录（见 reset_everything 里的 persona::<id>）。
_SCOPE_KEYED_GLOBAL_TABLES = frozenset({"job_runs"})


def _reset_table_plan() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """从注册表算出用户表和需要逐表判断归属的全局表。"""
    specs = reset_registry.specs()
    per_user = tuple(
        spec.name for spec in specs
        if spec.scope == SCOPE_PER_USER and spec.user_id_column
    )
    global_tables = tuple(
        spec.name for spec in specs
        if spec.scope != SCOPE_PER_USER
        and spec.name not in _SCOPE_KEYED_GLOBAL_TABLES
    )
    return per_user, global_tables


#: 兼容旧名字（多个用例断言「这张表在 reset 清单里」）：per_user 表 /
#: 无 user_id 列的全局表。
_TABLES, _TABLES_NO_USER = _reset_table_plan()

# 注册表空 = 九仓储没被 import ⇒ 重置会「什么都没删却报成功」。宁可在 import
# 期就炸，也不要让「彻底失忆」变成静默失效。
if not _TABLES or not _TABLES_NO_USER:
    raise RuntimeError("reset_registry 未登记任何表：backend.repositories 是否未被 import？")

_reset_lock = asyncio.Lock()
_resetting = False
_reset_epoch = 0
_QUIESCE_TIMEOUT = 120.0


def reset_in_progress() -> bool:
    return _resetting


def reset_epoch() -> int:
    return _reset_epoch


def epoch_is_current(epoch: int) -> bool:
    return epoch == _reset_epoch and not _resetting


class ResetSuperseded(RuntimeError):
    pass


@asynccontextmanager
async def user_write_guard(epoch: int):
    """让一次用户数据写与重置互斥，并拒绝跨越过重置边界的旧请求。"""
    async with _reset_lock:
        if not epoch_is_current(epoch):
            raise ResetSuperseded("request superseded by reset")
        yield


async def _cancel_tasks(tasks: list[asyncio.Task]) -> None:
    current = asyncio.current_task()
    active = [t for t in tasks if t is not current and not t.done()]
    for task in active:
        task.cancel()
    if active:
        await asyncio.gather(*active, return_exceptions=True)


async def _quiesce_user_writers() -> None:
    """停止生成任务，并等待所有已开始的用户记忆写任务真正结束。"""
    from ..api import agent as agent_api
    from ..api import chat as chat_api
    from ..agent import session as agent_session
    from . import pipeline, tasks as core_tasks

    # 先落取消状态，再取消执行协程；命令类工具会在 CancelledError 中杀进程树。
    for task_id, task in list(agent_api._agent_bg_by_id.items()):
        if not task.done():
            agent_session.cancel_task(task_id)
    await _cancel_tasks(list(agent_api._agent_bg_by_id.values()))
    await _cancel_tasks(list(chat_api._bg_tasks))
    await _cancel_tasks(list(core_tasks._tasks))

    # pipeline 中可能含 asyncio.to_thread。取消外层 Task 无法杀工作线程，
    # 所以必须等待真实完成后再清库；超时则拒绝重置，避免“清完又写回来”。
    # Slice M-1：记忆引擎的 on_message 空壳与恒空 ``_message_tasks`` 已删除，
    # 这里只剩 pipeline 这一个真实的记忆写任务集合。
    writers = [
        task for task in pipeline._memory_tasks
        if not task.done()
    ]
    if writers:
        done, pending = await asyncio.wait(writers, timeout=_QUIESCE_TIMEOUT)
        if pending:
            raise TimeoutError(f"仍有 {len(pending)} 个记忆任务未结束，请稍后重试")
        for task in done:
            if task.cancelled():
                continue
            exc = task.exception()
            if exc is not None:
                logger.warning("[重置] 后台记忆任务以异常结束：{}", exc)

    # P2-3：URL 导入 worker 是裸 threading.Thread，不在任何任务集合里——
    # 不等它结束就会在清表后回写，「彻底失忆」后知识库复活。
    # Slice 1.5b-1：实现方（document_import）在导入期经 register_reset_quiesce_hook
    # 登记「等自己线程结束」，本模块因此**零 import document_import**（它反过来要用
    # 本模块的 reset epoch；双向 import 就是导入环）。
    def _join_workers() -> None:
        fire_reset_quiesce(_QUIESCE_TIMEOUT)

    await asyncio.to_thread(_join_workers)


# ---- 媒体文件清扫：只删「本次被删行引用、删除后无人引用」的图片 ----

def _media_candidates() -> set[str]:
    """imgs 目录（含加密资产索引）里现存的文件名集合（候选，只有落在其中的才可能被删）。"""
    return media_store.list_media_names("imgs", data_dir=config.data_dir, strict=True)


def _names_in(value: str, candidates: set[str]) -> set[str]:
    # P3-10：子串匹配误报（候选 1.png 会命中包含 21.png 的文本），方向是
    # 「误保留」——重置后本应删除的私密图片残留。按路径/标点分隔符切词后
    # 精确匹配文件名。
    if not value:
        return set()
    import re as _re

    tokens = set(_re.split(r"[\\/:;\"'\[\](){}<>|,\s]+", value))
    return {name for name in candidates if name in tokens}


def _open_media_db(name: str):
    # sqlite.connect 会为缺失路径创建空库，不能把空库当作「已确认无引用」。
    path = config.data_dir / name
    if not path.is_file():
        raise OSError(f"{name} 缺失，无法核对图片引用")
    return _connect_reset(path, timeout=10.0)


def _collect_user_media(
    uid: str, session_id: str, persona_id: str, deep: bool, candidates: set[str]
) -> set[str]:
    """删除前记录：这个用户的哪些图片可能失去全部引用。

    图片引用分散在 bot.db（messages/stickers）与 sessions.db（气泡 image、归档
    messages_json），所以两边都要扫；只有「本次会删掉的行」引用的文件才进候选。
    """
    if not candidates:
        return set()
    names: set[str] = set()
    for db_name in ("bot.db", "sessions.db"):
        conn = _open_media_db(db_name)
        try:
            if db_name == "bot.db":
                queries = (
                    ("SELECT * FROM messages WHERE user_id=?", (uid,)),
                    ("SELECT * FROM stickers WHERE user_id=?", (uid,)),
                )
            else:
                queries = [("SELECT * FROM messages WHERE session_id=?", (session_id,))]
                if deep:
                    queries.append(
                        ("SELECT messages_json FROM archives WHERE persona_id=?", (persona_id,))
                    )
            for sql, params in queries:
                for row in conn.execute(sql, params):
                    for value in row:
                        if isinstance(value, str) and value:
                            names |= _names_in(value, candidates)
        finally:
            conn.close()
    return names


def _referenced_media_names(candidates: set[str], conns: list) -> set[str]:
    """扫描各库全部文本列，收集仍被引用的文件名（保住他人仍在用的素材）。"""
    pending = set(candidates)
    found: set[str] = set()
    if not pending:
        return found
    for conn in conns:
        if not pending:
            break
        tables = [
            row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master"
                " WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        if "messages" not in tables:
            raise sqlite3.DatabaseError("图片引用库不完整")
        for table in tables:
            if not pending:
                break
            # 任一表不可读时向上报告，禁止用残缺结果继续物理删除。
            quoted = '"' + table.replace('"', '""') + '"'
            for row in conn.execute(f"SELECT * FROM {quoted}"):
                for value in row:
                    if not isinstance(value, str) or not value:
                        continue
                    hit = _names_in(value, pending)
                    if hit:
                        found |= hit
                        pending -= hit
                        if not pending:
                            break
                if not pending:
                    break
    return found


def _sweep_media(names: set[str], versions: dict[str, str] | None = None) -> int:
    """删除给定的图片文件（含加密资产容器），返回实际删除数。"""
    if not names:
        return 0
    removed = 0
    for name in sorted(names):
        expected = versions[name] if versions is not None else None
        if not media_store.delete_media(
            f"imgs/{name}", data_dir=config.data_dir, expected_version=expected
        ):
            raise OSError("未能确认图片删除")
        removed += 1
    if names & _media_candidates():
        raise OSError("图片清理后仍有残留")
    return removed


def _sweep_user_media(user_names: set[str], versions: dict[str, str] | None = None) -> int:
    """删除用户图片里「已无人引用」的部分（其余行的引用一律保留）。

    在工作线程里执行，因此另开连接而不是复用网关连接（后者由事件循环持有）。
    """
    if not user_names:
        return 0
    conns: list = []
    try:
        for name in ("bot.db", "sessions.db"):
            conns.append(_open_media_db(name))
        still_referenced = _referenced_media_names(user_names, conns)
    finally:
        for conn in conns:
            try:
                conn.close()
            except (*OPERATIONAL_ERRORS, sqlite3.Error):
                pass
    return _sweep_media(user_names - still_referenced, versions)


def _clear_directory(name: str, *, recursive: bool = False) -> int:
    """仅清理指定的本机目录。目录被重定向、被占用或有残留都不能报成功。"""
    directory = config.data_dir / name
    if directory.resolve() != config.data_dir.resolve() / name:
        raise OSError("清理目录被重定向")
    if not directory.is_dir():
        if directory.exists():
            raise OSError("清理目标不是目录")
        return 0
    entries = list(directory.iterdir())
    for entry in entries:
        if recursive and entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()
    if any(directory.iterdir()):
        raise OSError("目录清理后仍有残留")
    return len(entries)


def _purge_legacy_mem0_dir() -> int:
    """删除历史版本遗留的 Mem0 独立向量库目录（data/chroma_mem0），返回删除文件数。

    Phase 0 Slice 0.3 已整体删除 Mem0 通道（memory_manager 模块随之移除），
    因此这里不再按 user_id 清条目，只把旧安装残留的目录整块删掉——它不属于
    vector_store 管理范围，留着等于把旧的「管理记忆」原文留在磁盘上。
    目录不存在（新安装）返回 0；删不干净（文件被占用）抛错交给调用方记 failure。
    """
    legacy = config.data_dir / "chroma_mem0"
    if legacy.resolve() != config.data_dir.resolve() / "chroma_mem0":
        raise OSError("旧版向量目录已重定向")
    if not legacy.is_dir():
        return 0
    files = sum(1 for p in legacy.rglob("*") if p.is_file())
    shutil.rmtree(legacy, ignore_errors=True)
    if legacy.exists():
        raise OSError(f"遗留目录无法完全删除：{legacy}")
    return files


def _compact() -> str:
    """checkpoint + VACUUM：DELETE 只回收逻辑页，物理残留要靠重写库文件清掉。"""
    parts: list[str] = []
    for path in (config.data_dir / "bot.db", config.data_dir / "sessions.db"):
        if not path.is_file():
            parts.append(f"{path.name}=missing")
            continue
        try:
            conn = _connect_reset(path, timeout=30)
            try:
                conn.execute("PRAGMA busy_timeout=30000")
                for statement in ("PRAGMA wal_checkpoint(TRUNCATE)", "VACUUM",
                                  "PRAGMA wal_checkpoint(TRUNCATE)"):
                    result = conn.execute(statement).fetchone()
                    if result and result[0]:
                        raise sqlite3.OperationalError("WAL 正在使用")
            finally:
                conn.close()
            parts.append(f"{path.name}=ok")
        except (*OPERATIONAL_ERRORS, sqlite3.Error) as exc:
            logger.warning("[重置] {} 物理回收失败：{}", path.name, exc)
            parts.append(f"{path.name}=failed")
    return ",".join(parts)


def _remove_originals(plan: PendingFiles) -> int:
    with db_gateway.read() as conn:
        return plan.remove_originals(conn)


async def _cleanup_step(stats: dict, key: str, label: str, fn, *args, **kwargs) -> None:
    """保留原有计数字段，另给出步骤状态，出错时仍尝试其余独立项。"""
    try:
        count = await asyncio.to_thread(fn, *args, **kwargs)
    except Exception as exc:
        stats["cleanup"][key] = "failed"
        stats["failures"].append(f"{label}清理未完成")
        logger.warning("[重置] {}清理未完成：{}", label, type(exc).__name__)
    else:
        stats[key] = count
        stats["cleanup"][key] = "cleared" if count else "empty"


async def reset_everything(*, deep: bool = False, clear_shared: bool = False) -> dict:
    """执行彻底失忆重置，返回逐步骤状态；任何失败都明确返回 ``ok=False``。

    共享文件不归某个人格独占，必须明确选择 clear_shared 才允许整机文件清理。
    """
    global _resetting, _reset_epoch
    if clear_shared and not deep:
        raise ValueError("清理共享文件须同时确认深度重置")

    from .persona_profiles import active_id, scoped_user_id, session_storage_id

    # 锁也供 user_write_guard 使用。排队期间若发生切换或另一轮重置，
    # 旧确认已失效，不能对刚切换到的人格或新写入的数据再执行一次。
    if _resetting:
        raise ResetSuperseded("重置正在进行，请等待完成")
    requested_persona, epoch = active_id(), _reset_epoch
    async with _reset_lock:
        active_persona = active_id()
        if active_persona != requested_persona or epoch != _reset_epoch:
            raise ResetSuperseded("人格或重置状态已变化，请重新确认")
        uid = scoped_user_id(profile_id=active_persona)
        session_id = session_storage_id("current", profile_id=active_persona)
        _resetting = True
        _reset_epoch += 1
        stats: dict = {
            "ok": False,
            "deep": deep,
            "clear_shared": clear_shared,
            "voice_profiles": 0,
            "voice_manifests": 0,
            "userdb_tables": 0,
            "vector": 0,
            "documents": 0,
            "cleanup": {
                "backups": "pending" if clear_shared else "retained",
                "tts_cache": "pending" if clear_shared else "retained",
                "mem0": "pending" if clear_shared else "retained",
            },
            "mem0": 0,
            "media": 0,
            "archives": 0,
            "backups": 0,
            "tts_cache": 0,
            "compact": "",
            "session_msgs": 0,
            "agent_tasks": 0,
            "failures": [],
        }
        try:
            try:
                await _quiesce_user_writers()
            except Exception as exc:
                stats["failures"].append("后台任务未安全停止，已中止重置")
                logger.warning("[重置] 后台任务未安全停止：{}", exc)
                return stats

            # 图片清扫要在删除前记录引用：删完再扫就分不清哪些文件是本用户的。
            try:
                media_candidates = await asyncio.to_thread(_media_candidates)
                user_media = await asyncio.to_thread(
                    _collect_user_media, uid, session_id, active_persona, deep, media_candidates
                )
            except Exception as exc:
                logger.warning("[重置] 图片引用预检失败：{}", type(exc).__name__)
                stats["cleanup"]["media"] = "unverified"
                stats["failures"].append("无法核对图片引用，已中止重置")
                return stats

            # userdb 全部业务表用单事务清理，避免中途失败留下半张库。
            try:
                per_user, _ = _reset_table_plan()
                # 走网关事务（不再裸连接）：写锁、迁移闸门、加密态都在网关里，
                # 最外层退出自动提交、异常自动回滚。
                with db_gateway.transaction() as conn:
                    # 文档行/分块走注册表，kb 向量走统一分区清理。先留可重试的
                    # 原件指纹，事务失败时不能已经删除磁盘原件。
                    plan = PendingFiles.collect(conn, uid, user_media, media_candidates)
                    db_gateway.withdraw_backups(uid)
                    for table in per_user:
                        conn.execute(f"DELETE FROM {table} WHERE user_id=?", (uid,))
                    plan.record(conn, uid)
                    if deep:
                        # 只清理本人格独占的引用。未归属、共享的清单均保留。
                        stats["voice_manifests"] = conn.execute(
                            "DELETE FROM voice_manifests WHERE id IN ("
                            "SELECT reference_manifest_id FROM voice_profiles WHERE persona_id=?"
                            ") AND NOT EXISTS (SELECT 1 FROM voice_profiles p "
                            "WHERE p.reference_manifest_id=voice_manifests.id AND p.persona_id<>?)",
                            (active_persona, active_persona),
                        ).rowcount
                        stats["voice_profiles"] = conn.execute(
                            "DELETE FROM voice_profiles WHERE persona_id=?", (active_persona,),
                        ).rowcount
                    # P1-04 任务认领记录按人格作用域清理（job_runs 无 user_id 列）
                    conn.execute(
                        "DELETE FROM job_runs WHERE scope_key=?",
                        (f"persona::{active_persona}",),
                    )
                    # 被授予他人空间的记录也要清，避免被重置用户在跨人格列表残留
                    conn.execute(
                        "DELETE FROM resource_grants WHERE user_id=? OR grantee_scope=?",
                        (uid, uid),
                    )
                user_preferences._clear_cache()
                stats["userdb_tables"] = len(per_user)
                logger.info("[重置] userdb 业务表已清空（{} 张）", len(per_user))
            except Exception as exc:
                stats["failures"].append("用户库清理失败，已停止后续删除")
                logger.warning("[重置] userdb 清空失败：{}", type(exc).__name__)
                return stats

            await _cleanup_step(stats, "documents", "知识原件", _remove_originals, plan)
            stats["documents_retained"] = plan.retained
            if plan.retained and stats["cleanup"]["documents"] == "empty":
                stats["cleanup"]["documents"] = "retained"

            try:
                stats["vector"] = await asyncio.to_thread(vector_store.clear_user, uid)
                stats["cleanup"]["vector"] = "cleared" if stats["vector"] else "empty"
            except vector_store.VectorCleanupError as exc:
                stats["vector"] = exc.removed
                stats["vector_failures"] = exc.failures
                stats["cleanup"]["vector"] = (
                    "failed" if "failed" in exc.failures.values() else "unverified"
                )
                stats["failures"].append("向量库清理未完成")
            except Exception as exc:
                stats["cleanup"]["vector"] = "unverified"
                stats["failures"].append("向量库清理未核验")
                logger.warning("[重置] 向量库清空失败：{}", type(exc).__name__)

            if clear_shared:
                await _cleanup_step(stats, "mem0", "旧版向量库目录", _purge_legacy_mem0_dir)

            try:
                from ..session import store as _store

                stats["session_msgs"] = await _store.clear_current(persona_id=active_persona)
                logger.info("[重置] 当前会话已清空：{} 条", stats["session_msgs"])
            except Exception as exc:
                stats["failures"].append("当前会话清空失败")
                logger.warning("[重置] 当前会话清空失败：{}", exc)

            try:
                from ..agent import session as agent_session

                stats["agent_tasks"] = agent_session.clear_user_tasks(uid)
            except Exception as exc:
                stats["failures"].append("Agent 任务清空失败")
                logger.warning("[重置] Agent 任务清空失败：{}", exc)

            if deep:
                try:
                    from ..session import store as _store

                    stats["archives"] = await _store.delete_archives(active_persona)
                    logger.info("[重置] 归档已清空：{} 份", stats["archives"])
                except Exception as exc:
                    stats["failures"].append("归档清空失败")
                    logger.warning("[重置] 归档清空失败：{}", exc)

            if clear_shared:
                await _cleanup_step(stats, "tts_cache", "语音缓存", _clear_directory, "tts_cache")
                await _cleanup_step(stats, "backups", "备份", _clear_directory, "backups", recursive=True)

            # 图片：只删「本次删掉的行引用过、且现在无人引用」的文件
            await _cleanup_step(stats, "media", "图片", _sweep_user_media, set(plan.media), plan.media)
            if stats["cleanup"]["media"] != "failed":
                stats["media_retained"] = len(plan.media) - stats["media"]
                if stats["media_retained"] and not stats["media"]:
                    stats["cleanup"]["media"] = "retained"
            if all(stats["cleanup"][k] != "failed" for k in ("documents", "media")):
                try:
                    with db_gateway.transaction() as conn:
                        plan.finish(conn, uid)
                except Exception:
                    stats["failures"].append("文件清理记录未核销")

            # 物理回收放最后：把 DELETE 留下的空闲页与 WAL 一起清掉
            try:
                stats["compact"] = await asyncio.to_thread(_compact)
            except Exception:
                stats["compact"] = "unverified"
            if stats["compact"] != "bot.db=ok,sessions.db=ok":
                stats["failures"].append("数据库空间回收未完成")

            try:
                event_bus.publish(UserResetRequested(user_id=uid, scope="user"))
            except Exception as exc:
                logger.warning("[重置] 发布重置事件失败：{}", exc)
            stats["ok"] = not stats["failures"]
            return stats
        finally:
            _resetting = False
