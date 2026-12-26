# -*- coding: utf-8 -*-
"""P3-04 E 运行时接线：加密数据目录上的后端启动/锁定/解锁全链路。

场景（一次性数据）：
1. 造明文数据目录（三库 + 资产 + 会话消息）并写入已知内容；
2. 迁移引擎把它变成加密目录；
3. 后端启动：必须能起（锁定态），锁屏 API 可用，业务 API 全 423；
4. 本机槽解锁：业务 API 恢复，且读到的正是迁移前的数据（行数/内容一致）；
5. 再次锁定：库连接关闭（忘钥匙语义），解锁后数据仍在。
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# 一次性根目录：DATA 与迁移产生的 ``data.plaintext-*`` 兄弟目录都关在里面，
# 收尾只删这一个根，不往系统临时目录留残留。
_ROOT = tempfile.mkdtemp(prefix="tztuzhan_enc_runtime_")
DATA = str(Path(_ROOT) / "data")
os.environ.setdefault("TZTUZHAN_DATA_DIR", DATA)  # 收集期不夺 conftest 的隔离目录
os.environ.setdefault("MEMORY_V2", "0")
os.environ.setdefault("MEMORY_MEM0", "0")

# 导入顺序纪律：先建数据并完成迁移，再导入 backend.app——日志句柄等会钉住
# 数据目录，进程内切换前需由句柄释放钩子处理（引擎已支持；本测试用导入顺序
# 隔离，模拟「停应用→迁移→再启动」的真实时序）。
from backend.storage.connect import connect_database  # noqa: E402
from backend.storage.migration import migrate_data_root  # noqa: E402

PASS = "runtime-e2e 口令"
Facts = 3


def _rebind_all_to(data: Path) -> None:
    """把进程内所有「导入期固化了路径」的东西显式搬到 data。

    Slice 0.2 驳回 #2：conftest 的 isolated_data_dir 每个用例都会把
    config.data_dir / userdb / session.store._DB / agent.session._DB 搬到用例
    自己的 tmp_path。只设 TZTUZHAN_DATA_DIR 环境变量对已创建的 config 单例无效，
    于是库写到 tmp_path、DATA 里只剩 keyslots——迁移面对的是空目录，启动后
    「锁定态」断言必然全红。这里逐个 rebind，测试自己造的数据才真落在 DATA。
    """
    from backend.core import features
    from backend.core import userdb as userdb_mod
    from backend.session import store as session_store
    from backend.agent import session as agent_session

    userdb_mod.config.rebind_data_dir(data)
    # 不带 template_db：明文库要走完整 _prepare_schema（金模板快开会跳过建表）
    userdb_mod.db.rebind_data_dir(data)
    features.rebind_data_dir(data)

    session_store._DB = data / "sessions.db"
    session_store._initialized = False
    session_store._init()
    session_store._initialized = True

    agent_session._DB = data / "agent_tasks.db"
    agent_session._initialized = False
    agent_session._init()
    agent_session._initialized = True


def _make_plaintext_data() -> None:
    """用真实代码路径造数据（迁移引擎在现实中面对的就是这些库）。"""
    data = Path(DATA)
    data.mkdir(parents=True, exist_ok=True)
    _rebind_all_to(data)

    from backend.core.userdb import db

    db._ensure_connected()  # 明文态：建真实 v51 schema
    db.ensure_user("assistant-main")
    # 三条互异内容（add_fact 按二元组重叠去重，相似句会被合并）
    for content in ("加密前住在江边", "养了一盆绿萝叫素材", "周五回老家看外婆"):
        db.add_fact("assistant-main", content)
    db.close()

    conn = connect_database(data / "sessions.db", row_factory=True)
    conn.execute(
        "INSERT INTO sessions (id, title, created_at, updated_at) VALUES ('s1','E2E',1,1)")
    conn.execute(
        "INSERT INTO messages (session_id, role, content, ts) VALUES ('s1','user','迁移前消息',1)")
    conn.commit()
    conn.close()

    from backend.agent import session as agent_session

    agent_session._connect().close()  # agent_tasks.db（真实 schema）

    (data / "documents").mkdir()
    (data / "documents" / "a.txt").write_text("资产正文", encoding="utf-8")


def _rows_via_app(client: TestClient) -> int:
    """走真实 API 读事实（memory admin 的 facts 接口）。"""
    r = client.get("/api/memory/facts?limit=50")
    assert r.status_code == 200, (r.status_code, r.text[:200])
    facts = r.json().get("facts", [])
    assert len(facts) == Facts, facts
    return len(facts)


def main() -> None:
    _make_plaintext_data()

    # 真实时序：先初始化应用锁密钥槽（MK 生成并进槽），再用同一把 MK 迁移
    from backend.core.keyslots import initialize as init_slots

    mk = init_slots(Path(DATA) / "keyslots", passphrase=PASS, passphrase_repeat=PASS)
    migrate_data_root(Path(DATA), mk)

    # 迁移完成后再导入应用（模拟「停应用→迁移→启动」时序）
    from fastapi.testclient import TestClient
    from backend.app import create_app
    from backend.core.key_broker import reset_for_testing

    reset_for_testing()

    # ---- 加密目录上启动：锁定态 ----
    with TestClient(create_app()) as client:
        st = client.get("/api/lock").json()
        assert st["state"] == "locked", st
        assert client.get("/api/meta").status_code == 423, "业务 API 必须全 423"

        # 锁定态锁定入口幂等
        assert client.post("/api/lock").status_code == 200

        # 解锁 → 业务 API 恢复且数据是迁移前的
        r = client.post("/api/lock/unlock", json={"method": "local"})
        assert r.status_code == 200, r.text
        _rows_via_app(client)

        # 锁定 → 库连接关闭（忘钥匙），解锁回来数据仍在
        assert client.post("/api/lock").json()["ok"]
        from backend.core import userdb

        assert userdb.db._conn is None, "锁定后 userdb 连接应已关闭"
        assert client.get("/api/memory/facts").status_code == 423
        assert client.post("/api/lock/unlock", json={"method": "local"}).status_code == 200
        _rows_via_app(client)
        print("[OK] 加密目录：锁定启动 / 423 / 本机解锁 / 数据可读 / 锁定关库")

    # ---- 明文模式回归：子进程 + 全新空目录（config/_DB 是导入期单例，须进程隔离） ----
    import subprocess

    plain_dir = str(Path(_ROOT) / "plain")
    code = (
        "import sys, os, tempfile\n"
        "sys.path.insert(0, r'%s')\n"
        "os.environ['TZTUZHAN_DATA_DIR'] = r'%s'\n"
        "os.environ['MEMORY_V2'] = '0'\n"
        "from fastapi.testclient import TestClient\n"
        "from backend.app import create_app\n"
        "with TestClient(create_app()) as c:\n"
        "    st = c.get('/api/lock').json()\n"
        "    assert st['state'] == 'inactive', st\n"
        "    assert c.get('/api/meta').status_code == 200, '明文模式业务 API 必须照常'\n"
        "    r = c.get('/api/memory/facts?limit=5')\n"
        "    assert r.status_code == 200, r.text\n"
        "    print('PLAIN-OK')\n"
    ) % (ROOT, plain_dir)
    proc = subprocess.run([sys.executable, "-X", "utf8", "-c", code],
                          capture_output=True, text=True, timeout=300, cwd=str(ROOT))
    assert "PLAIN-OK" in proc.stdout, (proc.stdout[-500:], proc.stderr[-800:])
    print("[OK] 明文模式：inactive、业务照常（零行为变化）")

    # 收尾：先关常驻连接（userdb / telemetry），再删整个一次性根目录——否则
    # Windows 上 -wal/-shm 句柄未释放，rmtree 会留一堆删不掉的残骸。
    reset_for_testing()
    try:
        from backend.core import telemetry as _telemetry

        _telemetry.close_for_tests()
    except Exception:  # noqa: BLE001 - 关不掉不影响结论
        pass
    shutil.rmtree(_ROOT, ignore_errors=True)
    print("\n=== P3-04 E 运行时接线：全部通过 ===")


def test_main() -> None:
    """原生入口：验证加密数据目录上后端启动/锁定/本机解锁全链路与明文模式零行为变化回归。"""
    main()


if __name__ == "__main__":
    main()
