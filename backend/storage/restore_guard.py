"""Independent restore receipts. Never include this directory's state in a snapshot.

Whole-database restores cannot separate personas. Any withdrawal invalidates all
earlier database receipts. Relationship exports have a separate per-owner token.
No usernames, texts, paths, credentials or timestamps are recorded here.
"""
from __future__ import annotations

import hashlib
import json
import os
import uuid
from contextlib import contextmanager
from pathlib import Path

STATE = "restore-state.json"


class RestoreBlocked(ValueError):
    """The snapshot may still be inspected, but must not become a live database."""


def _fresh() -> dict:
    return {"version": 1, "generation": uuid.uuid4().hex, "receipts": [], "owners": {}}


@contextmanager
def _locked(root: Path, *, create=False):
    """One short, cross-process critical section. Do not hold it while copying files."""
    root = Path(root)
    if create:
        root.mkdir(exist_ok=True, parents=True)
    path = root / STATE
    lock = root / ".restore-state.lock"
    if not create and not path.is_file():
        raise RestoreBlocked("缺少独立撤销记录。只能核验备份，不能恢复或重建索引")
    if path.is_symlink() or lock.is_symlink():
        raise RestoreBlocked("撤销记录路径不安全")
    with lock.open("a+b") as handle:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        # The OS releases the advisory lock on close, including on process exit.
        if not path.exists() and create:
            state = _fresh()
            _save(root, state)
        else:
            try:
                state = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise RestoreBlocked("无法核验撤销记录，拒绝恢复") from exc
        if (not isinstance(state, dict) or state.get("version") != 1
                or not isinstance(state.get("generation"), str) or not state["generation"]
                or not isinstance(state.get("receipts"), list)
                or not isinstance(state.get("owners"), dict)):
            raise RestoreBlocked("撤销记录无效，拒绝恢复")
        yield state


def _save(root: Path, state: dict) -> None:
    tmp = root / f".restore-state-{uuid.uuid4().hex}.tmp"
    try:
        with tmp.open("x", encoding="utf-8") as stream:
            json.dump(state, stream, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, root / STATE)
    finally:
        tmp.unlink(missing_ok=True)


def _owner(uid: str) -> str:
    return hashlib.sha256(uid.encode("utf-8")).hexdigest()


def owner_generation(root: Path, uid: str, *, create=False) -> str | None:
    with _locked(root, create=create) as state:
        key = _owner(uid)
        if create and key not in state["owners"]:
            state["owners"][key] = uuid.uuid4().hex
            _save(root, state)
        return state["owners"].get(key)


@contextmanager
def withdrawing(root: Path, users: set[str] | None = None):
    """Persist the veto before committing the deletion; a failed commit errs safe."""
    with _locked(root, create=True) as state:
        new = _fresh()
        if users is not None:
            new["owners"] = state["owners"]
            for uid in users:
                new["owners"].pop(_owner(uid), None)
        _save(root, new)
        yield


def require_live_root(root: Path) -> None:
    if (Path(root) / "manifest.json").is_file():
        raise RestoreBlocked("不能将备份目录用作运行库，请先通过恢复校验")


def begin_snapshot(root: Path) -> str:
    require_live_root(root)
    with _locked(root, create=True) as state:
        return state["generation"]


def _digest(manifest: dict) -> str:
    raw = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def register(root: Path, manifest: dict) -> None:
    """Bind the exact manifest, including file digests, to a non-revoked generation."""
    with _locked(root) as state:
        if manifest["restore_generation"] != state["generation"]:
            raise RestoreBlocked("备份期间发生撤销操作，请重新备份")
        state["receipts"].append(_digest(manifest))
        _save(root, state)


@contextmanager
def permitted(manifest: dict, authority_dir: Path | None = None):
    """Trust only configured or independently supplied state, never a path from a backup."""
    if not manifest.get("restore_generation"):
        raise RestoreBlocked("旧备份缺少撤销代次。可单独核验，禁止直接恢复或重建索引")
    if authority_dir is None:
        authority_dir = Path(os.environ.get("TZTUZHAN_DATA_DIR") or Path(__file__).resolve().parents[2] / "data")
    with _locked(authority_dir) as state:
        if (state["generation"] != manifest["restore_generation"]
                or _digest(manifest) not in state["receipts"]):
            raise RestoreBlocked("备份已过期或来源无法核实，不能恢复。请使用撤销后的新备份")
        yield


def check_manifest(manifest: dict, authority_dir: Path | None = None) -> None:
    with permitted(manifest, authority_dir):
        pass
