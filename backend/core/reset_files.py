"""重置先提交业务行删除，后清原件。两步间仅保留当前人格的待清文件指纹。"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from ..storage import media_store
from .config import config
from .knowledge import _documents_dir, _owned_original

_KEY = "reset:pending_files"


def _fingerprint(path: Path) -> str:
    # 目录和文件名均不落入 KV。原件被换成同名新文件时不得再次删除。
    try:
        info = path.lstat()
        identity = (info.st_ino, info.st_size, info.st_mtime_ns)
    except FileNotFoundError:
        identity = None
    key = (path.relative_to(config.data_dir).as_posix(), identity)
    return hashlib.sha256(repr(key).encode("utf-8")).hexdigest()


@dataclass
class PendingFiles:
    media: dict[str, str]
    documents: dict[Path, str]
    retained: int

    @classmethod
    def collect(cls, conn, uid: str, media: set[str], candidates: set[str]) -> PendingFiles:
        """只信任入库归属和本地枚举结果，绝不将 KV 内容当成路径。"""
        docs = conn.execute(
            "SELECT id, filename, stored_path FROM kb_documents WHERE user_id=? AND stored_path!=''",
            (uid,),
        ).fetchall()
        originals = {p: _fingerprint(p) for doc in docs
                     if (p := _owned_original(conn, uid, doc)) is not None}
        row = conn.execute(
            "SELECT value FROM kv_store WHERE user_id=? AND key=?", (uid, _KEY)
        ).fetchone()
        tokens = set(json.loads(row[0])) if row else set()
        versions = media_store.media_versions(
            "imgs", candidates if tokens else media, data_dir=config.data_dir
        )
        images = {name: token for name, token in versions.items() if name in media or token in tokens}
        plan = cls(images, originals, len(docs) - len(originals))
        if row:
            directory = _documents_dir(uid)
            if directory.resolve() != config.data_dir.resolve() / directory.relative_to(config.data_dir):
                raise OSError("知识目录已重定向")
            if directory.is_dir():
                for path in directory.iterdir():
                    if not path.is_symlink() and path.is_file() and (token := _fingerprint(path)) in tokens:
                        plan.documents[path] = token
        return plan

    def record(self, conn, uid: str) -> None:
        """与业务行清空共用事务。成功清扫后再移除这条记录。"""
        tokens = [*self.documents.values(), *self.media.values()]
        if tokens:
            conn.execute(
                "INSERT INTO kv_store(user_id, key, value) VALUES (?,?,?)",
                (uid, _KEY, json.dumps(tokens)),
            )

    @staticmethod
    def finish(conn, uid: str) -> None:
        conn.execute("DELETE FROM kv_store WHERE user_id=? AND key=?", (uid, _KEY))

    def remove_originals(self, conn) -> int:
        # 旧版关系包可能仍有其他人格在使用原件，重试时也必须复核。
        referenced = {
            Path(row[0]) for row in conn.execute("SELECT stored_path FROM kb_documents WHERE stored_path!=''")
        }
        removed = 0
        for path, token in self.documents.items():
            if path in referenced or _fingerprint(path) != token:
                self.retained += 1
                continue
            try:
                path.unlink()
            except FileNotFoundError:
                continue
            removed += 1
        return removed
