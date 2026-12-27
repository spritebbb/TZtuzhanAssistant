# -*- coding: utf-8 -*-
"""M1/E03 关系导出与恢复：用户可以带走、预览和恢复这段关系。

设计约束（TECH-PLAN M1 退出标准：导出→新临时数据目录恢复→关键计数与引用一致）：
- 选择性导出：按类别（identity/memory/milestones/life/tasks/activities/
  events/knowledge/conversations）选择。仅未指定类别的完整备份携带
  kv_registry 标记 export=True 的持久关系状态。
- 恢复预览：先校验格式、schema 版本、引用完整性（含跨类别引用），再展示
  将写入的计数；不做静默覆盖。
- 恢复写入当前 bot.db 的目标命名空间：要求目标命名空间为空；主键一律重新
  分配（整数主键按 AUTOINCREMENT，文本主键如 tavern_sessions 的 uuid 重新
  生成）——主键在 bot.db 内全局唯一且不含 user_id，原样保留会让同一份备份
  恢复进第二个命名空间时主键冲突；引用列按映射重建，user_id 文本列一律
  重写为目标命名空间。
- 恢复完成后向量库与 SQLite 可能暂时不一致：SQLite 是唯一权威源，由
  vector_store.rebuild_all 的既有机制在 embedding 就绪时全量重灌。
"""
from __future__ import annotations

import json
import uuid
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime

from ..storage.db_gateway import gateway
from ..storage import restore_guard
from . import fact_sources
from .kv_registry import match_spec
from .userdb import db

BUNDLE_KIND = "tuzhan-relationship-bundle"
BUNDLE_VERSION = 1

# 主键别名表：主键列不叫 id、且主键值就是别一张表的外键（activity_lists.
# activity_id 即 activities.id）。preview 的引用校验与 restore 的 id_maps
# 登记都按此表取行主键；通用循环只重命名 "id" 主键，这类表由此表兜住。
_BUNDLE_PK: dict[str, str] = {
    "activity_lists": "activity_id",
    "activity_writings": "activity_id",
}

# 类别 → 表清单（导出与恢复顺序无关；全部表都在 userdb.reset 双清单里）
CATEGORIES: dict[str, tuple[str, ...]] = {
    "identity": ("users", "user_meta"),
    "memory": ("facts", "long_memory", "triples", "user_profile", "user_terms", "user_style_map",
               "memory_policy", "memory_annotations", "first_occurrences", "aesthetic_preferences",
               "learning_candidates", "manager_memories", "user_preferences", "profile_evolution_log"),
    "milestones": ("affection_log", "mood_log", "unlocks", "important_dates"),
    "life": ("diary", "research_reports", "stickers", "future_letters", "relationship_snapshots", "dual_perspectives", "relationship_versions", "character_life_events", "reunion_arcs", "companion_requests", "source_links",
             "persona_evolution_log", "tavern_sessions", "her_statements"),
    "tasks": ("tasks", "promises", "open_questions", "watches"),
    "activities": (
        "activities", "activity_notes", "activity_viewpoints", "activity_goals",
        "goal_progress", "activity_writings", "writing_turns", "artifacts",
        "reading_segments", "reading_bookmarks", "observation_entries", "artifact_placements",
        "activity_lists", "list_items",
    ),
    "events": ("relationship_events", "pending_thoughts", "relationship_style_evidence",
               "domain_trust_events", "domain_trust_snapshot", "event_chains",
               "relationship_dimension_ledger", "humor_usage"),
    "knowledge": ("kb_documents", "kb_chunks", "document_segments", "knowledge_opinions", "knowledge_opinion_sources",
                  "knowledge_opinion_decisions",
                  "shared_resources", "resource_grants"),
    "conversations": ("messages",),
}

# 事件/心事的 source_type → 被引用表（payload 里的来源声明）
_SOURCE_TABLE_BY_TYPE = {
    "relationship_event": "relationship_events",
    "event": "relationship_events",
    "artifact": "artifacts",
    "knowledge_opinion": "knowledge_opinions",
    "knowledge": "kb_documents",
    "activity": "activities",
    "promise": "promises",
    "fact": "facts",
    "important_date": "important_dates",
    "future_letter": "future_letters",
    "relationship_snapshot": "relationship_snapshots",
    "character_life": "character_life_events",
    "diary": "diary",
    "research": "research_reports",
}

