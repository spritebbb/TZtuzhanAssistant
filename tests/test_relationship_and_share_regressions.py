# -*- coding: utf-8 -*-
"""Batch 3 回归：资源共享去重/裸人格撤销、关系包重映射与不可导出 KV 防线。"""
from __future__ import annotations

import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.api import shared_resources as shared_api  # noqa: E402
from backend.core import relationship_export as rex  # noqa: E402
from backend.core import shared_resources as sr  # noqa: E402
from backend.core.kv_registry import match_spec  # noqa: E402
from backend.core.persona_profiles import DEFAULT_USER_ID, scoped_user_id  # noqa: E402
from backend.core.userdb import db, kv_get  # noqa: E402
from backend.storage.db_gateway import gateway  # noqa: E402

OWNER = scoped_user_id(DEFAULT_USER_ID, "p_alpha")
GRANTEE_B = scoped_user_id(DEFAULT_USER_ID, "p_beta")
GRANTEE_C = scoped_user_id(DEFAULT_USER_ID, "p_gamma")
OFFSET_UID = scoped_user_id(DEFAULT_USER_ID, "p_offset")
TARGET = scoped_user_id(DEFAULT_USER_ID, "p_restored")


def _seed_kb_doc(uid: str, filename: str) -> int:
    db.ensure_user(uid)
    now = "2026-11-28T10:00:00"
    with gateway.transaction() as conn:
        cur = conn.execute(
            "INSERT INTO kb_documents (user_id, filename, stored_path, format, size_bytes, chunk_count, ts) "
            "VALUES (?, ?, ?, 'txt', 12, 1, ?)",
            (uid, filename, f"documents/{filename}", now),
        )
        return int(cur.lastrowid)


def test_list_shares_deduplicates_multi_grants() -> None:
    doc_id = _seed_kb_doc(OWNER, "multi-grant.txt")
    sr.share(OWNER, "kb_document", doc_id, GRANTEE_B)
    sr.share(OWNER, "kb_document", doc_id, GRANTEE_C)

    shares = sr.list_shares(OWNER)
    assert len(shares) == 1, shares
    assert shares[0]["resource_type"] == "kb_document"
    assert shares[0]["resource_id"] == doc_id
    grantees = {g["grantee"] for g in shares[0]["grants"]}
    assert grantees == {GRANTEE_B, GRANTEE_C}


def test_api_revoke_normalizes_bare_persona_id(monkeypatch) -> None:
    doc_id = _seed_kb_doc(OWNER, "revoke-target.txt")
    sr.share(OWNER, "kb_document", doc_id, GRANTEE_B)
    sr.share(OWNER, "kb_document", doc_id, GRANTEE_C)

    monkeypatch.setattr(shared_api, "active_user_id", lambda: OWNER)
    app = FastAPI()
    app.include_router(shared_api.router)
    client = TestClient(app)

    resp = client.delete(f"/api/shared/kb_document/{doc_id}", params={"grantee": "p_beta"})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"ok": True, "revoked": 1}
    assert sr.check_access(GRANTEE_B, "kb_document", doc_id) is False
    assert sr.check_access(GRANTEE_C, "kb_document", doc_id) is True


