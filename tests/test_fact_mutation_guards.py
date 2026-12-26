"""F06：异步纠偏、到期扫描和管理页面都只能修改各自看到的事实。"""
import json
import sqlite3
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from backend.core import fact_decay, fact_lifecycle as lifecycle
from backend.core import memory_correction, memory_salience as salience
from backend.core.userdb import db
from backend.repositories.memory_repo import memory_repo
from backend.storage.db_gateway import gateway

UID = "guard-a"


def seed(text, **kwargs):
    db.ensure_user(UID)
    fid = db.add_fact(UID, text, **kwargs)
    assert fid is not None
    return fid


async def test_delayed_arbiter_only_deletes_unchanged_eligible_facts(monkeypatch):
    edited = seed("山间旧车站")
    pinned = seed("草莓三明治")
    unchanged = seed("雨天跑步")
    seed("白色风筝", pinned=True)
    seed("黄色森林", surface_policy="never_surface")
    seed("星期天航班", expires_at="2000-01-01T00:00:00")
    seed("明天吃面", conflicts_with_fact_id=edited)
    prompts = []

    async def decide(messages, **kwargs):
        prompts.append(messages[-1]["content"])
        db.update_fact(UID, edited, "桥边的新地址")
        db.update_fact_pinned(UID, pinned, True)
        return json.dumps({"wrong_ids": [edited, pinned, str(unchanged)]})

    monkeypatch.setattr(memory_correction, "chat", decide)
    with patch.object(lifecycle, "_delete_vectors") as vectors:
        deleted = await memory_correction.arbitrate_and_forget(UID, "你记错了")
    assert len(prompts) == 1
    assert all(t in prompts[0] for t in ("山间旧车站", "草莓三明治", "雨天跑步"))
    assert all(t not in prompts[0] for t in ("白色风筝", "黄色森林", "星期天航班", "明天吃面"))
    assert deleted == [unchanged]
    vectors.assert_called_once_with(UID, [unchanged])
    assert memory_repo.get_fact(UID, edited)["content"] == "桥边的新地址"
    assert memory_repo.get_fact(UID, pinned)["pinned"]
    assert memory_repo.get_fact(UID, unchanged) is None


async def test_arbiter_does_not_coerce_boolean_or_fractional_ids(monkeypatch):
    fid = seed("天文馆门票")

    async def decide(*args, **kwargs):
        return json.dumps({"wrong_ids": [True, fid + 0.5, str(fid) + ".0"]})

    monkeypatch.setattr(memory_correction, "chat", decide)
    assert await memory_correction.arbitrate_and_forget(UID, "不是那样的") == []
    assert memory_repo.fact_exists(UID, fid)


@pytest.mark.parametrize("change", ["pin", "extend", "rewrite", "promote"])
def test_change_after_expiry_scan_preserves_target_and_still_cleans_control(monkeypatch, change):
    now = datetime(2026, 11, 1, 10, 30)
    past = (now - timedelta(days=3)).isoformat()
    if change == "promote":
        fid = seed("今天临时改行程")
        salience.observe_fact(UID, fid, [], now=now - timedelta(days=3), new_fact=True)
        assert fid in salience.policy_expired_ids(UID, now=now)
    else:
        fid = seed("雨伞放在门口", expires_at=past)
    control = seed("包裹已经签收", expires_at=past)
    delete = lifecycle.delete_fact_everywhere
    seen = []

    def interleave(uid, target, **kwargs):
        seen.append(target)
        if target == fid:
            if change == "pin":
                assert db.update_fact_pinned(uid, fid, True)
            elif change == "rewrite":
                assert db.update_fact(uid, fid, "已经改成别的内容")
            elif change == "promote":
                with gateway.transaction() as conn:
                    conn.execute("UPDATE memory_policy SET tier='long' WHERE fact_id=?", (fid,))
            else:
                with gateway.transaction() as conn:
                    conn.execute("UPDATE facts SET expires_at=? WHERE id=?",
                                 ((now + timedelta(days=1)).isoformat(), fid))
        return delete(uid, target, **kwargs)

    monkeypatch.setattr(lifecycle, "delete_fact_everywhere", interleave)
    with patch.object(lifecycle, "_delete_vectors") as vectors:
        assert fact_decay.decay_expired_facts(UID, now=now) == [control]
    assert seen == [fid, control] and memory_repo.fact_exists(UID, fid)
    vectors.assert_called_once_with(UID, [control])


async def test_fact_list_version_protects_api_rewrite_and_delete(monkeypatch):
    from backend.api import memory_facts as api

    monkeypatch.setattr(api, "_current_user_id", lambda: UID)
    fid = seed("城南咖啡店")
    version = (await api.api_list_facts(50))["facts"][0]["version"]
    assert version == salience.lifecycle_for_facts(UID, [fid])[fid]["version"]
    with patch.object(lifecycle, "_delete_vectors"), patch.object(lifecycle, "_index_vector"):
        assert (await api.api_update_fact(fid, "城北书店", version))["ok"]
    with patch.object(lifecycle, "_delete_vectors") as vectors, \
            patch.object(lifecycle, "_record_correction_event") as correction, \
            patch.object(lifecycle.event_bus, "publish") as publish:
        assert (await api.api_delete_fact(fid, version)).status_code == 409
        assert (await api.api_update_fact(fid, "旧窗口", version)).status_code == 409
        assert not lifecycle.delete_fact_everywhere("guard-b", fid, expected_version=version)
        vectors.assert_not_called()
        correction.assert_not_called()
        publish.assert_not_called()
    fresh = (await api.api_list_facts(50))["facts"][0]
    assert fresh["content"] == "城北书店" and fresh["version"] != version
    with patch.object(lifecycle, "_delete_vectors"):
        assert (await api.api_delete_fact(fid, fresh["version"]))["ok"]
    assert (await api.api_delete_fact(fid, fresh["version"])).status_code == 404


@pytest.mark.parametrize("action", ["delete", "update"])
def test_write_transaction_already_held_at_version_read(monkeypatch, isolated_data_dir, action):
    fid = seed("蓝色雨衣")
    version = salience.fact_version(memory_repo.get_fact(UID, fid))
    actual = memory_repo.get_fact
    locks = []

    def observe(*args, **kwargs):
        row = actual(*args, **kwargs)
        # 独立连接试图插入读、写之间，必须在读取版本前就已排除。
        other = sqlite3.connect(isolated_data_dir / "bot.db", timeout=0)
        try:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                other.execute("BEGIN IMMEDIATE")
            locks.append(True)
        finally:
            other.close()
        return row

    monkeypatch.setattr(memory_repo, "get_fact", observe)
    with patch.object(lifecycle, "_delete_vectors") as vectors, \
            patch.object(lifecycle, "_index_vector"):
        if action == "delete":
            assert lifecycle.delete_fact_everywhere(UID, fid, expected_version=version)
        else:
            assert lifecycle.update_fact_everywhere(UID, fid, "黄色鞋带", expected_version=version)
    assert locks and not gateway.conn.in_transaction
    vectors.assert_called_once_with(UID, [fid])
