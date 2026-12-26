# -*- coding: utf-8 -*-
"""L1 迁移执行器：显式版本化的 schema 入口。

Phase 1 Slice 1.1 把原先内联在 ``backend/core/userdb.py`` 的建表脚本 + 逐列
ALTER 回填抽到这里，形成三件东西：

1. ``v051_baseline.sql``：v51 的完整 DDL（全部表/索引/4 个级联触发器），
   从 userdb.py 原样搬出，一个字没改；
2. 本模块：连接级 PRAGMA、``schema_migrations`` 台账、基线执行、幂等补列与
   两次数据回填；
3. ``SCHEMA_VERSION``：唯一的版本号来源（userdb 的 ``_SCHEMA_VERSION`` 现在
   直接引用它，不再各写一份）。

为什么要有 ``schema_migrations`` 台账：``PRAGMA user_version`` 只有一个数字，
看不出「哪些迁移跑过、什么时候跑的」。台账逐条记录 (版本, 时刻, 名字)，后续
切片加 v052+ 时只追加新文件与新行，不再靠「把 ALTER 全跑一遍」兜底。

幂等约定：本模块的所有语句都可重复执行——建表/索引/触发器是 ``IF NOT EXISTS``，
补列用 ``ALTER ... ADD COLUMN`` 并吞掉「列已存在」的 OperationalError，数据回填
带 ``WHERE``/``NOT EXISTS`` 守门。因此「每次开库都跑一遍」是安全的。
"""
from __future__ import annotations

import functools
import time
from datetime import datetime
from pathlib import Path

from ...foundation.clock import iso_now
from ...maintenance.schema_backup import mark_schema_current
from ..connect import OPERATIONAL_ERRORS

__all__ = [
    "SCHEMA_VERSION",
    "BASELINE_NAME",
    "BASELINE_FILENAME",
    "BASELINE_PATH",
    "load_baseline_sql",
    "enable_wal",
    "ensure_schema_migrations",
    "mark_baseline_applied",
    "apply_migrations",
]

# v51: 38项#22 兴趣源两表（interest_feeds 授权 / interest_feed_items 素材）
SCHEMA_VERSION = 51

BASELINE_NAME = "v051_baseline"
BASELINE_FILENAME = f"{BASELINE_NAME}.sql"
BASELINE_PATH = Path(__file__).resolve().parent / BASELINE_FILENAME