_OWNER_TABLE_BY_TYPE = {
    "diary": "diary",
    "research": "research_reports",
    "promise": "promises",
    "artifact": "artifacts",
}

_SHARED_RESOURCE_TABLE_BY_TYPE = {
    "kb_document": "kb_documents",
    "artifact": "artifacts",
    "writing": "activity_writings",
    "list": "activity_lists",
}

_SNAPSHOT_MANIFEST_TABLE_BY_TYPE = {
    "relationship_event": "relationship_events",
    "artifact": "artifacts",
    "diary": "diary",
    "user_term": "user_terms",
    "activity_viewpoint": "activity_viewpoints",
}


class BundleError(ValueError):
    """导出/恢复的可预期业务错误。"""


# ---- 引用规则：(所在表, 取引用函数 row → (被引用表, 值) | None, 列名) ----

def _rule_static(table: str, column: str, ref_table: str, sentinels=frozenset({0})):
    def ref(row: dict):
        value = row.get(column)
        if value is None or int(value) in sentinels:
            return None
        return ref_table, int(value)

    return (table, ref, column)


def _rule_dynamic(
    table: str,
    column: str,
    type_column: str,
    table_map: dict[str, str] = _SOURCE_TABLE_BY_TYPE,
):
    def ref(row: dict):
        value = row.get(column)
        if value is None:
            return None
        # source_id=0 是各来源模块的哨兵语义（占位、不指向真实行）——
        # important_date 事件、完成共读的 book_summary 等既有写入均如此，
        # 不参与引用完整性校验。
        if int(value) == 0:
            return None
        ref_table = table_map.get(str(row.get(type_column) or ""))
        if ref_table is None:
            return None
        return ref_table, int(value)

    return (table, ref, column)


_REFERENCE_RULES = (
    _rule_static("artifact_placements", "artifact_id", "artifacts", frozenset()),
    _rule_dynamic("aesthetic_preferences", "source_id", "source_type"),
    _rule_static("resource_grants", "resource_id", "shared_resources", frozenset()),
    _rule_dynamic("shared_resources", "resource_id", "resource_type", _SHARED_RESOURCE_TABLE_BY_TYPE),
    _rule_static("persona_evolution_log", "source_event_id", "relationship_events", frozenset()),
    _rule_static("activity_notes", "activity_id", "activities"),
    _rule_static("reading_segments", "activity_id", "activities"),
    _rule_static("observation_entries", "activity_id", "activities"),
    _rule_static("reading_bookmarks", "segment_id", "reading_segments"),
    _rule_static("activity_viewpoints", "activity_id", "activities"),
    _rule_static("activity_goals", "activity_id", "activities"),
    _rule_static("goal_progress", "activity_id", "activities"),
    _rule_static("activity_writings", "activity_id", "activities"),
    _rule_static("writing_turns", "activity_id", "activities"),
    _rule_static("kb_chunks", "doc_id", "kb_documents"),
    _rule_static("knowledge_opinions", "document_id", "kb_documents"),
    _rule_static("knowledge_opinions", "superseded_by", "knowledge_opinions", frozenset()),
    _rule_static("knowledge_opinion_sources", "opinion_id", "knowledge_opinions"),
    _rule_static("knowledge_opinion_decisions", "new_opinion_id", "knowledge_opinions", frozenset()),
    _rule_static("knowledge_opinion_decisions", "target_opinion_id", "knowledge_opinions", frozenset()),
    _rule_static("profile_evolution_log", "old_id", "user_profile", frozenset()),
    _rule_static("profile_evolution_log", "new_id", "user_profile", frozenset()),
    _rule_static("knowledge_opinion_sources", "chunk_id", "kb_chunks"),
    _rule_static("activities", "document_id", "kb_documents"),
    # 换机漏表批（DF-1）：activity_lists 主键即 activities.id（rowid alias），
    # 走通用引用重写后 id_maps 记录的新值与 activities 一致，list_items 再对齐。
    _rule_static("activity_lists", "activity_id", "activities"),
    _rule_static("list_items", "activity_id", "activity_lists"),
    _rule_static("relationship_dimension_ledger", "event_id", "relationship_events"),
    _rule_static("event_chains", "source_event_id", "relationship_events"),
    _rule_static("event_chains", "result_id", "pending_thoughts"),
    _rule_static("humor_usage", "term_id", "user_terms"),
    _rule_static("document_segments", "document_id", "kb_documents"),
    _rule_static("facts", "conflicts_with_fact_id", "facts", frozenset()),
    _rule_static("memory_policy", "fact_id", "facts", frozenset()),
    _rule_static("memory_annotations", "fact_id", "facts", frozenset()),
    _rule_static("memory_annotations", "source_event_id", "relationship_events", frozenset()),
    _rule_static("first_occurrences", "source_event_id", "relationship_events", frozenset()),
    _rule_static("future_letters", "goal_id", "activities"),
    _rule_static("future_letters", "unlocked_by_event_id", "relationship_events", frozenset()),
    _rule_static("reunion_arcs", "source_snapshot_id", "character_life_events", frozenset()),
    _rule_static("relationship_style_evidence", "event_id", "relationship_events", frozenset()),
    _rule_static("domain_trust_events", "event_id", "relationship_events", frozenset()),
    _rule_static("companion_requests", "life_event_id", "character_life_events", frozenset()),
    # open_questions.source_message_id 指向 messages（不属于关系包）：按
    # memory_policy.source_message_ids 先例不建引用规则，恢复时统一清空。
    _rule_dynamic("artifacts", "source_id", "source_type"),
    _rule_dynamic("source_links", "owner_id", "owner_type", _OWNER_TABLE_BY_TYPE),
    _rule_dynamic("source_links", "source_id", "source_type"),
    _rule_dynamic("relationship_events", "source_id", "source_type"),
    _rule_dynamic("pending_thoughts", "source_id", "source_type"),
)


