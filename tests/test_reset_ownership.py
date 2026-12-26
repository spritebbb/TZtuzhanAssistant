"""F02：关系包没有文件所有权；引用读不全时停止清扫。"""
import sqlite3
from pathlib import Path

import pytest


def test_knowledge_bundle_keeps_chunks_but_not_local_file_authority(monkeypatch):
    from backend.core import knowledge, relationship_export as bundle
    from backend.core.memory import vector_store
    from backend.core.userdb import db

    monkeypatch.setattr(vector_store, "add", lambda *a, **k: False)
    monkeypatch.setattr(vector_store, "rebuild_all", lambda *a: None)
    original = knowledge.ingest_document("A", "note.txt", b"private original")
    path = Path(knowledge.get_document("A", original["id"])["stored_path"])
    pack = bundle.export_bundle("A", ["knowledge"])
    doc = pack["data"]["kb_documents"][0]
    assert doc["stored_path"] == ""
    # 旧包里仍可有源人格原件的绝对路径。
    doc["stored_path"] = str(path)
    assert bundle.preview_restore(pack, "B")["documents_without_originals"] == 1
    assert bundle.restore_bundle(pack, "B")["ok"]
    other_id = knowledge.list_documents("B")[0]["id"]
    assert knowledge.get_document("B", other_id)["stored_path"] == ""
    assert db.conn.execute(
        "SELECT text FROM kb_chunks WHERE user_id='B' AND doc_id=?", (other_id,)
    ).fetchone()[0] == "private original"
    assert knowledge.delete_document("B", other_id)
    assert path.read_bytes() == b"private original"
    assert knowledge.delete_document("A", original["id"])
    assert not path.exists()


@pytest.mark.parametrize("owner_first", [True, False])
def test_legacy_shared_original_is_not_deleted_by_either_reference(monkeypatch, owner_first):
    from backend.core import knowledge
    from backend.core.memory import vector_store
    from backend.core.userdb import db

    monkeypatch.setattr(vector_store, "add", lambda *a, **k: False)
    doc_id = knowledge.ingest_document("A", "shared.txt", b"shared")["id"]
    path = Path(knowledge.get_document("A", doc_id)["stored_path"])
    with db.conn:
        other = db.conn.execute(
            "INSERT INTO kb_documents(user_id, filename, stored_path, format, ts) "
            "VALUES ('B','shared.txt',?,'txt','2026-12-27')", (str(path),)
        ).lastrowid
    uid, target = ("A", doc_id) if owner_first else ("B", other)
    assert knowledge.delete_document(uid, target)
    assert path.read_bytes() == b"shared"


async def test_incomplete_reference_scan_preserves_file_and_reports_failure(monkeypatch):
    from backend.core import reset
    from backend.core.config import config
    from backend.core.persona_profiles import active_user_id
    from backend.core.userdb import db
    from backend.session import store

    path = config.data_dir / "imgs" / "shared.png"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(b"keep")
    await store.append_messages("current", [{"role": "user", "content": path.name}])
    db.add_message(active_user_id(), "user", path.name)
    assert reset._sweep_user_media({path.name}) == 0
    connect = reset._connect_reset

    def unavailable(db_path, **kwargs):
        if db_path.name == "sessions.db":
            raise sqlite3.OperationalError("unavailable")
        return connect(db_path, **kwargs)

    monkeypatch.setattr(reset, "_connect_reset", unavailable)
    with pytest.raises(sqlite3.OperationalError):
        reset._sweep_user_media({path.name})
    stats = await reset.reset_everything()
    assert not stats["ok"] and stats["failures"]
    assert db.recent_messages(active_user_id(), 1)[0]["content"] == path.name
    assert path.read_bytes() == b"keep"


def test_failed_table_read_is_not_treated_as_no_references():
    from backend.core import reset

    with sqlite3.connect(":memory:") as conn:
        conn.execute("CREATE TABLE messages(content TEXT)")
        conn.execute("CREATE TABLE archives(content TEXT)")
        conn.set_authorizer(
            lambda action, table, *_: sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_READ and table == "archives" else sqlite3.SQLITE_OK
        )
        with pytest.raises(sqlite3.DatabaseError):
            reset._referenced_media_names({"shared.png"}, [conn])


def test_missing_sessions_db_does_not_create_an_empty_one(monkeypatch, tmp_path):
    from backend.core import reset

    monkeypatch.setattr(reset.config, "data_dir", tmp_path / "absent")
    with pytest.raises(OSError):
        reset._open_media_db("sessions.db")
    assert not (tmp_path / "absent" / "sessions.db").exists()
