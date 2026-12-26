# -*- coding: utf-8 -*-
"""加密媒体资产读写边界：明文与 TZFC 容器统一入口。

L1 storage 模块：不导入 ``backend.core``，由调用方传入 ``data_dir``（如 ``config.data_dir``）。
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import threading
import uuid
from pathlib import Path
from typing import Any

from .file_container import _decrypt_stream, encrypt_stream
from .runtime import database_key_or_none, encrypted_mode

_INDEX_LOCK = threading.RLock()
_INDEX_NAME = "asset-index.json"


def _norm_rel(rel_path: str | Path) -> str:
    rel = Path(rel_path).as_posix().lstrip("/")
    if not rel or ".." in Path(rel).parts:
        raise ValueError(f"非法媒体相对路径: {rel_path!r}")
    return rel


def _index_path(root: Path) -> Path:
    return root / _INDEX_NAME


def _load_index(root: Path, *, strict: bool = False) -> dict[str, dict[str, Any]]:
    with _INDEX_LOCK:
        path = _index_path(root)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            if strict and (root / "assets").is_dir() and any((root / "assets").glob("*.tzenc")):
                raise OSError("媒体索引缺失")
            return {}
        except (OSError, ValueError):
            if strict:
                raise
            return {}
        if strict and not isinstance(raw, dict):
            raise ValueError("媒体索引损坏")
        if strict:
            for entry in raw.values():
                name = entry.get("container") if isinstance(entry, dict) else None
                if not isinstance(name, str) or Path(name).name != name or not name.endswith(".tzenc"):
                    raise ValueError("媒体容器名称无效")
        return raw if isinstance(raw, dict) else {}


def _save_index(root: Path, index: dict[str, dict[str, Any]]) -> None:
    with _INDEX_LOCK:
        root.mkdir(parents=True, exist_ok=True)
        path = _index_path(root)
        tmp = root / f".{_INDEX_NAME}.{uuid.uuid4().hex}.tmp"
        tmp.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)


def _key_id(master_key: bytes) -> str:
    return hashlib.sha256(master_key).hexdigest()[:16]


def save_media(
    rel_path: str | Path,
    data: bytes,
    *,
    domain: str = "media",
    data_dir: Path,
) -> Path:
    """保存媒体字节到明文路径或加密 TZFC 容器，返回对应逻辑路径。"""
    root = Path(data_dir)
    rel = _norm_rel(rel_path)
    logical_path = root / rel
    if not encrypted_mode():
        logical_path.parent.mkdir(parents=True, exist_ok=True)
        logical_path.write_bytes(data)
        return logical_path

    mk = database_key_or_none()
    if mk is None:
        raise RuntimeError("加密模式下缺少数据库密钥")
    kid = _key_id(mk)
    assets_dir = root / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    writer = None
    container_path: Path | None = None
    object_id = ""
    for _ in range(8):
        object_id = uuid.uuid4().hex
        candidate = assets_dir / f"{object_id}.tzenc"
        try:
            writer = candidate.open("xb")
            container_path = candidate
            break
        except FileExistsError:
            continue
    if writer is None or container_path is None:
        raise FileExistsError("无法分配加密媒体容器文件名")

    try:
        with io.BytesIO(data) as reader, writer:
            info = encrypt_stream(
                reader,
                writer,
                mk,
                key_id=kid,
                domain=domain,
                object_id=object_id,
            )
            writer.flush()
            os.fsync(writer.fileno())
    except Exception:
        container_path.unlink(missing_ok=True)
        raise

    old_container: str | None = None
    with _INDEX_LOCK:
        index = _load_index(root)
        prev = index.get(rel)
        if isinstance(prev, dict):
            prev_name = prev.get("container")
            if isinstance(prev_name, str) and prev_name != container_path.name:
                old_container = prev_name
        index[rel] = {
            "container": container_path.name,
            "domain": domain,
            "sha256": info.plaintext_sha256,
            "size": info.plaintext_size,
        }
        _save_index(root, index)

    if old_container:
        (assets_dir / old_container).unlink(missing_ok=True)
    return logical_path


def read_media(rel_path: str | Path, *, data_dir: Path) -> bytes | None:
    """读取媒体字节；加密模式下按 asset-index.json 从 TZFC 容器解密。"""
    root = Path(data_dir)
    rel = _norm_rel(rel_path)
    if encrypted_mode():
        mk = database_key_or_none()
        if mk is None:
            raise RuntimeError("加密模式下缺少数据库密钥")
        kid = _key_id(mk)
        index = _load_index(root)
        entry = index.get(rel)
        if isinstance(entry, dict) and isinstance(entry.get("container"), str):
            container_path = root / "assets" / entry["container"]
            if container_path.is_file():
                domain = entry.get("domain")
                expected_domain = str(domain) if isinstance(domain, str) and domain else None
                output = io.BytesIO()
                with container_path.open("rb") as reader:
                    _decrypt_stream(
                        reader,
                        output,
                        mk,
                        expected_key_id=kid,
                        expected_domain=expected_domain,
                    )
                return output.getvalue()
        plain = root / rel
        return plain.read_bytes() if plain.is_file() else None

    plain = root / rel
    return plain.read_bytes() if plain.is_file() else None


def list_media_names(subdir: str, *, data_dir: Path, strict: bool = False) -> set[str]:
    """列出 ``subdir`` 下全部媒体文件名（明文文件 + asset-index 索引条目）。"""
    root = Path(data_dir)
    clean = _norm_rel(subdir).rstrip("/")
    names: set[str] = set()
    plain_dir = root / clean
    if strict and plain_dir.resolve() != root.resolve() / clean:
        raise OSError("媒体目录已重定向")
    if plain_dir.is_dir():
        try:
            names.update(p.name for p in plain_dir.iterdir() if p.is_file())
        except OSError:
            if strict:
                raise
    prefix = f"{clean}/"
    for rel in _load_index(root, strict=strict):
        if rel.startswith(prefix):
            tail = rel[len(prefix):]
            if tail and "/" not in tail:
                if strict and (Path(tail).name != tail or tail in (".", "..") or "\\" in tail):
                    raise ValueError("媒体索引路径无效")
                names.add(tail)
    return names


def _media_version(root: Path, rel: str, index: dict) -> str:
    # 加密资产每次保存都分配新容器，即使逻辑文件名相同。明文和容器可同时存在。
    try:
        stat = (root / rel).lstat()
        plain = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
    except FileNotFoundError:
        plain = None
    identity = (rel, plain, index.get(rel, {}).get("container"))
    return hashlib.sha256(repr(identity).encode("utf-8")).hexdigest()


def media_versions(subdir: str, names: set[str], *, data_dir: Path) -> dict[str, str]:
    """一次读取索引，为当前清理候选生成不包含原始文件名的版本指纹。"""
    if not names:
        return {}
    root = Path(data_dir)
    with _INDEX_LOCK:
        index = _load_index(root, strict=True)
        return {name: _media_version(root, _norm_rel(f"{subdir}/{name}"), index) for name in names}


def delete_media(rel_path: str | Path, *, data_dir: Path, expected_version: str | None = None) -> bool:
    """删除明文文件及/或加密媒体索引与容器，返回是否有任一项被删除。"""
    root = Path(data_dir)
    rel = _norm_rel(rel_path)
    removed = False

    with _INDEX_LOCK:
        index = _load_index(root, strict=True)
        if expected_version is not None and expected_version != _media_version(root, rel, index):
            raise OSError("待清理的媒体已被替换")
        plain = root / rel
        if plain.is_file():
            plain.unlink()
            removed = True

        entry = index.pop(rel, None)
        if entry is not None:
            name = entry["container"]
            # 容器被占用时仍保留索引，使下次清理能找到同一个文件。
            shared = any(isinstance(v, dict) and v.get("container") == name for v in index.values())
            if not shared:
                assets = root / "assets"
                if assets.resolve() != root.resolve() / "assets":
                    raise OSError("媒体容器目录已重定向")
                (assets / name).unlink(missing_ok=True)
            _save_index(root, index)
            removed = True
    return removed