def _row_to_dict(row) -> dict:
    return {key: row[key] for key in row.keys()}


def _table_names() -> set[str]:
    with gateway.read() as conn:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    return {row["name"] for row in rows}


def _current_schema_version() -> int:
    from .userdb import _SCHEMA_VERSION

    return int(_SCHEMA_VERSION)


def _checked_categories(categories: object) -> list[str]:
    """空选择、未知类别和重复项都不能扩大备份范围。"""
    if not isinstance(categories, list) or not categories:
        raise BundleError("请至少选择一个导出类别")
    if any(not isinstance(name, str) or name not in CATEGORIES for name in categories):
        raise BundleError("未知的数据类别")
    if len(set(categories)) != len(categories):
        raise BundleError("导出类别重复")
    return list(categories)


def _portable_correction(row: dict) -> None:
    """纠正审计的前值仅留在本机。旧包有时还会把前值放在 object。"""
    if row.get("event_type") != "memory_corrected":
        return
    try:
        payload = json.loads(row.get("payload_json") or "{}")
    except (TypeError, ValueError):
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    old = payload.pop("old", None)
    if old and row.get("object") == old:
        row["object"] = payload.get("new") or ""
    row["payload_json"] = json.dumps(payload, ensure_ascii=False)


def _orphan_fact_rows(conn, user_id, data):
    """删除后仍可能有迟到的事件。仅导出事件时也要核对来源，不将事实正文加进包。"""
    excluded = set()
    for table in ("relationship_events", "pending_thoughts"):
        if not data.get(table):
            continue
        rows = conn.execute(
            f"SELECT r.id FROM {table} r WHERE r.user_id=? AND r.source_type='fact' "
            "AND r.source_id>0 AND NOT EXISTS "
            "(SELECT 1 FROM facts f WHERE f.user_id=r.user_id AND f.id=r.source_id)",
            (user_id,),
        )
        excluded.update((table, row["id"]) for row in rows)
    return excluded


def _omit_revoked(data, counts, excluded):
    """不导出已撤销的审计占位行及仅依赖它们的二级记录。其他引用仍须完整校验。"""
    for row in data.get("relationship_events", []):
        if row["status"] == "forgotten":
            excluded.add(("relationship_events", row["id"]))
        else:
            _portable_correction(row)
    for row in data.get("pending_thoughts", []):
        if row["status"] == "dismissed" and not row["content"]:
            excluded.add(("pending_thoughts", row["id"]))
    if not excluded:
        return
    previous = 0
    while previous != len(excluded):
        previous = len(excluded)
        for table, ref, _ in _REFERENCE_RULES:
            for row in data.get(table, []):
                if row.get("id") is not None and ref(row) in excluded:
                    excluded.add((table, row["id"]))
    for category in counts.values():
        for table in category:
            data[table] = [r for r in data[table] if (table, r.get("id")) not in excluded]
            category[table] = len(data[table])


