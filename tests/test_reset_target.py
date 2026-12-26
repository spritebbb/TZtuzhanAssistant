"""F01：重置目标一旦确认，切换和重复请求都不能改变它。"""
import asyncio

import pytest


@pytest.mark.parametrize("reset_default", [True, False])
async def test_reset_pins_persona_even_if_active_card_changes(monkeypatch, reset_default):
    from backend.api import personas, user_reset
    from backend.core import persona_profiles as profiles, reset
    from backend.core.userdb import db
    from backend.session import store

    target = profiles.active_id()
    other = profiles.import_card("Birch.md", b"# Birch\nSynthetic test card for reset.\n")["id"]
    if not reset_default:
        target, other = other, target
    for pid in (other, target):
        profiles.activate(pid)
        db.add_fact(profiles.active_user_id(), pid)
        await store.append_messages("current", [{"role": "user", "content": pid}])

    clear = store.clear_current
    conflicts = []

    async def interleave(**kwargs):
        # 先走实际接口，再模拟绕过路由的直接切换，分别验证两层保护。
        conflicts.append((await personas.api_personas_activate(other)).status_code)
        conflicts.append((await user_reset.api_user_reset()).status_code)
        profiles.activate(other)
        return await clear(**kwargs)

    monkeypatch.setattr(store, "clear_current", interleave)
    stats = await reset.reset_everything()
    assert stats["ok"] and stats["session_msgs"] == 1
    assert conflicts == [409, 409]
    assert profiles.active_id() == other
    assert [r["content"] for r in await store.get_messages("current")] == [other]
    assert [r["content"] for r in db.list_facts(profiles.active_user_id())] == [other]
    profiles.activate(target)
    assert await store.get_messages("current") == []
    assert not db.list_facts(profiles.active_user_id())


async def test_stale_reset_waiting_for_writer_cannot_follow_switch(monkeypatch):
    from backend.api.user_reset import api_user_reset
    from backend.core import persona_profiles as profiles, reset
    from backend.core.userdb import db

    monkeypatch.setattr(reset, "_reset_lock", asyncio.Lock())
    other = profiles.import_card("Birch.md", b"# Birch\nSynthetic test card for reset.\n")["id"]
    async with reset.user_write_guard(reset.reset_epoch()):
        waiting = asyncio.create_task(api_user_reset())
        await asyncio.sleep(0)
        assert not waiting.done()
        profiles.activate(other)
        db.add_fact(profiles.active_user_id(), "keep")
    assert (await waiting).status_code == 409
    assert db.list_facts(profiles.active_user_id())[0]["content"] == "keep"
