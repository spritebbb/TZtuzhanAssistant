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


def _load_index(root: Path) -> dict[str, dict[str, Any]]:
    with _INDEX_LOCK:
        path = _index_path(root)
        if not path.is_file():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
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


def list_media_names(subdir: str, *, data_dir: Path) -> set[str]:
    """列出 ``subdir`` 下全部媒体文件名（明文文件 + asset-index 索引条目）。"""
    root = Path(data_dir)
    clean = _norm_rel(subdir).rstrip("/")
    names: set[str] = set()
    plain_dir = root / clean
    if plain_dir.is_dir():
        try:
            names.update(p.name for p in plain_dir.iterdir() if p.is_file())
        except OSError:
            pass
    prefix = f"{clean}/"
    for rel in _load_index(root):
        if rel.startswith(prefix):
            tail = rel[len(prefix):]
            if tail and "/" not in tail:
                names.add(tail)
    return names


def delete_media(rel_path: str | Path, *, data_dir: Path) -> bool:
    """删除明文文件及/或加密媒体索引与容器，返回是否有任一项被删除。"""
    root = Path(data_dir)
    rel = _norm_rel(rel_path)
    removed = False

    plain = root / rel
    if plain.is_file():
        plain.unlink()
        removed = True

    container_name: str | None = None
    with _INDEX_LOCK:
        index = _load_index(root)
        entry = index.pop(rel, None)
        if isinstance(entry, dict):
            removed = True
            cname = entry.get("container")
            if isinstance(cname, str) and cname:
                container_name = cname
            _save_index(root, index)

    if container_name:
        container_path = root / "assets" / container_name
        if container_path.is_file():
            container_path.unlink(missing_ok=True)
    return removed