_MEMORY_CATEGORIES = {"memory", "events", "conversations", "milestones"}


def _stale_memory(bundle):
    if not set(bundle.get("categories") or ()) & _MEMORY_CATEGORIES:
        return False
    source = bundle.get("source_user_id")
    if not isinstance(source, str) or not source:
        return True
    current = fact_sources.epoch(source)
    if current and bundle.get("fact_epoch") != current:
        return True
    token = bundle.get("restore_generation")
    # 仅有库内 epoch 不能证明没有恢复旧库。纪念日等派生记忆也必须核对。
    if not isinstance(token, str) or not token:
        return True
    try:
        return token != restore_guard.owner_generation(gateway.data_dir, source)
    except (OSError, restore_guard.RestoreBlocked):
        return True


def export_bundle(user_id: str, categories: list[str] | None = None) -> dict:
    """导出一个人格命名空间的全部（或选定类别的）关系数据。"""
    known = _table_names()
    include_state = categories is None
    selected = list(CATEGORIES) if include_state else _checked_categories(categories)

    data: dict[str, list[dict]] = {}
    counts: dict[str, dict[str, int]] = {}
    with gateway.read() as conn:
        snapshot = fact_sources.epoch(user_id)
        generation = (restore_guard.owner_generation(gateway.data_dir, user_id, create=True)
                      if _MEMORY_CATEGORIES.intersection(selected) else None)
        for category in selected:
            tables: dict[str, int] = {}
            for table in CATEGORIES[category]:
                if table not in known:
                    continue
                rows = conn.execute(
                    f"SELECT * FROM {table} WHERE user_id = ?", (user_id,)
                ).fetchall()
                data[table] = [_row_to_dict(row) for row in rows]
                if table == "kb_documents":
                    # 关系 JSON 只携带分块和元数据，不携带原件或本机文件权限。
                    for doc in data[table]:
                        doc["stored_path"] = ""
                tables[table] = len(data[table])
            counts[category] = tables

        excluded = _orphan_fact_rows(conn, user_id, data)
        # 选择性导出从 KV 仅读取来源映射。映射与各表共用一次读锁。
        kv_rows = []
        if include_state or "messages" in data:
            query = "SELECT key, value FROM kv_store WHERE user_id = ?"
            if not include_state:
                query += " AND key GLOB 'facts:origin:*'"
            kv_rows = conn.execute(query, (user_id,)).fetchall()

    _omit_revoked(data, counts, excluded)
    kv_export = _portable_state({row["key"]: row["value"] for row in kv_rows}) if include_state else {}
    bundle = {
        "kind": BUNDLE_KIND,
        "version": BUNDLE_VERSION,
        "schema_version": _current_schema_version(),
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "source_user_id": user_id,
        "fact_epoch": snapshot,
        "restore_generation": generation,
        "fact_links": fact_sources.bundle_links(data, kv_rows),
        "categories": selected,
        "counts": counts,
        "kv": {
            "included": include_state,
            "exported": kv_export,
            "skipped_by_registry": len(kv_rows) - len(kv_export) if include_state else 0,
        },
        "data": data,
    }
    _check_export_epoch(bundle)
    return bundle


def _check_export_epoch(bundle: dict) -> None:
    if _stale_memory(bundle):
        raise BundleError("导出期间记忆已变更，请重新导出")


def export_bundle_json(user_id: str, categories: list[str] | None = None) -> str:
    """下载前再次核对撤销版本，覆盖大包序列化期间发生的删除。"""
    bundle = export_bundle(user_id, categories)
    raw = bundle_to_json(bundle)
    _check_export_epoch(bundle)
    return raw


def _portable_state(entries: dict) -> dict[str, str]:
    return {
        key: value for key, value in entries.items()
        if isinstance(key, str) and isinstance(value, str)
        and (spec := match_spec(key)) is not None and spec.export
    }


