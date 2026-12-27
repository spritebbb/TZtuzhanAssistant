"""P0.1 F05 · 仅用合成数据测试选择性导出、旧包预览与实际恢复。"""
import json
from itertools import combinations

import httpx
import pytest
from fastapi import FastAPI

from backend.api import relationship as api
from backend.core import fact_lifecycle, relationship_events
from backend.core import relationship_export as rex
from backend.core.kv_registry import KV_KEY_SPECS
from backend.core.userdb import db, kv_get, kv_set

SRC, DST = "spruce-05", "maple-05"
OLD, NEW = "F05旧值青橙79", "F05新值松石31"
KEY = "state:emotion_memory"
STATES = {spec.pattern: f"STATE_05_{spec.pattern}" for spec in KV_KEY_SPECS if spec.export}


@pytest.fixture(autouse=True)
def setup_bundle(monkeypatch):
    monkeypatch.setattr(rex, "_schedule_vector_rebuild", lambda: None)
    db.ensure_user(SRC)
    for key, value in STATES.items():
        kv_set(SRC, key, value)
    kv_set(SRC, "web_last_seen", "NO_RUNTIME_05")
    kv_set(SRC, "plugin:demo:secret", "NO_PLUGIN_05")


def roundtrip(pack):
    return rex.bundle_from_json(rex.bundle_to_json(pack))


@pytest.mark.parametrize("size", range(1, len(rex.CATEGORIES) + 1))
def test_explicit_categories_only_export_selected_tables(size):
    """9 类对应 511 个非空组合。旧版缺少 included，只能从 510 个非全集识别部分包。"""
    db.add_fact(SRC, "记忆对照05")
    db.add_message(SRC, "user", "会话对照05")
    for index, selection in enumerate(combinations(rex.CATEGORIES, size)):
        pack = roundtrip(rex.export_bundle(SRC, list(selection)))
        assert set(pack["data"]) == {t for c in selection for t in rex.CATEGORIES[c]}
        raw = rex.bundle_to_json(pack)
        assert ("记忆对照05" in raw) == ("memory" in selection)
        assert ("会话对照05" in raw) == ("conversations" in selection)
        assert not any(s in raw for s in ("STATE_05_", "NO_RUNTIME_05", "NO_PLUGIN_05"))
        for legacy in (False, True):
            if legacy:
                if size == len(rex.CATEGORIES):
                    continue
                pack["kv"] = {"exported": STATES}
            target = f"{DST}-{size}-{index}-{legacy}"
            preview = rex.preview_restore(pack, target)
            assert preview["ok"] and preview["kv_exported"] == 0, selection
            assert preview["kv_skipped"] == (len(STATES) if legacy else 0)
            assert rex.restore_bundle(pack, target)["total"] == preview["total"]
            assert all(kv_get(target, k) is None for k in STATES), selection


@pytest.mark.parametrize("legacy", [False, True])
def test_full_backup_keeps_only_portable_state(legacy):
    pack = roundtrip(rex.export_bundle(SRC))
    assert pack["kv"]["exported"] == STATES and KEY in STATES
    if legacy:
        pack["kv"].pop("included", None)
    assert "NO_RUNTIME_05" not in str(pack) and "NO_PLUGIN_05" not in str(pack)
    pack["kv"]["exported"]["web_last_seen"] = "NO_RUNTIME_05"
    pack["kv"]["exported"]["unrecognized:key"] = "NO_EXTRA_05"
    preview = rex.preview_restore(pack, DST)
    assert preview["ok"] and preview["kv_exported"] == len(STATES)
    assert rex.restore_bundle(pack, DST)["ok"]
    assert {k: kv_get(DST, k) for k in STATES} == STATES
    assert kv_get(DST, "web_last_seen") is None and kv_get(DST, "unrecognized:key") is None


