# -*- coding: utf-8 -*-
"""P3-04 E：「启用加密」一键 API 全流程回归（一次性数据）。

场景：明文数据目录（真实 schema + 会话 + 资产 + 人格卡 + 用户配置）→
POST /api/encryption/enable → 迁移完成 → 数据经加密库可读、人格卡仍可加载、
用户配置随迁、向量重建被调度；cleanup 后明文目录删除。
"""
from __future__ import annotations

import gc
import json
import os
import shutil
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# 一次性根目录：DATA 与迁移产生的 ``data.plaintext-*`` 兄弟目录都关在里面。
_ROOT = tempfile.mkdtemp(prefix="tztuzhan_enc_enable_")
DATA = str(Path(_ROOT) / "data")
os.environ.setdefault("TZTUZHAN_DATA_DIR", DATA)  # 收集期不夺 conftest 的隔离目录
os.environ.setdefault("MEMORY_V2", "0")
os.environ.setdefault("MEMORY_MEM0", "0")

PASS = "enable-flow 口令"


def _release_vector_store() -> None:
    """Slice 0.3 驳回 #1：切目录前先放掉 Chroma 的 SQLite 句柄。

    ``chromadb.PersistentClient`` 会钉住 ``DATA/chroma`` 的 SQLite（含 -wal/-shm
    与迁移用的目录句柄），迁移引擎 rename 整个数据目录时 Windows 报 WinError 5
    （拒绝访问）。xdist 场景下别的 worker 已把向量库初始化过，_client 往往非空，
    句柄就更容易残留。``_collections`` 里缓存的 collection 对象自身也持连接，
    所以连同缓存一起清空，再 gc 收一轮，释放被循环引用挂住的最后引用。
    """
    try:
        from backend.core.memory import vector_store

        vector_store.shutdown()
        # 缓存对象自己持连接：只清 _client 会留下指向旧目录的 collection。
        vector_store._collections.clear()
    except Exception:  # noqa: BLE001 - 释放失败不该掩盖真正的迁移断言
        pass
    gc.collect()


def _rebind_all_to(data: Path) -> None:
    """把进程内所有「导入期固化了路径」的东西显式搬到 data。

    Slice 0.2 驳回 #2：conftest 的 isolated_data_dir 已经把 config.data_dir /
    userdb / session.store._DB / agent.session._DB 搬到用例自己的 tmp_path。
    只设 TZTUZHAN_DATA_DIR 环境变量对已创建的 config 单例无效——数据会写进
    tmp_path，而本用例的明文目录是 DATA，迁移时目录切换（rename）撞上仍被
    tmp_path 连接占用的句柄，报 WinError 5。
    """
    # Slice 0.3 驳回 #1：先放句柄再改路径，否则重建出来的 client 又钉住旧目录。
    _release_vector_store()

    from backend.core import features
    from backend.core import persona_profiles as profiles
    from backend.core import userdb as userdb_mod
    from backend.session import store as session_store
    from backend.agent import session as agent_session

    userdb_mod.config.rebind_data_dir(data)
    userdb_mod.db.rebind_data_dir(data)
    features.rebind_data_dir(data)
    # 人格库同样要跟过来：_ROOT/_STATE 是一对（_STATE 用旧 _ROOT 拼出来的兄弟
    # 常量），只改 config.data_dir 的话 ensure_library 仍会往上一份目录里建卡，
    # 「人格文件库随迁」这条断言就只是在断言上一次的残留。
    profiles._ROOT = data / "personas"
    profiles._STATE = profiles._ROOT / "active.json"
    profiles._cached_active_id = None
    profiles._cached_state_mtime = 0.0

    session_store._DB = data / "sessions.db"
    session_store._initialized = False
    session_store._init()
    session_store._initialized = True

    agent_session._DB = data / "agent_tasks.db"
    agent_session._initialized = False
    agent_session._init()
    agent_session._initialized = True


def _make_plaintext_data() -> None:
    data = Path(DATA)
    data.mkdir(parents=True, exist_ok=True)
    _rebind_all_to(data)

    from backend.core.userdb import db

    db._ensure_connected()
    db.ensure_user("assistant-main")
    db.add_fact("assistant-main", "启用加密前的事实")
    db.close()

    from backend.agent import session as agent_session

    agent_session._connect().close()
    # 运行配置（应随迁）。life_templates 必须关：冷启动无冷却时后台生活事件
    # 必触发，commit_life_event 会在 enable 的拷贝窗口内重连写源库，manifest
    # 保守校验（防数据损坏）随即拒绝迁移——与被测功能无关的后台写库竞态。
    (data / "feature_flags.json").write_text(json.dumps(
        {"compact_ui_enabled": False, "life_templates_enabled": False}), encoding="utf-8")
    # 人格文件库（应明文随迁且保持可读）
    persona_dir = data / "personas" / "default"
    persona_dir.mkdir(parents=True)
    (persona_dir / "card.md").write_text("# E2E 人格卡", encoding="utf-8")
    (data / "documents").mkdir()
    (data / "documents" / "a.txt").write_text("资产", encoding="utf-8")


async def _noop_async(*_args, **_kwargs):
    return None


def _noop_migrate(*_args, **_kwargs) -> dict:
    return {"ok": True, "skipped": True, "reason": "patched by test_encryption_enable"}