# 迁移台账：版本号主键 + 应用时刻 + 迁移名。存在即证明本库跑过基线。
_SCHEMA_MIGRATIONS_DDL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL,
    name       TEXT NOT NULL
)
"""


@functools.lru_cache(maxsize=1)
def load_baseline_sql() -> str:
    """读取 v51 基线 DDL 全文（进程内只读一次盘）。"""
    return BASELINE_PATH.read_text(encoding="utf-8")


def enable_wal(conn) -> None:
    """切 WAL 日志模式；并发冷启动时等待另一个进程完成切换。"""
    for attempt in range(20):
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            return
        except OPERATIONAL_ERRORS as exc:
            if "locked" not in str(exc).lower() or attempt == 19:
                raise
            time.sleep(0.05 * (attempt + 1))


def ensure_schema_migrations(conn) -> None:
    """建迁移台账表（已存在则什么都不做）。"""
    conn.execute(_SCHEMA_MIGRATIONS_DDL)


def mark_baseline_applied(conn) -> None:
    """把基线版本记进台账（``INSERT OR IGNORE``：同一库只记一次）。"""
    ensure_schema_migrations(conn)
    conn.execute(
        "INSERT OR IGNORE INTO schema_migrations (version, applied_at, name) "
        "VALUES (?, ?, ?)",
        (SCHEMA_VERSION, iso_now(), BASELINE_NAME),
    )


def apply_migrations(conn) -> int:
    """把库升级到 ``SCHEMA_VERSION``，返回目标版本号。

    步骤（顺序不能换）：
    1. 连接级 PRAGMA：busy_timeout / WAL / synchronous=NORMAL；
    2. 建台账表（先于基线脚本，脚本自身不建这张表）；
    3. 跑基线 DDL（表 + 索引 + 4 个级联触发器）；
    4. 逐列补列（旧库缺列）+ 两次数据回填（身份合并、仪表盘历史）；
    5. 台账记 (51, now, v051_baseline) 与 ``PRAGMA user_version``；
    6. 提交。

    台账行放在基线脚本之后写：脚本若中途失败，库不会被标记成「已到 v51」。
    """
    conn.execute("PRAGMA busy_timeout = 5000")
    enable_wal(conn)
    conn.execute("PRAGMA synchronous = NORMAL")

    ensure_schema_migrations(conn)
    conn.executescript(load_baseline_sql())
    _add_missing_columns(conn)
    _migrate_legacy_user_identity(conn)
    _backfill_dashboard_history(conn)
    mark_baseline_applied(conn)
    mark_schema_current(conn, SCHEMA_VERSION)
    conn.commit()
    return SCHEMA_VERSION


# ---- 以下四段从 backend/core/userdb.py 逐字搬出（仅把 self.conn 换成 conn）----


def _add_missing_columns(conn) -> None:
    """旧库补列：每段都可重复执行（列已存在则静默跳过）。"""
    # v47 岗位一：knowledge_opinions 增加 superseded_by 列（旧库 ALTER 补齐）
    opinion_columns = {
        row[1] for row in conn.execute("PRAGMA table_info(knowledge_opinions)")
    }
    if "superseded_by" not in opinion_columns:
        conn.execute(
            "ALTER TABLE knowledge_opinions ADD COLUMN superseded_by INTEGER"
        )
    # v48 岗位二：user_profile 增加 status 列（旧库 ALTER 补齐；旧行全部 active）
    profile_columns = {
        row[1] for row in conn.execute("PRAGMA table_info(user_profile)")
    }
    if "status" not in profile_columns:
        conn.execute(
            "ALTER TABLE user_profile ADD COLUMN status TEXT NOT NULL DEFAULT 'active'"
        )
    # L01：kb_documents 增加来源与解析版本列（旧库 ALTER 补齐）
    # L02：共创壳增加 subtype 与结构化大纲列（旧库 ALTER 补齐）
    writing_columns = {
        row[1] for row in conn.execute("PRAGMA table_info(activity_writings)")
    }
    for column, definition in (
        ("subtype", "TEXT NOT NULL DEFAULT 'story'"),
        ("structured_outline_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("outline_version", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if column not in writing_columns:
            conn.execute(
                f"ALTER TABLE activity_writings ADD COLUMN {column} {definition}")
    kb_columns = {row[1] for row in conn.execute("PRAGMA table_info(kb_documents)")}
    for column, definition in (
        ("source_url", "TEXT"),
        ("source_hash", "TEXT"),
        ("parser_version", "TEXT"),
    ):
        if column not in kb_columns:
            conn.execute(f"ALTER TABLE kb_documents ADD COLUMN {column} {definition}")
    policy_columns = {row[1] for row in conn.execute("PRAGMA table_info(memory_policy)")}
    for column, definition in (
        ("source_message_ids", "TEXT NOT NULL DEFAULT '[]'"),
        ("first_observed_at", "TEXT"),
    ):
        if column not in policy_columns:
            conn.execute(f"ALTER TABLE memory_policy ADD COLUMN {column} {definition}")
    # v41：页面变化与“已通知”分离。旧库已有 last_hash 视为已建立且已通知的
    # 基线，避免升级后把历史页面误报为一次新变化。
    watch_columns = {row[1] for row in conn.execute("PRAGMA table_info(watches)")}
    if "last_notified_hash" not in watch_columns:
        conn.execute(
            "ALTER TABLE watches ADD COLUMN last_notified_hash TEXT NOT NULL DEFAULT ''"
        )
        conn.execute(
            "UPDATE watches SET last_notified_hash=last_hash WHERE last_hash<>''"
        )
    # 兼容旧库：补上 style_profile 列
    try:
        conn.execute("ALTER TABLE users ADD COLUMN style_profile TEXT")
    except OPERATIONAL_ERRORS:
        pass
    # P1-05：important_dates 补 namespace 列（角色纪念日/用户真实日子分流）
    try:
        conn.execute(
            "ALTER TABLE important_dates ADD COLUMN namespace TEXT NOT NULL DEFAULT 'user_real'"
        )
    except OPERATIONAL_ERRORS:
        pass
    # P2-03：promises 补对称约定列；旧 pending 状态统一迁移为 open
    for col_decl in (
        "owner TEXT NOT NULL DEFAULT 'user'",
        "due_at TEXT",
        "action_kind TEXT",
        "namespace TEXT NOT NULL DEFAULT 'user_real'",
        "source_message_id INTEGER",
        "promise_hash TEXT",
    ):
        try:
            conn.execute(f"ALTER TABLE promises ADD COLUMN {col_decl}")
        except OPERATIONAL_ERRORS:
            pass
    conn.execute("UPDATE promises SET status='open' WHERE status='pending'")
    # P2-01：users 补 trust/intimacy 两列（NULL=未迁移，首次回填=旧 affection）
    for col in ("trust", "intimacy"):
        try:
            conn.execute(f"ALTER TABLE users ADD COLUMN {col} INTEGER")
        except OPERATIONAL_ERRORS:
            pass
    # P2-01 首次迁移：仅回填 NULL（判据=trust IS NULL），二次运行零副作用
    conn.execute(
        "UPDATE users SET trust = affection, intimacy = affection WHERE trust IS NULL"
    )
    # 兼容旧库：long_memory 补 pinned 列（用户显式要求记住的记忆不被轮转清理）
    try:
        conn.execute(
            "ALTER TABLE long_memory ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0"
        )
    except OPERATIONAL_ERRORS:
        pass
    # 心情系统字段（旧库迁移）
    try:
        conn.execute("ALTER TABLE users ADD COLUMN mood_value INTEGER NOT NULL DEFAULT 60")
    except OPERATIONAL_ERRORS:
        pass
    try:
        conn.execute("ALTER TABLE users ADD COLUMN mood_updated_at TEXT")
    except OPERATIONAL_ERRORS:
        pass
    # C5 养成仪表盘：旧 affection_log 补绝对值列，便于准确画历史曲线。
    try:
        conn.execute("ALTER TABLE affection_log ADD COLUMN value INTEGER")
    except OPERATIONAL_ERRORS:
        pass
    # 旧库迁移：user_meta 补 last_profile_msg_id 列
    try:
        conn.execute("ALTER TABLE user_meta ADD COLUMN last_profile_msg_id INTEGER NOT NULL DEFAULT 0")
    except OPERATIONAL_ERRORS:
        pass
    # 旧库迁移：stickers 补 emotion 列
    try:
        conn.execute("ALTER TABLE stickers ADD COLUMN emotion TEXT NOT NULL DEFAULT ''")
    except OPERATIONAL_ERRORS:
        pass
    # 旧库迁移：tasks 补 blocked_reason 列
    try:
        conn.execute("ALTER TABLE tasks ADD COLUMN blocked_reason TEXT NOT NULL DEFAULT ''")
    except OPERATIONAL_ERRORS:
        pass
    # v2 记忆溯源：旧事实保守标为 legacy/中等置信度，保持原有召回行为。
    fact_columns = (
        ("source_type", "TEXT NOT NULL DEFAULT 'legacy'"),
        ("source_message_ids", "TEXT NOT NULL DEFAULT '[]'"),
        ("confidence", "REAL NOT NULL DEFAULT 0.5"),
        ("verified_at", "TEXT"),
        ("expires_at", "TEXT"),
        ("pinned", "INTEGER NOT NULL DEFAULT 0"),
        ("surface_policy", "TEXT NOT NULL DEFAULT 'normal'"),
        ("status", "TEXT NOT NULL DEFAULT 'active'"),
        ("conflicts_with_fact_id", "INTEGER"),
    )
    for column, definition in fact_columns:
        try:
            conn.execute(f"ALTER TABLE facts ADD COLUMN {column} {definition}")
        except OPERATIONAL_ERRORS:
            pass
    # M3.2 专注陪伴：activities 复用为 focus 类型的计时字段（旧库迁移）。
    # 幂等：列已存在时 ALTER 报 duplicate column，按惯例静默跳过。
    for statement in (
        "ALTER TABLE activities ADD COLUMN planned_minutes INTEGER",
        "ALTER TABLE activities ADD COLUMN remaining_seconds INTEGER",
        "ALTER TABLE activities ADD COLUMN ends_at TEXT",
    ):
        try:
            conn.execute(statement)
        except OPERATIONAL_ERRORS:
            pass


def _backfill_dashboard_history(conn) -> None:
    """为升级前数据补齐可画曲线的绝对值，并给现有用户留一枚心情锚点。"""
    affection_by_user: dict[str, int] = {}
    rows = conn.execute(
        "SELECT id, user_id, delta, value FROM affection_log ORDER BY user_id, ts, id"
    ).fetchall()
    for row in rows:
        current = affection_by_user.get(row["user_id"], 0)
        if row["value"] is None:
            current = max(0, min(100, current + int(row["delta"])))
            conn.execute(
                "UPDATE affection_log SET value = ? WHERE id = ?", (current, row["id"])
            )
        else:
            current = max(0, min(100, int(row["value"])))
        affection_by_user[row["user_id"]] = current

    now = datetime.now().isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO mood_log (user_id, value, ts) "
        "SELECT u.user_id, COALESCE(u.mood_value, 60), "
        "COALESCE(u.mood_updated_at, ?) FROM users u "
        "WHERE NOT EXISTS (SELECT 1 FROM mood_log m WHERE m.user_id = u.user_id)",
        (now,),
    )


def _migrate_legacy_user_identity(conn, legacy: str = "session_current",
                                  target: str = "assistant-main") -> None:
    """把旧身份（legacy）名下所有数据合并到统一身份（target）。幂等。

    - users：好感度取两者较大值，昵称/恋人/日期取 target 缺失时回填 legacy；
    - 其余表：把 legacy 的行改挂到 target（user_id 列 UPDATE）；有唯一约束的
      表（user_meta / kv_store / diary）用 INSERT OR IGNORE 兜底避免主键冲突。
    """
    legacy_row = conn.execute(
        "SELECT * FROM users WHERE user_id = ?", (legacy,)
    ).fetchone()
    if legacy_row is None:
        return
    target_row = conn.execute(
        "SELECT * FROM users WHERE user_id = ?", (target,)
    ).fetchone()
    if target_row is None:
        # target 不存在：直接把 legacy 的 users 行改名即可（其余表仍走 UPDATE）
        conn.execute(
            "UPDATE users SET user_id = ? WHERE user_id = ?", (target, legacy)
        )
    else:
        # 双方都存在：好感度取较大，昵称/恋人确认/日期取 target 缺失时回填 legacy
        merged_affection = max(target_row["affection"], legacy_row["affection"])
        nickname = target_row["nickname_pref"] or legacy_row["nickname_pref"]
        lover = max(target_row["lover_confirm"], legacy_row["lover_confirm"])
        first_chat = max(target_row["first_chat_done"], legacy_row["first_chat_done"])
        last_chat = target_row["last_chat_date"] or legacy_row["last_chat_date"]
        last_batch = target_row["last_batch_date"] or legacy_row["last_batch_date"]
        mood = max(target_row["mood_value"], legacy_row["mood_value"])
        mood_updated = target_row["mood_updated_at"] or legacy_row["mood_updated_at"]
        style = target_row["style_profile"] or legacy_row["style_profile"]
        # P3-8：两维同样取 max——此前 legacy 侧的信任/亲密积累被静默丢弃，
        # 打破 P2-01 不变量（dashboard 读 users.affection 与两维矛盾）
        merged_trust = max(target_row["trust"] or 0, legacy_row["trust"] or 0)
        merged_intimacy = max(target_row["intimacy"] or 0, legacy_row["intimacy"] or 0)
        conn.execute(
            "UPDATE users SET affection=?, nickname_pref=?, lover_confirm=?, "
            "first_chat_done=?, last_chat_date=?, last_batch_date=?, "
            "mood_value=?, mood_updated_at=?, style_profile=?, trust=?, intimacy=? "
            "WHERE user_id=?",
            (merged_affection, nickname, lover, first_chat, last_chat, last_batch,
             mood, mood_updated, style, merged_trust, merged_intimacy, target),
        )
        conn.execute("DELETE FROM users WHERE user_id = ?", (legacy,))

    # 有唯一约束、直接 UPDATE 可能主键冲突的表：先删 target 侧可能冲突的行再改，
    # 或改用 INSERT OR IGNORE。这里统一策略：把 legacy 行改挂 target 时，
    # 若 target 已有同名 key，保留 target 原值（legacy 行删除）。
    for table in ("user_meta",):
        conn.execute(
            f"INSERT OR IGNORE INTO {table} (user_id, last_fact_msg_id, last_profile_msg_id) "
            f"SELECT ?, last_fact_msg_id, last_profile_msg_id FROM {table} WHERE user_id = ?",
            (target, legacy),
        )
        conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (legacy,))

    # kv_store：复合主键 (user_id, key)，逐 key 迁移，target 已有则跳过
    legacy_kvs = conn.execute(
        "SELECT key, value FROM kv_store WHERE user_id = ?", (legacy,)
    ).fetchall()
    for kv in legacy_kvs:
        conn.execute(
            "INSERT OR IGNORE INTO kv_store (user_id, key, value) VALUES (?, ?, ?)",
            (target, kv["key"], kv["value"]),
        )
    conn.execute("DELETE FROM kv_store WHERE user_id = ?", (legacy,))

    # diary：唯一约束 (user_id, date)，同样逐行 INSERT OR IGNORE
    legacy_diaries = conn.execute(
        "SELECT date, content, mood, ts FROM diary WHERE user_id = ?", (legacy,)
    ).fetchall()
    for d in legacy_diaries:
        conn.execute(
            "INSERT OR IGNORE INTO diary (user_id, date, content, mood, ts) VALUES (?, ?, ?, ?, ?)",
            (target, d["date"], d["content"], d["mood"], d["ts"]),
        )
    conn.execute("DELETE FROM diary WHERE user_id = ?", (legacy,))

    # research_reports：period 在同一用户内唯一，目标侧已有则保留目标。
    legacy_reports = conn.execute(
        "SELECT period, title, content, ts FROM research_reports WHERE user_id = ?", (legacy,)
    ).fetchall()
    for report in legacy_reports:
        conn.execute(
            "INSERT OR IGNORE INTO research_reports (user_id, period, title, content, ts) "
            "VALUES (?, ?, ?, ?, ?)",
            (target, report["period"], report["title"], report["content"], report["ts"]),
        )
    conn.execute("DELETE FROM research_reports WHERE user_id = ?", (legacy,))

    # 其余「纯 append」表：直接把 user_id 改挂 target（无唯一约束冲突风险）
    for table in (
        "messages", "long_memory", "facts", "affection_log", "important_dates",
        "mood_log", "stickers", "user_profile", "user_terms", "user_style_map", "triples", "tasks",
        "promises", "usage_log", "kb_documents", "kb_chunks", "activities", "activity_notes",
        "activity_goals", "goal_progress", "profile_evolution_log", "her_statements",
    ):
        conn.execute(
            f"UPDATE {table} SET user_id = ? WHERE user_id = ?", (target, legacy)
        )