@pytest.mark.parametrize("shape", ["legacy", "claimed_full", "explicit_all", "partial_with_flag"])
def test_extra_state_in_selective_bundle_never_written(shape):
    db.add_fact(SRC, "独立对照")
    pack = rex.export_bundle(SRC, list(rex.CATEGORIES) if shape == "explicit_all" else ["memory"])
    if shape != "explicit_all":
        pack["kv"].pop("included", None)
    if shape == "claimed_full":
        pack["categories"] = list(rex.CATEGORIES)
    if shape == "partial_with_flag":
        pack["kv"]["included"] = True
    pack["kv"]["exported"] = STATES.copy()
    kv_set(DST, KEY, "独立状态")
    preview = rex.preview_restore(pack, DST)
    assert preview["ok"] and preview["kv_exported"] == 0
    assert preview["kv_skipped"] == len(STATES)
    assert rex.restore_bundle(pack, DST, dry_run=True) == preview
    assert not db.list_facts(DST, 5)
    assert rex.restore_bundle(pack, DST)["ok"]
    assert "独立对照" in str(db.list_facts(DST, 5))
    assert kv_get(DST, KEY) == "独立状态"
    assert all(kv_get(DST, key) is None for key in STATES if key != KEY)


def test_malformed_selection_or_extra_table_does_not_widen_scope():
    for categories in ([], [""], ["memory", "memory"], ["wrong"], [None], "memory"):
        with pytest.raises(rex.BundleError):
            rex.export_bundle(SRC, categories)
    pack = rex.export_bundle(SRC, ["events"])
    for categories in (None, [], "events", [[]], ["memory"], ["events", "wrong"]):
        changed = {**pack, "categories": categories}
        assert not rex.preview_restore(changed, DST)["ok"]
        with pytest.raises(rex.BundleError):
            rex.restore_bundle(changed, DST)
    pack["data"]["messages"] = []
    assert not rex.preview_restore(pack, DST)["ok"]
    with pytest.raises(rex.BundleError):
        rex.restore_bundle(pack, DST)
    assert not db.conn.execute("SELECT 1 FROM users WHERE user_id=?", (DST,)).fetchone()


def test_edited_then_deleted_never_exports_correction_text_or_orphan():
    fid = db.add_fact(SRC, OLD)
    assert fact_lifecycle.update_fact_everywhere(SRC, fid, NEW)
    edited = roundtrip(rex.export_bundle(SRC))
    assert OLD not in str(edited) and NEW in str(edited)
    assert fact_lifecycle.delete_fact_everywhere(SRC, fid)
    assert not rex.preview_restore(edited, DST)["ok"]
    for n, selection in enumerate((["events"], ["memory"], ["conversations"], None)):
        pack = roundtrip(rex.export_bundle(SRC, selection))
        assert OLD not in str(pack) and NEW not in str(pack)
        assert (STATES[KEY] in str(pack)) == (selection is None)
        target = DST + str(n)
        preview = rex.preview_restore(pack, target)
        assert preview["ok"], preview["errors"]
        assert rex.restore_bundle(pack, target)["ok"]
        reread = rex.export_bundle(target)
        assert OLD not in str(reread) and NEW not in str(reread)


def test_legacy_correction_audit_is_not_imported_or_mutated():
    fid = db.add_fact(SRC, NEW)
    relationship_events.record_memory_corrected(SRC, fid, action="rewrite", old_content=OLD, new_content=NEW)
    pack = rex.export_bundle(SRC)
    event = pack["data"]["relationship_events"][0]
    event["payload_json"] = json.dumps({"old": OLD, "new": NEW}, ensure_ascii=False)
    saved = rex.bundle_to_json(pack)
    assert rex.restore_bundle(pack, DST)["ok"]
    assert saved == rex.bundle_to_json(pack)
    row = db.conn.execute("SELECT object,payload_json FROM relationship_events WHERE user_id=?", (DST,)).fetchone()
    assert OLD not in str(tuple(row)) and NEW in str(tuple(row))
    event["status"] = "forgotten"
    assert not rex.preview_restore(pack, "fresh-05")["ok"]


@pytest.mark.asyncio
async def test_api_empty_does_not_fall_back_to_full_and_export_scope_matches_restore(monkeypatch):
    monkeypatch.setattr(api, "active_user_id", lambda: SRC)
    for query in ("", " ", ",", "events,,memory", "unknown"):
        assert (await api.api_export_relationship(query)).status_code == 400
    response = await api.api_export_relationship(" events, memory ")
    assert response.status_code == 200 and b"STATE_05_" not in response.body
    pack = rex.bundle_from_json(response.body)
    assert pack["categories"] == ["events", "memory"]
    pack["kv"]["exported"] = STATES.copy()
    body = api.RestoreBody(bundle=pack, target_user_id=DST)
    assert (await api.api_preview_restore(body))["preview"]["kv_exported"] == 0
    assert (await api.api_restore_relationship(body))["ok"]
    assert kv_get(DST, KEY) is None
    assert b"STATE_05_" in (await api.api_export_relationship()).body