def _validate_references(data: dict[str, list[dict]]) -> list[str]:
    errors: list[str] = []
    for table, ref_fn, _column in _REFERENCE_RULES:
        rows = data.get(table) or []
        if not rows:
            continue
        broken = False
        for row in rows:
            pointed = ref_fn(row)
            if pointed is None:
                continue
            ref_table, value = pointed
            ref_rows = data.get(ref_table)
            if ref_rows is None:
                errors.append(
                    f"类别不完整：{table}.{_column_label(table, ref_fn)} 引用了"
                    f" {ref_table}，但备份里没有该表（请导出完整类别组合）"
                )
                broken = True
                break
            if not any(
                int(candidate.get(_BUNDLE_PK.get(ref_table, "id")) or 0) == value
                for candidate in ref_rows
            ):
                errors.append(f"引用断裂：{table} 的 {ref_table}.id={value} 在备份中不存在")
                broken = True
                break
        if broken:
            continue
    for snapshot in data.get("relationship_snapshots") or []:
        try:
            manifest = json.loads(snapshot.get("source_manifest_json") or "{}")
        except (json.JSONDecodeError, TypeError):
            errors.append("关系快照的来源清单不是有效 JSON")
            continue
        for item in manifest.get("items") or []:
            source_type = str(item.get("type") or "")
            ref_table = _SNAPSHOT_MANIFEST_TABLE_BY_TYPE.get(source_type)
            if ref_table is None:
                errors.append(f"关系快照含未知来源类型：{source_type or '?'}")
                continue
            ref_rows = data.get(ref_table)
            if ref_rows is None:
                errors.append(
                    f"类别不完整：关系快照来源引用了 {ref_table}，但备份里没有该表"
                )
                continue
            try:
                source_id = int(item.get("id"))
            except (TypeError, ValueError):
                errors.append(f"关系快照的 {source_type} 来源 id 无效")
                continue
            if not any(int(row.get("id") or 0) == source_id for row in ref_rows):
                errors.append(
                    f"引用断裂：关系快照的 {source_type}.id={source_id} 在备份中不存在"
                )
    return errors


def _remap_snapshot_manifests(
    data: dict[str, list[dict]], id_maps: dict[str, dict[int, int]], target_user_id: str
) -> None:
    """恢复后二阶段重写冻结清单的来源 id，使其指向目标命名空间的新行。"""
    for source_row in data.get("relationship_snapshots") or []:
        old_snapshot_id = int(source_row["id"])
        new_snapshot_id = id_maps.get("relationship_snapshots", {}).get(old_snapshot_id)
        if new_snapshot_id is None:
            continue
        manifest = json.loads(source_row.get("source_manifest_json") or "{}")
        for item in manifest.get("items") or []:
            ref_table = _SNAPSHOT_MANIFEST_TABLE_BY_TYPE[str(item["type"])]
            item["id"] = id_maps[ref_table][int(item["id"])]
        with gateway.transaction() as conn:
            conn.execute(
                "UPDATE relationship_snapshots SET source_manifest_json = ? "
                "WHERE id = ? AND user_id = ?",
                (json.dumps(manifest, ensure_ascii=False), new_snapshot_id, target_user_id),
            )


def _column_label(table: str, ref_fn: Callable) -> str:
    for rule_table, _fn, column in _REFERENCE_RULES:
        if rule_table == table and _fn == ref_fn:
            return column
    return "?"


def preview_restore(bundle: dict, target_user_id: str) -> dict:
    """恢复预览与正式写入使用同一份校验和状态筛选逻辑。"""
    preview, _ = _prepare_restore(bundle, target_user_id)
    return preview