def _quiet_background_tasks(stack: ExitStack) -> None:
    """把两个会在 enable 的拷贝窗口内重开 DATA 子目录的后台任务钉成空转。

    WinError 5（拒绝访问）的成因：``POST /api/encryption/enable`` 期间迁移引擎
    要 rename **整个** 数据目录，而 ``TestClient(create_app())`` 启动时拉起的两
    个后台任务会在这段时间里重新打开 DATA 下的子目录——

    - ``memory.migration.migrate``（线程里跑存量记忆迁移，会重开 ``DATA/chroma``）；
    - ``maintenance.loop.maintenance_loop``（周期维护，会重开 ``DATA/backups``
      与三个库的 checkpoint 连接）。

    Windows 下这些句柄不释放，rename 就报 WinError 5，用例随机红。它们与
    「启用加密」本身无关（迁移期间本来就该停写），所以在用例范围内换成空协程。

    三处都要打：``backend.app`` 在 import 时就把 ``maintenance_loop`` 绑到了
    自己的命名空间（``from .maintenance.loop import ... maintenance_loop``），
    只打 ``backend.maintenance.loop`` 对它无效；``migrate`` 是 lifespan 里的
    函数内 import，打源模块即可。
    """
    from backend.core.memory import migration as migration_mod
    from backend.maintenance import loop as loop_mod
    from backend import app as app_mod

    stack.enter_context(mock.patch.object(migration_mod, "migrate", _noop_migrate))
    stack.enter_context(mock.patch.object(loop_mod, "maintenance_loop", _noop_async))
    if hasattr(app_mod, "maintenance_loop"):
        stack.enter_context(
            mock.patch.object(app_mod, "maintenance_loop", _noop_async)
        )


def main() -> None:
    _make_plaintext_data()

    from fastapi.testclient import TestClient
    from backend.app import create_app
    from backend.core.key_broker import reset_for_testing

    reset_for_testing()
    # 后台启动任务已在上面 import backend.app 之后打过补丁（见 _quiet_background_tasks），
    # 整个 enable 流程都在这层补丁下跑。
    with ExitStack() as patched:
        _quiet_background_tasks(patched)
        with TestClient(create_app()) as client:
            # 启用前：明文、无槽
            st = client.get("/api/encryption/status").json()
            assert st["data_encrypted"] is False and st["slots_initialized"] is False, st

            # 口令不一致 → 400 且不产生任何半截状态
            r = client.post("/api/encryption/enable",
                            json={"passphrase": "a", "passphrase_repeat": "b"})
            assert r.status_code == 400, r.text

            # 一键启用（现场初始化密钥槽 + 迁移 + 向量重建调度）
            # Slice 0.3 驳回 #1：create_app / status 查询可能已把向量库懒初始化到
            # DATA/chroma，迁移要 rename 这个目录，先放掉 SQLite 句柄再 POST。
            _release_vector_store()
            r = client.post("/api/encryption/enable",
                            json={"passphrase": PASS, "passphrase_repeat": PASS})
            assert r.status_code == 200, r.text
            journal = r.json()["journal"]
            assert journal["state"] == "cleanup_pending", journal
            assert journal.get("carried_over"), journal

            # 加密态生效：status、重复启用 409
            st = client.get("/api/encryption/status").json()
            assert st["data_encrypted"] is True and st["journal_state"] == "cleanup_pending"
            r = client.post("/api/encryption/enable",
                            json={"passphrase": PASS, "passphrase_repeat": PASS})
            assert r.status_code == 409

            # 数据经加密库可读（惰性重连）
            facts = client.get("/api/memory/facts?limit=10").json()["facts"]
            assert any(f["content"] == "启用加密前的事实" for f in facts), facts

            # 人格文件库明文随迁且可读（/api/personas 走文件读取端）
            personas = client.get("/api/personas").json()
            assert personas.get("active", {}).get("name"), personas

            # 运行配置随迁
            assert json.loads((Path(DATA) / "feature_flags.json").read_text(encoding="utf-8"))[
                "compact_ui_enabled"] is False

            # 迁移门已放、数据目录无明文 bot.db 残留
            assert client.get("/api/encryption/status").json()["gate_engaged"] is False
            assert not (Path(DATA) / "bot.db").read_bytes().startswith(b"SQLite format 3")

            # cleanup：用户确认后删明文目录
            r = client.post("/api/encryption/cleanup")
            assert r.status_code == 200, r.text
            assert not Path(json.dumps(journal["plaintext_keep"]).strip('"')).exists()
            st = client.get("/api/encryption/status").json()
            assert st["journal_state"] == "encrypted"

    reset_for_testing()
    # 收尾：先关常驻连接再删整个一次性根目录（Windows 下 -wal/-shm 句柄未释放
    # 时 rmtree 会留残骸）。
    try:
        from backend.core import telemetry as _telemetry

        _telemetry.close_for_tests()
    except Exception:  # noqa: BLE001 - 关不掉不影响结论
        pass
    shutil.rmtree(_ROOT, ignore_errors=True)
    print("\n=== P3-04 E 启用加密全流程：全部通过 ===")


def test_main() -> None:
    """原生入口：验证「启用加密」一键 API 的迁移、加密态读取、人格与配置随迁及 cleanup 全流程。"""
    main()


if __name__ == "__main__":
    main()
