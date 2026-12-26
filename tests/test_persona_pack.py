# -*- coding: utf-8 -*-
"""NP-13 人格包回归：zip（persona.md + portraits/五档）导入与立绘跟随。

覆盖：合法包导入（立绘落位 + /persona/full/{state} 跟随人格）、缺档回退
包内 plain、无立绘人格回退全局默认、缺 persona.md 400、zip-slip 400、坏 zip 400。

运行：python -m tests.test_persona_pack（或经 pytest tests/ 由套件运行器执行）
"""
import io
import os
import sys
import tempfile
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ["MEMORY_EMBED_FORCE"] = "1"
os.environ["MEMORY_MEM0"] = "0"
os.environ["MEMORY_V2"] = "0"
os.environ["MOOD_CITY"] = ""

_TEST_TMP = Path(tempfile.mkdtemp(prefix="tz_pack_test_"))
_TEST_TMP.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("TZTUZHAN_DATA_DIR", str(_TEST_TMP))  # 收集期不夺 conftest 的隔离目录

from fastapi.testclient import TestClient  # noqa: E402

from backend.app import app  # noqa: E402
import backend.core.initiative as _initiative  # noqa: E402
import backend.session.store as _session_store  # noqa: E402
from backend.core.config import config  # noqa: E402


async def _disabled_initiative_loop() -> None:
    return


_session_store._DB = _TEST_TMP / "sessions.db"


@pytest.fixture(autouse=True)
def _no_background_pollution(monkeypatch, isolated_data_dir):
    """后台主动循环与联网检索只在**单个用例内**关掉（收尾自动还原）。

    Slice 0.2 驳回 #2：这两行以前写在模块级——``initiative.initiative_loop``
    被永久替换成空协程，后续用例（test_proactive_policy::test_initiative_loop_
    actually_ticks）再调用它就是空转；``SEARCH_ENABLED=0`` 留在进程环境里，
    别的用例一旦 config.reload() 就静默关掉检索。
    """
    monkeypatch.setattr(_initiative, "initiative_loop", _disabled_initiative_loop)
    monkeypatch.setenv("SEARCH_ENABLED", "0")
    monkeypatch.setattr(config, "search_enabled", False)


client = TestClient(app)

CARD = """---
name: 测试猫娘
voice: zh-CN-XiaoyiNeural
---

# 测试猫娘
测试用人格卡。
"""

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32  # 合法 PNG 魔数占位


