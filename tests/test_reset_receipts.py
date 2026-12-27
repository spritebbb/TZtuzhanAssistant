"""F03：区分空、明确保留和清理失败，验证解除占用后的重试。"""
from pathlib import Path
from unittest.mock import Mock

import pytest


async def test_partial_cleanup_survives_reopen_and_retries_only_owned_files(monkeypatch):
    from backend.api.user_reset import api_user_reset
    from backend.core import knowledge, relationship_export, reset
    from backend.core.config import config
    from backend.core.memory import vector_store as vectors
    from backend.core.persona_profiles import active_user_id
    from backend.core.userdb import db, kv_get
    from backend.session import store

    uid = active_user_id()
    monkeypatch.setattr(vectors, "add", lambda *a, **kw: False)
    doc = knowledge.ingest_document(uid, "private.txt", b"test contents")
    original = Path(knowledge.get_document(uid, doc["id"])["stored_path"])
    paths = [config.data_dir / "backups" / "foo.zip", config.data_dir / "tts_cache" / "a.wav"]
    img = config.data_dir / "imgs" / "owned.png"
    replacement = img.with_name("reused.png")
    shared = img.with_name("shared.png")
    for p in [*paths, img, replacement, shared]:
        p.parent.mkdir(exist_ok=True)
        p.write_bytes(b"old")
    await store.append_messages("current", [
        {"role": "user", "content": "owned.png reused.png shared.png"}
    ])

    unlink = Path.unlink

    def occupied(path, *args, **kwargs):
        if path in paths or path == original:
            raise PermissionError("locked")
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(Path, "unlink", occupied)
        m.setattr(reset.media_store, "delete_media", lambda *a, **kw: False)
        m.setattr(vectors, "enabled", lambda: True)
        col = Mock()
        col.get.return_value = {"ids": ["old"]}
        col.delete.side_effect = OSError("busy")
        m.setattr(vectors, "_collection", lambda kind: col)
        stats = await reset.reset_everything(deep=True, clear_shared=True)
    assert stats["ok"] is False
    assert all(stats["cleanup"][k] == "failed" for k in (
        "documents", "media", "tts_cache", "backups", "vector"
    ))
    assert set(stats["vector_failures"]) == vectors._KINDS
    assert all(p.is_file() for p in [*paths, img, original])
    assert not knowledge.list_documents(uid)
    assert not await store.get_messages("current")
    db.close()
    pending = kv_get(uid, "reset:pending_files")
    assert pending and all(name not in pending for name in ("private.txt", "owned.png", "test contents"))
    assert "reset:pending_files" not in relationship_export.export_bundle(uid)["kv"]["exported"]

    # 同名替换和新增他人引用均不得被上一次失败的清理误删。
    replacement.write_bytes(b"new content")
    db.add_message("other", "user", "shared.png")
    result = await api_user_reset(deep=True, clear_shared=True)
    assert result["ok"]
    assert all(not p.exists() for p in [*paths, img, original])
    assert replacement.read_bytes() == b"new content"
    assert shared.read_bytes() == b"old"
    assert not kv_get(uid, "reset:pending_files")


async def test_locked_document_keeps_retry_handle(monkeypatch):
    from backend.api import knowledge as api
    from backend.core import knowledge
    from backend.core.memory import vector_store
    from backend.core.persona_profiles import active_user_id

    uid = active_user_id()
    monkeypatch.setattr(vector_store, "add", lambda *a, **kw: False)
    doc_id = knowledge.ingest_document(uid, "book.txt", b"one")["id"]
    path = Path(knowledge.get_document(uid, doc_id)["stored_path"])
    with monkeypatch.context() as m:
        m.setattr(Path, "unlink", Mock(side_effect=PermissionError("busy")))
        result = await api.api_knowledge_delete(doc_id)
    assert result.status_code == 500 and path.is_file()
    assert knowledge.get_document(uid, doc_id)
    assert (await api.api_knowledge_delete(doc_id))["ok"]
    assert not path.exists()