def _prepare_restore(bundle: dict, target_user_id: str) -> tuple[dict, dict[str, str]]:
    errors: list[str] = []
    if not isinstance(bundle, dict) or bundle.get("kind") != BUNDLE_KIND:
        raise BundleError("这不是本助手导出的关系备份文件")
    if int(bundle.get("version") or 0) != BUNDLE_VERSION:
        errors.append(f"备份格式版本不支持：{bundle.get('version')}（需要 {BUNDLE_VERSION}）")
    bundle_schema = int(bundle.get("schema_version") or 0)
    current_schema = _current_schema_version()
    if bundle_schema != current_schema:
        errors.append(
            f"备份 schema v{bundle_schema} 与当前 v{current_schema} 不一致；"
            "请在相同版本的应用间迁移，避免列缺失导致静默丢数据"
        )
    data = bundle.get("data") or {}
    if not isinstance(data, dict) or not data:
        errors.append("备份里没有可恢复的数据")
        data = {}

    try:
        selected = _checked_categories(bundle.get("categories"))
    except BundleError as exc:
        errors.append(str(exc))
        selected = []
    allowed_tables = {t for category in selected for t in CATEGORIES[category]}
    smuggled = sorted(t for t in data if t not in allowed_tables)
    if smuggled:
        errors.append(f"备份包含不属于关系包所选类别的表：{'、'.join(smuggled[:5])}")
        # 未通过白名单的表名不参与后续引用或数据库查询。
        data = {t: rows for t, rows in data.items() if t in allowed_tables}

    if any(not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows)
           for rows in data.values()):
        errors.append("备份的数据行格式无效")
        data = {}

    # v1 旧包没有 included。用类别和实际表双重核对，旧选择包中多带的状态只计数。
    kv = bundle.get("kv", {})
    entries = kv.get("exported", {}) if isinstance(kv, dict) else None
    if not isinstance(entries, dict) or not isinstance(kv.get("included", True), bool):
        errors.append("备份的关系状态格式无效")
        entries, kv = {}, {}
    full = (
        set(selected) == set(CATEGORIES) and set(data) == allowed_tables
        and kv.get("included", True)
    )
    kv_export = _portable_state(entries) if full else {}
    if any(row.get("status") == "forgotten" for row in data.get("relationship_events", [])):
        errors.append("备份包含已撤销的事件，请使用清理后的备份")

    known = _table_names()
    counts = {table: len(rows) for table, rows in data.items()}
    errors.extend(_validate_references(data))
    if not fact_sources.valid_links(data, bundle.get("fact_links", [])):
        errors.append("记忆来源关联不完整或消息角色不符")
    if selected and _stale_memory(bundle):
        errors.append("此关系包的撤销记录已变化或无法独立核实。请在来源设备重新导出并核对最新撤销记录")

    occupied: dict[str, int] = {}
    with gateway.read() as conn:
        for table in data:
            if table not in known:
                errors.append(f"当前应用没有 {table} 表（应用版本过旧？）")
                continue
            n = int(conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE user_id = ?", (target_user_id,)
            ).fetchone()[0])
            if n:
                occupied[table] = n
        if kv_export:
            keys = conn.execute("SELECT key FROM kv_store WHERE user_id = ?", (target_user_id,))
            conflicts = sum(1 for row in keys if row["key"] in kv_export)
            if conflicts:
                occupied["kv_store"] = conflicts
    if occupied:
        errors.append(
            "目标命名空间已有数据，恢复会污染现有关系；只允许恢复到空命名空间："
            + "、".join(f"{table}({n} 条)" for table, n in occupied.items())
        )

    return {
        "ok": not errors,
        "errors": errors,
        "counts": counts,
        "total": sum(counts.values()),
        "documents_without_originals": counts.get("kb_documents", 0),
        "kv_exported": len(kv_export),
        "kv_skipped": len(entries) - len(kv_export),
        "target_user_id": target_user_id,
        "source_user_id": bundle.get("source_user_id"),
    }, kv_export


def _topo_order(tables: list[str], rows_of: dict[str, list[dict]]) -> list[str]:
    """被引用的表先插入（Kahn 拓扑；引用边来自 _REFERENCE_RULES）。

    P3-46：行集由参数传入——模块级全局在并发恢复时会被后到者覆盖，
    拓扑序基于错误行集计算导致整包回滚。
    """
    edges: dict[str, set[str]] = defaultdict(set)  # ref_table → {依赖它的表}
    indegree: dict[str, int] = {table: 0 for table in tables}
    for table, ref_fn, _column in _REFERENCE_RULES:
        if table not in indegree:
            continue
        for row in rows_of.get(table, []):
            pointed = ref_fn(row)
            if pointed is None:
                continue
            ref_table = pointed[0]
            if ref_table in indegree and ref_table != table and table not in edges[ref_table]:
                edges[ref_table].add(table)
                indegree[table] += 1
    ready = sorted(table for table, degree in indegree.items() if degree == 0)
    order: list[str] = []
    while ready:
        table = ready.pop(0)
        order.append(table)
        for dependent in sorted(edges.get(table, ())):
            indegree[dependent] -= 1
            if indegree[dependent] == 0:
                ready.append(dependent)
    # 环（自引用等）：剩余表按名字追加，插入时引用列先置空、二阶段回填。
    order.extend(sorted(table for table in tables if table not in order))
    return order


