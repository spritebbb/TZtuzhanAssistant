"""A single session row drives model history and input effects once."""
from unittest.mock import AsyncMock, Mock

import pytest

from backend.core import fact_sources, persona_profiles as profiles, sleep_gate
from backend.core.memory import realtime_facts
from backend.core.session_turns import request_source
from backend.core.userdb import db
from backend.orchestration import turn_preprocessor as pre
from backend.orchestration.post_turn_committer import PostTurnCommitter
from backend.session import store


@pytest.fixture
def setup_turns(isolated_data_dir, monkeypatch):
    uid = profiles.active_user_id()
    db.ensure_user(uid)
    monkeypatch.setattr(pre, "_spawn_memory_task", lambda coro: coro.close())
    monkeypatch.setattr(sleep_gate, "before_user_message", lambda *args, **kw: "active")
    effects = AsyncMock(return_value=None)
    monkeypatch.setattr(pre, "run_turn_effects", effects)
    monkeypatch.setattr(pre.affection, "on_message", AsyncMock())
    monkeypatch.setattr(fact_sources, "purge_vectors", Mock())
    return uid, effects


async def prepare(uid, text):
    turn = await pre.TurnPreProcessor().prepare(uid, text, mock=True)
    turn.gathered = {"context_selection": None}
    return turn


@pytest.mark.asyncio
async def test_retry_and_regenerate_are_one_turn(setup_turns, monkeypatch):
    uid, effects = setup_turns
    text = "synthetic duplicate"
    await store.append_messages("current", [{"role": "user", "content": text}])
    turn = await prepare(uid, text)
    retry = await prepare(uid, text)
    assert retry.turn_id == turn.turn_id > 0
    assert effects.await_count == pre.affection.on_message.await_count == 1
    commit = PostTurnCommitter()
    monkeypatch.setattr(pre.hooks, "publish", Mock())
    retry.reply = "first answer"
    assert await commit._persist_and_settle(retry) == retry.reply
    await store.append_messages("current", [{"role": "bot", "content": retry.reply}])
    assert await store.truncate_session("current", 1) == 1
    db.close()
    assert retry.reply not in str(db.recent_messages(uid, 20))
    replacement = await prepare(uid, text)
    assert replacement.turn_id == retry.turn_id
    replacement.reply = "replacement"
    assert await commit._persist_and_settle(replacement) == replacement.reply
    assert pre.hooks.publish.call_count == 1
    assert effects.await_count == pre.affection.on_message.await_count == 1
    assert len(db.recent_messages(uid, 20)) == 2
    assert db.conn.execute("SELECT count(*) FROM long_memory WHERE user_id=?", (uid,)).fetchone()[0] == 2
    await store.append_messages("current", [
        {"role": "bot", "content": replacement.reply}, {"role": "user", "content": text},
    ])
    independent = await prepare(uid, text)
    assert independent.turn_id != turn.turn_id
    assert effects.await_count == pre.affection.on_message.await_count == 2
    await store.truncate_session("current", 0)
    db.close()
    assert not db.recent_messages(uid, 20)
    assert not db.conn.execute("SELECT 1 FROM long_memory WHERE user_id=?", (uid,)).fetchone()
    independent.reply = "too late"
    with pytest.raises(fact_sources.WithdrawnContext):
        await commit._persist_and_settle(independent)


@pytest.mark.asyncio
async def test_concurrent_identical_sources_are_distinct(setup_turns):
    uid, effects = setup_turns
    text = "test duplicate"
    await store.append_messages("current", [
        {"role": "user", "content": text, "ts": stamp} for stamp in (1.0, 2.0)
    ])
    ids = []
    for stamp in (1.0, 2.0, 1.0):
        token = request_source.set((uid, profiles.session_storage_id("current"), stamp))
        try:
            ids.append((await prepare(uid, text)).turn_id)
        finally:
            request_source.reset(token)
    assert ids[0] == ids[2] != ids[1]
    assert effects.await_count == 2
    await store.truncate_session("current", 1)
    assert len(db.recent_messages(uid, 10)) == 1


@pytest.mark.asyncio
async def test_expired_values_never_enter_extractor(setup_turns, monkeypatch):
    uid, _ = setup_turns
    fid = db.add_fact(uid, "expired-only")
    assert db.add_fact(uid, "active-piano", confidence=0.95)
    db.conn.execute("UPDATE facts SET expires_at='2000-01-01T00:00:00' WHERE id=?", (fid,))
    db.conn.commit()
    model = AsyncMock(return_value="{}")
    monkeypatch.setattr(realtime_facts, "chat", model)
    await realtime_facts.capture_realtime_facts(uid, "我喜欢吃橘子")
    assert model.await_count == 1
    assert "expired-only" not in str(model.call_args)
    assert "active-piano" in str(model.call_args)