async def test_unreadable_vector_store_and_failed_compaction_reach_api(monkeypatch):
    import json
    from backend.api.user_reset import api_user_reset
    from backend.core import reset
    from backend.core.config import config
    from backend.core.memory import vector_store as vec

    (config.data_dir / "chroma").mkdir(exist_ok=True)
    monkeypatch.setattr(vec, "enabled", lambda: False)
    monkeypatch.setattr(reset, "_compact", lambda: "bot.db=failed,sessions.db=ok")
    response = await api_user_reset()
    assert response.status_code == 500
    body = json.loads(response.body)
    assert "向量" in body["error"] and "空间回收" in body["error"]
    assert body["reset"]["cleanup"]["vector"] == "unverified"
    assert body["reset"]["cleanup"]["backups"] == "retained"


def test_missing_or_still_populated_collection_is_not_empty(monkeypatch):
    from backend.core.memory import vector_store as vec

    monkeypatch.setattr(vec, "enabled", lambda: True)
    col = Mock()
    col.get.return_value = {"ids": ["stale"]}
    monkeypatch.setattr(vec, "_collection", lambda kind: None if kind == "kb" else col)
    with pytest.raises(vec.VectorCleanupError) as caught:
        vec.clear_user("A")
    assert caught.value.failures["kb"] == "unverified"
    assert caught.value.failures["facts"] == "failed"
    col.get.return_value = {"ids": []}
    assert vec.clear_user_kind("A", "facts") == 0


def test_encrypted_media_unlink_failure_preserves_index(tmp_path, monkeypatch):
    import json
    from backend.storage import media_store

    index = tmp_path / "asset-index.json"
    container = tmp_path / "assets" / "example.tzenc"
    container.parent.mkdir(exist_ok=True)
    container.write_bytes(b"synthetic")
    index.write_text(json.dumps({"imgs/x.png": {"container": container.name}}), encoding="utf8")
    with monkeypatch.context() as m:
        m.setattr(Path, "unlink", Mock(side_effect=PermissionError("locked")))
        with pytest.raises(PermissionError):
            media_store.delete_media("imgs/x.png", data_dir=tmp_path)
    assert "x.png" in media_store.list_media_names("imgs", data_dir=tmp_path)
    assert media_store.delete_media("imgs/x.png", data_dir=tmp_path)
    assert not container.exists()
    index.write_text("{", encoding="utf8")
    with pytest.raises(ValueError):
        media_store.list_media_names("imgs", data_dir=tmp_path, strict=True)


async def test_pending_encrypted_image_tracks_container_not_just_logical_name(monkeypatch):
    import json
    from backend.core import reset
    from backend.core.config import config
    from backend.session import store
    from backend.storage import media_store

    assets = config.data_dir / "assets"
    assets.mkdir(exist_ok=True)
    index = config.data_dir / "asset-index.json"
    refs = {"imgs/keep.png": {"container": "old.tzenc"},
            "imgs/retry.png": {"container": "retry.tzenc"}}
    for entry in refs.values():
        (assets / entry["container"]).write_bytes(b"old-container")
    index.write_text(json.dumps(refs), encoding="utf8")
    await store.append_messages("current", [{"role": "user", "content": "keep.png retry.png"}])
    with monkeypatch.context() as m:
        m.setattr(media_store, "delete_media", Mock(side_effect=PermissionError("busy")))
        assert not (await reset.reset_everything())["ok"]
    # 模拟加密媒体另存时分配了新的容器，逻辑文件名复用。
    (assets / "new.tzenc").write_bytes(b"new-container")
    refs["imgs/keep.png"]["container"] = "new.tzenc"
    index.write_text(json.dumps(refs), encoding="utf8")
    (assets / "old.tzenc").unlink()
    result = await reset.reset_everything()
    assert result["ok"] and result["media"] == 1
    assert (assets / "new.tzenc").read_bytes() == b"new-container"
    assert not (assets / "retry.tzenc").exists()
    assert media_store.list_media_names("imgs", data_dir=config.data_dir) == {"keep.png"}