def restore_bundle(bundle: dict, target_user_id: str, *, dry_run: bool = False) -> dict:
    """把备份恢复到空的目标命名空间（单事务；主键重映射、引用重建）。

    bot.db 被 multi 人格命名空间共享，整数主键全局唯一，因此不能原样保留
    id：按 AUTOINCREMENT 重新分配，引用列按新旧映射重建（拓扑序保证被引用
    表先插入；自引用列在全部插入完成后二阶段回填）。
    """
    preview, kv_export = _prepare_restore(bundle, target_user_id)
    if not preview["ok"]:
        raise BundleError("；".join(preview["errors"]))
    if dry_run:
        return preview

    data: dict[str, list[dict]] = bundle["data"]
    # 主键映射：整数主键 old_int → new_int；文本主键（tavern_sessions 的 uuid）
    # old_str → new_str。两者都重新分配，见模块 docstring 的恢复契约。
    id_maps: dict[str, dict] = defaultdict(dict)
    self_fixups: list[tuple[str, str, str, int, int]] = []  # (table, column, ref_table, referencing_old_id, old_ref_value)
    restored: dict[str, int] = {}

    with gateway.transaction() as conn:
        if _stale_memory(bundle):
            raise BundleError("此关系包早于本机的记忆撤销操作，请重新导出")
        for table in _topo_order(list(data), data):
            rows = data[table]
            rules = [
                (ref_fn, column)
                for rule_table, ref_fn, column in _REFERENCE_RULES
                if rule_table == table
            ]
            for row in rows:
                values = {
                    key: (target_user_id if key == "user_id" else row[key])
                    for key in row.keys()
                }
                if table == "relationship_events":
                    _portable_correction(values)
                if table == "kb_documents":
                    # 兼容旧包，也不信任外部包提供的文件路径。空串表示无原件。
                    values["stored_path"] = ""
                if table == "memory_policy":
                    # 先清空，恢复完成后仅按实际插入的消息重建引用。
                    values["source_message_ids"] = "[]"
                if table == "learning_candidates":
                    # 同上：学习候选的来源消息不在包内，清空编号。
                    values["source_message_id"] = None
                    if values.get("status") == "active":
                        values["status"] = "candidate"
                if table == "open_questions":
                    # 同上：源消息不在包内，清空编号避免指向目标库无关消息。
                    values["source_message_id"] = None
                if table == "companion_requests":
                    # 同上：回应消息不在包内，清空编号。
                    values["response_message_id"] = None
                if table == "user_preferences":
                    # 换机漏表批（DF-1）：教学偏好的来源消息不在包内，清空编号。
                    values["source_message_id"] = None
                if table == "humor_usage":
                    # 同上：使用场合的轮次不在包内，清空编号（梗本身与 term 保留）。
                    values["source_turn_id"] = None
                if table == "user_meta":
                    # P2-17：消息游标是旧库的全局编号，新库消息 id 从 1 重新
                    # 计数——原样带入会让事实/画像提炼永远取不到新消息
                    # （unseen 为负、调度条件永不满足），提炼永久停摆。
                    values["last_fact_msg_id"] = 0
                    values["last_profile_msg_id"] = 0
                if table == "facts":
                    # 同上。部分恢复缺少会话时不能引用旧库的消息编号。
                    values["source_message_ids"] = "[]"
                # 导入的是历史，不得让旧重逢弧在新命名空间继续等待回应。
                if table == "reunion_arcs":
                    values["state"] = "closed"
                    values["offered_message_id"] = None
                    values["response_message_id"] = None
                # 主键一律重新分配：整数主键交给 AUTOINCREMENT；文本主键
                # 没有自增，重新生成一个（原值在 bot.db 内全局唯一且不含
                # user_id，原样保留会让同一份备份恢复进第二个命名空间时
                # 主键冲突）。
                old_id: int | str | None = None
                new_text_id: str | None = None
                if "id" in values:
                    raw_id = values.pop("id")
                    try:
                        old_id = int(raw_id)
                    except (TypeError, ValueError):
                        old_id = str(raw_id)
                        new_text_id = uuid.uuid4().hex[:12]
                        values["id"] = new_text_id
                for ref_fn, column in rules:
                    if column not in values:
                        continue
                    pointed = ref_fn(row)
                    if pointed is None:
                        continue  # 保留原值（NULL 或哨兵 0）
                    ref_table, old_value = pointed
                    if ref_table == table:
                        values[column] = None  # 自引用：二阶段回填
                        if old_id is not None:
                            self_fixups.append((table, column, ref_table, old_id, old_value))
                    else:
                        mapped = id_maps.get(ref_table, {}).get(old_value)
                        if mapped is None:
                            raise BundleError(
                                f"引用解析失败：{table}.{column} → {ref_table}.id={old_value}"
                            )
                        values[column] = mapped
                columns = list(values.keys())
                placeholders = ",".join("?" for _ in columns)
                cur = conn.execute(
                    f"INSERT INTO {table} ({','.join(columns)}) VALUES ({placeholders})",
                    [values[column] for column in columns],
                )
                if old_id is not None:
                    id_maps[table][old_id] = (
                        new_text_id if new_text_id is not None else int(cur.lastrowid)
                    )
                elif table in _BUNDLE_PK and values.get(_BUNDLE_PK[table]) is not None:
                    # 主键别名表：按别名登记映射（新值已由引用规则重写为
                    # activities 的新 id），下游 list_items 据此解析。
                    pk_name = _BUNDLE_PK[table]
                    id_maps[table][int(row[pk_name])] = int(values[pk_name])
            restored[table] = len(rows)
        # 二阶段：自引用回填（引用行与被引用行的新 id 都已确定）
        for table, column, ref_table, referencing_old_id, old_value in self_fixups:
            row_new_id = id_maps.get(table, {}).get(referencing_old_id)
            ref_new_id = id_maps.get(ref_table, {}).get(old_value)
            if row_new_id is None or ref_new_id is None:
                continue  # 预览已校验引用完整；防御性跳过
            conn.execute(
                f"UPDATE {table} SET {column} = ? WHERE id = ? AND user_id = ?",
                (ref_new_id, row_new_id, target_user_id),
            )
        fact_sources.restore_links(conn, target_user_id, bundle, id_maps)
        _remap_snapshot_manifests(data, id_maps, target_user_id)
        if "resource_grants" in data:
            # L16：导入默认全部收紧为私有——授权撤销待用户重新分享。
            conn.execute(
                "UPDATE resource_grants SET revoked_at=? WHERE user_id=? "
                "AND revoked_at IS NULL",
                (datetime.now().isoformat(timespec="seconds"), target_user_id),
            )
        for key, value in kv_export.items():
            # 预览后出现同名状态也不覆盖。发生冲突时回滚本次恢复的所有行。
            inserted = conn.execute(
                "INSERT INTO kv_store (user_id, key, value) VALUES (?, ?, ?) "
                "ON CONFLICT(user_id, key) DO NOTHING",
                (target_user_id, key, value),
            )
            if not inserted.rowcount:
                raise BundleError("目标人格的关系状态已变化，请重新预览")
        if "users" not in data:
            # 备份未包含 identity 类别时，补一行默认用户，避免关联查询悬空。
            conn.execute(
                "INSERT OR IGNORE INTO users (user_id) VALUES (?)", (target_user_id,)
            )

    _schedule_vector_rebuild()
    return {"ok": True, "restored": restored, "total": sum(restored.values())}


def _schedule_vector_rebuild() -> None:
    """恢复后 SQLite 是唯一权威；向量库按既有机制全量重灌（就绪时执行）。"""
    try:
        from .memory import vector_store

        vector_store.rebuild_all("relationship-bundle-restore")
    except Exception:
        pass


def bundle_to_json(bundle: dict) -> str:
    return json.dumps(bundle, ensure_ascii=False, separators=(",", ":"))


def bundle_from_json(raw: str | bytes) -> dict:
    try:
        parsed = json.loads(raw if isinstance(raw, str) else bytes(raw).decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise BundleError("备份文件不是有效的 JSON") from exc
    if not isinstance(parsed, dict):
        raise BundleError("备份文件内容格式不正确")
    return parsed


# 供测试断言登记表覆盖：跑真实流程后，kv 中不应出现未登记的键。
def unregistered_kv_keys(user_id: str) -> list[str]:
    with gateway.read() as conn:
        rows = conn.execute(
            "SELECT key FROM kv_store WHERE user_id = ?", (user_id,)
        ).fetchall()
    return [str(row["key"]) for row in rows if match_spec(str(row["key"])) is None]