def test_delete_during_snapshot_cancels_export(monkeypatch):
    fid = db.add_fact(SRC, OLD)
    original = rex.fact_sources.bundle_links

    def delete_while_packing(data, kv_rows):
        assert fact_lifecycle.delete_fact_everywhere(SRC, fid)
        return original(data, kv_rows)

    monkeypatch.setattr(rex.fact_sources, "bundle_links", delete_while_packing)
    with pytest.raises(rex.BundleError, match="导出期间"):
        rex.export_bundle(SRC, ["memory"])


@pytest.mark.asyncio
async def test_delete_during_json_serialization_cancels_download(monkeypatch):
    fid = db.add_fact(SRC, OLD)
    monkeypatch.setattr(api, "active_user_id", lambda: SRC)
    encode = rex.bundle_to_json

    def delete_while_encoding(bundle):
        assert fact_lifecycle.delete_fact_everywhere(SRC, fid)
        return encode(bundle)

    monkeypatch.setattr(rex, "bundle_to_json", delete_while_encoding)
    response = await api.api_export_relationship()
    assert response.status_code == 400 and OLD.encode() not in response.body


@pytest.mark.parametrize("kv", [[], {"exported": []}, {"included": "false"}])
def test_malformed_state_rejected_without_writes(kv):
    pack = rex.export_bundle(SRC)
    pack["kv"] = kv
    assert not rex.preview_restore(pack, DST)["ok"]
    with pytest.raises(rex.BundleError):
        rex.restore_bundle(pack, DST)
    assert kv_get(DST, KEY) is None


def test_late_correction_with_deleted_source_cannot_leak_from_event_only_pack():
    fid = db.add_fact(SRC, OLD)
    assert fact_lifecycle.delete_fact_everywhere(SRC, fid)
    event = relationship_events.record_memory_corrected(
        SRC, fid, action="rewrite", old_content=OLD, new_content=NEW)
    assert event
    for selection in (["events"], None):
        pack = rex.export_bundle(SRC, selection)
        assert OLD not in str(pack) and NEW not in str(pack)
        assert not pack["data"]["relationship_events"]
        assert rex.preview_restore(pack, DST)["ok"]


@pytest.mark.parametrize("race", [False, True])
def test_restoring_full_backup_never_overwrites_existing_state(monkeypatch, race):
    pack = rex.export_bundle(SRC)
    if race:
        prepare = rex._prepare_restore

        def insert_after_preview(bundle, uid):
            result = prepare(bundle, uid)
            kv_set(uid, KEY, "保留05")
            return result

        monkeypatch.setattr(rex, "_prepare_restore", insert_after_preview)
    else:
        kv_set(DST, KEY, "保留05")
        assert not rex.preview_restore(pack, DST)["ok"]
    with pytest.raises(rex.BundleError):
        rex.restore_bundle(pack, DST)
    assert kv_get(DST, KEY) == "保留05"
    assert not db.conn.execute("SELECT 1 FROM users WHERE user_id=?", (DST,)).fetchone()
    assert all(kv_get(DST, k) is None for k in STATES if k != KEY)


@pytest.mark.asyncio
async def test_http_export_preview_and_restore_are_consistent(monkeypatch):
    monkeypatch.setattr(api, "active_user_id", lambda: SRC)
    app = FastAPI()
    app.include_router(api.router)
    base = "/api/relationship"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get(base + "/export?categories=")).status_code == 400
        response = await client.get(base + "/export", params={"categories": "events,conversations"})
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert b"STATE_05" not in response.content
        legacy = response.json()
        legacy["kv"] = {"exported": STATES}
        body = {"target_user_id": DST, "bundle": legacy}
        preview = (await client.post(base + "/restore/preview", json=body)).json()["preview"]
        assert preview["ok"] and preview["kv_skipped"] == len(STATES)
        assert preview["kv_exported"] == 0
        assert (await client.post(base + "/restore", json=body)).json()["ok"]
        assert all(kv_get(DST, k) is None for k in STATES)
        assert (await client.get(base + "/export")).json()["kv"]["exported"] == STATES