def _make_pack(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, blob in entries.items():
            zf.writestr(name, blob)
    return buf.getvalue()


def _upload(filename: str, data: bytes):
    return client.post(
        "/api/personas/import",
        files={"file": (filename, data, "application/zip")},
        headers={"Origin": "http://127.0.0.1:8801", "Sec-Fetch-Site": "same-origin"},
    )


def _import_catgirl_pack():
    """导入「测试猫娘」人格包（plain+happy 两档立绘），返回接口响应体。"""
    pack = _make_pack({
        "persona.md": CARD.encode("utf-8"),
        "portraits/plain.png": PNG_BYTES,
        "portraits/happy.png": PNG_BYTES,
        "portraits/.DS_Store": b"junk",
    })
    r = _upload("catgirl.zip", pack)
    assert r.status_code == 200, r.text
    return r.json()


def test_import_valid_pack_and_portrait_follows() -> None:
    d = _import_catgirl_pack()
    assert d["ok"] is True
    assert d["persona"]["name"] == "测试猫娘"
    assert d["portraits"] == ["happy", "plain"]

    # 立绘路由：激活人格包内 plain 优先于全局默认
    r_full = client.get("/persona/full")
    assert r_full.status_code == 200
    assert r_full.content == PNG_BYTES
    r_happy = client.get("/persona/full/happy")
    assert r_happy.content == PNG_BYTES
    print("[OK] 合法人格包导入：立绘落位且 /persona/full 跟随人格")


def test_missing_state_falls_back_to_pack_plain() -> None:
    # 自备前置数据：本用例自己导入同一份人格包（以前依赖上一个用例把「测试猫娘」
    # 设成激活人格；每个用例独立数据目录后，激活的仍是默认人格，
    # /persona/full/low 会落到全局默认而不是包内 plain）。
    _import_catgirl_pack()
    # 包只带 plain：访问其他档位回退包内 plain（而非全局差分）
    r_low = client.get("/persona/full/low")
    assert r_low.status_code == 200
    assert r_low.content == PNG_BYTES
    print("[OK] 缺档回退包内 plain")


def test_card_without_portraits_falls_back_global() -> None:
    # 纯 .md 导入（无立绘）：立绘路由回退全局资产
    r = _upload("plain.md", CARD.encode("utf-8"))
    assert r.status_code == 200, r.text
    d = r.json()
    assert d.get("portraits") == []
    # 切到无立绘人格后，/persona/full 应返回全局默认（非测试 PNG 字节）
    r_full = client.get("/persona/full")
    assert r_full.status_code == 200
    assert r_full.content != PNG_BYTES
    print("[OK] 无立绘人格：立绘路由回退全局默认")


def test_pack_without_md_rejected() -> None:
    pack = _make_pack({"portraits/plain.png": PNG_BYTES})
    r = _upload("bad.zip", pack)
    assert r.status_code == 400
    assert "persona.md" in r.json()["error"]
    print("[OK] 缺 persona.md 400")


def test_zip_slip_rejected() -> None:
    pack = _make_pack({
        "persona.md": CARD.encode("utf-8"),
        "portraits/../../evil.png": PNG_BYTES,
    })
    r = _upload("slip.zip", pack)
    assert r.status_code == 400
    assert "不安全" in r.json()["error"]
    print("[OK] zip-slip 路径拒绝 400")


def test_corrupt_zip_rejected() -> None:
    r = _upload("broken.zip", b"this is not a zip file at all........")
    assert r.status_code == 400
    print("[OK] 坏 zip 400")


def test_pack_over_one_mb_imports() -> None:
    """DF-3 回归：>1MB 的包必须完整导入——此前 API 层按 1MB 截断读取，zip
    目录在尾部被截掉，五档立绘包（天然超 1MB）全部被误报「不是有效的 zip」。"""
    big_png = PNG_BYTES + b"\x00" * (1200 * 1024)  # ~1.2MB，跨过旧 1MB 截断线
    pack = _make_pack({
        "persona.md": CARD.encode("utf-8"),
        "portraits/plain.png": big_png,
    })
    r = _upload("big.zip", pack)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ok"] is True and d["portraits"] == ["plain"], d
    from backend.core import persona_profiles as _pp

    saved = (_pp.active_card_path().parent / "portraits" / "plain.png").read_bytes()
    assert len(saved) == len(big_png), "大立绘应完整落盘不被截断"


def test_pack_over_hard_limit_rejected() -> None:
    """30MB 硬上限必须真实生效（修复前该分支因 1MB 截断而不可达）。"""
    from backend.api import personas as _personas
    from backend.core import persona_profiles as _pp

    big_png = PNG_BYTES + b"\x00" * (30 * 1024 * 1024)
    pack = _make_pack({"persona.md": CARD.encode("utf-8"), "portraits/plain.png": big_png})
    try:
        _personas._unpack_persona_pack(pack)
        raise AssertionError("超过 30MB 的包应被拒绝")
    except _pp.PersonaProfileError as exc:
        assert "过大" in str(exc), exc



def test_portrait_write_failure_rolls_back() -> None:
    """DF-13：立绘写盘失败（磁盘满等）→ 回滚整次导入，不留半成品人格。"""
    from unittest.mock import patch
    from pathlib import Path as _Path

    from backend.core import persona_profiles as _pp

    pack = _make_pack({
        "persona.md": CARD.encode("utf-8"),
        "portraits/plain.png": PNG_BYTES,
    })
    before = {p["id"] for p in client.get(
        "/api/personas", headers={"Origin": "http://127.0.0.1:8801", "Sec-Fetch-Site": "same-origin"}
    ).json()["personas"]} if True else set()
    with patch.object(_Path, "write_bytes", side_effect=OSError(28, "No space left on device")):
        r = _upload("rollback.zip", pack)
    assert r.status_code == 500, r.status_code
    assert "已取消本次导入" in r.text, r.text
    after = client.get(
        "/api/personas", headers={"Origin": "http://127.0.0.1:8801", "Sec-Fetch-Site": "same-origin"}
    ).json()["personas"]
    new_ids = [p["id"] for p in after if p["id"] not in before]
    assert not new_ids, f"写盘失败后不得留下半成品人格：{new_ids}"


def main() -> None:
    test_import_valid_pack_and_portrait_follows()
    test_missing_state_falls_back_to_pack_plain()
    test_card_without_portraits_falls_back_global()
    test_pack_without_md_rejected()
    test_zip_slip_rejected()
    test_corrupt_zip_rejected()
    test_pack_over_one_mb_imports()
    test_pack_over_hard_limit_rejected()
    test_portrait_write_failure_rolls_back()
    print("\n=== NP-13 人格包: 9 项全部通过 ===")


if __name__ == "__main__":
    main()