def test_bundle_restores_source_links_shared_resources_and_excludes_non_export_kv() -> None:
    db.ensure_user(OWNER)
    now = "2026-11-28T10:00:00"
    with gateway.transaction() as conn:
        fact_cur = conn.execute(
            "INSERT INTO facts (user_id, content, ts, confidence) VALUES (?, ?, ?, 1.0)",
            (OWNER, "喜欢深夜散步", now),
        )
        fact_id = int(fact_cur.lastrowid)
        act_cur = conn.execute(
            "INSERT INTO activities (user_id, kind, document_id, title, status, position, created_at, updated_at) "
            "VALUES (?, 'writing', 0, '雨夜电车', 'completed', 0, ?, ?)",
            (OWNER, now, now),
        )
        activity_id = int(act_cur.lastrowid)
        conn.execute(
            "INSERT INTO activity_writings (activity_id, user_id, premise, created_at, updated_at) "
            "VALUES (?, ?, '停电的末班车', ?, ?)",
            (activity_id, OWNER, now, now),
        )
        art_cur = conn.execute(
            "INSERT INTO artifacts (user_id, artifact_type, source_type, source_id, title, "
            "content, version, created_at, updated_at) "
            "VALUES (?, 'co_story', 'activity', ?, '《雨夜电车》定稿', '故事正文', 1, ?, ?)",
            (OWNER, activity_id, now, now),
        )
        artifact_id = int(art_cur.lastrowid)
        conn.execute(
            "INSERT INTO source_links (user_id, owner_type, owner_id, source_type, source_id, source_version, created_at) "
            "VALUES (?, 'artifact', ?, 'fact', ?, '1', ?)",
            (OWNER, artifact_id, fact_id, now),
        )
        share_cur = conn.execute(
            "INSERT INTO shared_resources (user_id, resource_type, resource_id, created_at) "
            "VALUES (?, 'writing', ?, ?)",
            (OWNER, activity_id, now),
        )
        share_id = int(share_cur.lastrowid)
        conn.execute(
            "INSERT INTO resource_grants (user_id, resource_id, grantee_scope, permission, created_at) "
            "VALUES (?, ?, ?, 'read', ?)",
            (OWNER, share_id, GRANTEE_B, now),
        )

    assert match_spec("compact_summary").export is False
    assert match_spec("state:calendar").export is False

    bundle = rex.export_bundle(OWNER)
    # 模拟脏包强行往 kv.exported 注入 export=False 的运行态键
    bundle["kv"]["exported"]["compact_summary"] = "should-not-import"
    bundle["kv"]["exported"]["state:calendar"] = '{"tampered": true}'

    # 在无关第三命名空间插占位行拉高 AUTOINCREMENT，保证 TARGET 仍为空且新 ID 必偏移
    db.ensure_user(OFFSET_UID)
    with gateway.transaction() as conn:
        conn.execute(
            "INSERT INTO facts (user_id, content, ts, confidence) VALUES (?, ?, ?, 1.0)",
            (OFFSET_UID, "占位拉高 id", now),
        )

    preview = rex.preview_restore(bundle, TARGET)
    assert preview["ok"] is True, preview["errors"]

    res = rex.restore_bundle(bundle, TARGET)
    assert res["ok"] is True
    assert kv_get(TARGET, "compact_summary") is None
    assert kv_get(TARGET, "state:calendar") is None

    with gateway.read() as conn:
        new_fact = conn.execute(
            "SELECT id FROM facts WHERE user_id = ? AND content = '喜欢深夜散步'",
            (TARGET,),
        ).fetchone()
        new_act = conn.execute(
            "SELECT id FROM activities WHERE user_id = ? AND title = '雨夜电车'",
            (TARGET,),
        ).fetchone()
        new_art = conn.execute(
            "SELECT id, source_id FROM artifacts WHERE user_id = ? AND title = '《雨夜电车》定稿'",
            (TARGET,),
        ).fetchone()
        link = conn.execute(
            "SELECT owner_id, source_id FROM source_links WHERE user_id = ? AND owner_type = 'artifact'",
            (TARGET,),
        ).fetchone()
        restored_share = conn.execute(
            "SELECT resource_id, revoked_at FROM shared_resources WHERE user_id = ? AND resource_type = 'writing'",
            (TARGET,),
        ).fetchone()
        restored_grant = conn.execute(
            "SELECT revoked_at FROM resource_grants WHERE user_id = ?",
            (TARGET,),
        ).fetchone()

    assert new_fact is not None and new_act is not None and new_art is not None
    assert int(new_fact["id"]) > fact_id
    assert int(new_art["source_id"]) == int(new_act["id"])
    assert link is not None
    assert int(link["owner_id"]) == int(new_art["id"])
    assert int(link["source_id"]) == int(new_fact["id"])
    assert restored_share is not None
    assert int(restored_share["resource_id"]) == int(new_act["id"])
    assert restored_grant is not None and restored_grant["revoked_at"] is not None
