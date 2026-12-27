"""F12: current, stale and unverifiable snapshots, using only synthetic SQLite data."""
import json
import shutil
import sqlite3
from contextlib import closing
from unittest.mock import patch

import pytest

from backend.core import fact_lifecycle, relationship_export as bundles
from backend.core.config import config
from backend.core.memory import migration, vector_store
from backend.core.userdb import db
from backend.maintenance import backup_manifest as backups
from backend.storage import restore_guard as guard
from scripts.restore_backup import main, restore

OWNER = "test-owner-F12"
OLD = "撤销小提琴Q47"
CONTROL = "保留绘画M32"


@pytest.fixture
def snapshots():
    root = config.data_dir
    db.ensure_user(OWNER)
    fid = db.add_fact(OWNER, OLD)
    db.add_fact("other-F12", CONTROL)
    for name in ("sessions.db", "agent_tasks.db"):
        with closing(sqlite3.connect(root / name)) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS backup_control(n INTEGER)")
    return root, fid, lambda: backups.create_periodic_backup(root, root / "backups")


def test_stale_snapshot_blocked_before_restore_or_index(snapshots, tmp_path, monkeypatch):
    root, fid, make = snapshots
    before = make()
    target = tmp_path / "restored"
    assert restore(before, target) and not target.exists()
    assert fact_lifecycle.delete_fact_everywhere(OWNER, fid)
    db.close()
    after = make()
    assert backups.load_manifest(before, verify_files=True)
    assert not (before / guard.STATE).exists()
    assert not any(text in (root / guard.STATE).read_text() for text in (OLD, CONTROL, OWNER))
    with pytest.raises(guard.RestoreBlocked):
        restore(before, target, apply=True, authority_dir=root)
    assert not target.exists()
    assert main(["verify", str(before)]) == 0
    assert main(["restore", str(before), "--target", str(target), "--apply",
                 "--authority-dir", str(root)]) == 2
    with monkeypatch.context() as m, patch.object(vector_store, "add") as add:
        m.setattr(config, "data_dir", before)
        with pytest.raises(guard.RestoreBlocked):
            migration._migrate_table("facts", "facts", lambda r: r["content"], {})
        with pytest.raises(guard.RestoreBlocked):
            vector_store.rebuild_all()
        add.assert_not_called()
    restore(after, target, apply=True, authority_dir=root)
    for _ in range(2):
        with closing(sqlite3.connect(target / "data" / "bot.db")) as conn:
            assert conn.execute("SELECT content FROM facts").fetchall() == [(CONTROL,)]
            assert conn.execute("PRAGMA quick_check").fetchone() == ("ok",)
    with monkeypatch.context() as m, patch.object(vector_store, "add", return_value=True) as sink:
        m.setattr(config, "data_dir", target / "data")
        assert migration._migrate_table("facts", "facts", lambda r: r["content"], {}) == 1
        assert CONTROL in str(sink.call_args_list) and OLD not in str(sink.call_args_list)


@pytest.mark.parametrize("shape", ["old", "missing", "wrong", "modified", "broken"])
def test_without_independent_evidence_never_install(snapshots, tmp_path, shape):
    root, fid, make = snapshots
    folder = make()
    source = root
    if shape in {"old", "modified"}:
        path = folder / "manifest.json"
        manifest = json.loads(path.read_bytes())
        if shape == "old":
            del manifest["restore_generation"]
        else:
            manifest["completed_at_epoch"] += 5
        path.write_text(json.dumps(manifest), encoding="utf-8")
    else:
        source = tmp_path / "independent"
        source.mkdir()
        if shape == "wrong":
            guard.begin_snapshot(source)
        if shape == "broken":
            (source / guard.STATE).write_text("{", encoding="utf-8")
    dest = tmp_path / "empty"
    dest.mkdir()
    with pytest.raises(guard.RestoreBlocked):
        restore(folder, dest, apply=True, authority_dir=source)
    assert not list(dest.iterdir())


def test_deletion_during_backup_cannot_approve_obsolete_snapshot(snapshots, monkeypatch):
    root, fid, make = snapshots
    original = backups._online_backup

    def overlap(source, target):
        result = original(source, target)
        if source.name == "bot.db":
            assert fact_lifecycle.delete_fact_everywhere(OWNER, fid)
        return result

    monkeypatch.setattr(backups, "_online_backup", overlap)
    with pytest.raises(guard.RestoreBlocked):
        make()
    assert not backups.valid_backups(root / "backups")


def test_recheck_before_activation_and_rollback_staging(snapshots, tmp_path, monkeypatch):
    root, fid, make = snapshots
    folder = make()
    target = tmp_path / "restored"
    copy = shutil.copy2

    def overlap(source, dest):
        result = copy(source, dest)
        if source.name == "bot.db":
            assert fact_lifecycle.update_fact_everywhere(OWNER, fid, "更正后R95")
        return result

    monkeypatch.setattr(shutil, "copy2", overlap)
    with pytest.raises(guard.RestoreBlocked):
        restore(folder, target, apply=True, authority_dir=root)
    assert not target.exists() and not any(p.is_dir() for p in tmp_path.glob(".restore-*"))


def test_failed_receipt_write_cannot_report_successful_deletion(snapshots, monkeypatch):
    root, fid, make = snapshots
    make()
    with patch.object(guard, "_save", side_effect=OSError("synthetic")):
        with pytest.raises(OSError):
            fact_lifecycle.delete_fact_everywhere(OWNER, fid)
    assert OLD in str(db.list_facts(OWNER, 10))


def test_relation_token_is_independent_and_scoped(snapshots, monkeypatch):
    root, fid, _ = snapshots
    selected = ["memory"]
    first = bundles.export_bundle(OWNER, selected)
    other = bundles.export_bundle("other-F12", selected)
    assert bundles.preview_restore(first, "target")["ok"]
    with monkeypatch.context() as m:
        m.setattr(guard, "STATE", "missing.json")
        assert not bundles.preview_restore(first, "target")["ok"]
    assert fact_lifecycle.delete_fact_everywhere(OWNER, fid)
    # Simulate loss of the original in-database epoch, including a namespace reset.
    with patch.object(bundles.fact_sources, "epoch", return_value=""):
        assert not bundles.preview_restore(first, "target")["ok"]
        with pytest.raises(bundles.BundleError):
            bundles.restore_bundle(first, "target")
        assert bundles.preview_restore(other, "target")["ok"]
