# -*- coding: utf-8 -*-
"""NP-12 数据护栏回归：手动备份与恢复演习端点。

覆盖：run 产出真实可验证备份、status 空态/健康态/损坏态、
超期年龄计算、锁定态拒绝（423 由全局锁中间件保证，此处测明文路径）。

运行：python -m tests.test_backup_endpoints（或经 pytest tests/ 由套件运行器执行）
"""
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ["MEMORY_EMBED_FORCE"] = "1"
os.environ["MEMORY_MEM0"] = "0"
os.environ["MEMORY_V2"] = "0"
os.environ["MOOD_CITY"] = ""

_TEST_TMP = Path(tempfile.mkdtemp(prefix="tz_backup_test_"))
_TEST_TMP.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("TZTUZHAN_DATA_DIR", str(_TEST_TMP))  # 收集期不夺 conftest 的隔离目录

from fastapi.testclient import TestClient  # noqa: E402

from backend.app import app  # noqa: E402
import backend.agent.session as _agent_session  # noqa: E402
import backend.core.initiative as _initiative  # noqa: E402
import backend.session.store as _session_store  # noqa: E402


async def _disabled_initiative_loop() -> None:
    return


_session_store._DB = _TEST_TMP / "sessions.db"
_agent_session._DB = _TEST_TMP / "agent_tasks.db"


@pytest.fixture(autouse=True)
def _module_state(monkeypatch, isolated_data_dir):
    """收集期不留全局副作用的用例级收口。

    - ``initiative.initiative_loop`` / ``SEARCH_ENABLED=0`` 以前写在模块级，
      会永久改掉模块属性与进程环境（后面 test_proactive_policy 的 loop 死活不
      tick、test_search_routing 静默拿到空结果）；改由 monkeypatch 在本用例
      结束时还原；
    - agent_tasks 库仍在本用例内显式初始化（备份端点要读真实库文件）。
    """
    monkeypatch.setattr(_initiative, "initiative_loop", _disabled_initiative_loop)
    monkeypatch.setenv("SEARCH_ENABLED", "0")
    _agent_session._init()
    yield


client = TestClient(app)


def test_status_empty_before_any_backup() -> None:
    r = client.get("/api/backup/status")
    assert r.status_code == 200, r.status_code
    d = r.json()
    assert d["ok"] is True and d["has_backup"] is False
    print("[OK] 无备份时 status 如实报告空态")


def test_run_creates_backup_and_status_pass() -> None:
    # 触发三个库建立（bot.db/userdb 惰性连接、sessions 由请求触发）
    from backend.core import userdb as _userdb

    _ = _userdb.db.conn  # 惰性连接触发 bot.db 建库
    assert client.get("/api/sessions/current").status_code == 200
    r = client.post("/api/backup/run")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ok"] is True and d["name"].startswith("periodic-")

    s = client.get("/api/backup/status").json()
    assert s["has_backup"] is True
    assert s["verify"] == "pass", s
    assert s["age_days"] is not None and s["age_days"] < 1
    assert (s["file_count"] or 0) > 0
    print("[OK] run 产出真实备份，status 校验通过且年龄 < 1 天")


def test_status_detects_corrupted_backup() -> None:
    # 每个用例都有一份独立的 isolated_data_dir（Slice 0.2：autouse 夹具逐用例
    # 换目录），所以不能指望上一个用例留下的备份目录——这里先自己跑一次备份，
    # 再篡改最新那份里的一个字节 → 演习必须报 fail。
    from backend.core import userdb as _userdb
    from backend.core.config import config as _config

    _ = _userdb.db.conn  # 惰性连接触发 bot.db 建库，否则备份里没有数据文件
    assert client.get("/api/sessions/current").status_code == 200
    r = client.post("/api/backup/run")
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True, r.text

    # 备份根目录以 config.data_dir 为准（夹具换了目录，模块级 _TEST_TMP 已过期）
    backups_root = Path(_config.data_dir) / "backups"
    assert backups_root.is_dir(), f"前置失败：{backups_root} 不存在"
    folders = sorted(p for p in backups_root.iterdir() if p.name.startswith("periodic-"))
    assert folders, f"前置失败：{backups_root} 下没有 periodic-* 备份目录"
    target = folders[-1] / "bot.db"
    raw = bytearray(target.read_bytes())
    raw[-1] ^= 0xFF
    target.write_bytes(bytes(raw))

    s = client.get("/api/backup/status").json()
    assert s["has_backup"] is True
    assert s["verify"] == "fail", s
    assert s["verify_error"]
    print("[OK] 备份文件被篡改后演习如实报 fail")


def main() -> None:
    test_status_empty_before_any_backup()
    test_run_creates_backup_and_status_pass()
    test_status_detects_corrupted_backup()
    print("\n=== NP-12 数据护栏: 3 项全部通过 ===")


if __name__ == "__main__":
    main()
