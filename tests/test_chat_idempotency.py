"""P0.2. Exercise the actual HTTP boundary against a synthetic isolated account."""
import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from backend.app import app
from backend.api import chat
from backend.core import fact_sources, persona_profiles
from backend.core.config import config
from backend.core.userdb import db, kv_set
from backend.orchestration import turn_preprocessor as pre
from backend.orchestration.generation_runner import GenerationResult, GenerationRunner

HEADERS = {"Origin": "http://127.0.0.1:8801", "Sec-Fetch-Site": "same-origin"}
TEXT = "隔离样本甲"
client = TestClient(app)


@pytest.fixture
def runs(isolated_data_dir, monkeypatch):
    monkeypatch.setattr(config, "search_enabled", False)
    monkeypatch.setattr(pre.affection, "on_message", AsyncMock())
    monkeypatch.setattr(pre, "run_turn_effects", AsyncMock(return_value=None))
    monkeypatch.setattr(fact_sources, "purge_vectors", Mock())
    calls = []

    async def generate(self, turn):
        calls.append((turn.turn_id, list(turn.conversation)))
        turn.reply = f"synthetic answer {len(calls)}"
        await turn.stream_cb(turn.reply)
        return GenerationResult(reply=turn.reply)

    monkeypatch.setattr(GenerationRunner, "run", generate)
    return calls


def send(key, text=TEXT, *, target=None, ephemeral=False):
    form = {"request_id": key, "mock": "true", "text": text}
    if target is not None:
        form.update(regenerate="true", replace_reply_id=str(target), text="")
    if ephemeral:
        form["ephemeral"] = "true"
    return client.post("/api/chat", data=form, headers=HEADERS)


def terminal(response):
    assert response.status_code == 200, response.text
    return json.loads([line[6:] for line in response.text.splitlines() if line.startswith("data: ")][-1])


def snapshot():
    db.close()  # Both stores must return the same result on a fresh connection.
    uid = persona_profiles.active_user_id()
    rows = client.get("/api/sessions/current", headers=HEADERS).json()
    model = [dict(r) for r in db.recent_messages(uid, 50)]
    copies = [tuple(r) for r in db.conn.execute(
        "SELECT id,content FROM long_memory WHERE user_id=? ORDER BY id", (uid,))]
    links = [tuple(r) for r in db.conn.execute(
        "SELECT key,value FROM kv_store WHERE user_id=? AND "
        "(key LIKE 'facts:origin:turn:%' OR key LIKE 'session:turn:%') ORDER BY key", (uid,))]
    return rows, model, copies, links


def test_replay_after_reopen_conflict_and_intentional_repeat(runs):
    first = terminal(send("original"))
    before = snapshot()
    assert terminal(send("original")) == first
    assert send("original", "另一个输入").status_code == 409
    assert send("original", target=first["reply_id"]).status_code == 409
    assert snapshot() == before and len(runs) == 1
    assert len(before[0]) == len(before[1]) == len(before[2]) == 2
    assert terminal(send("intentional"))["reply_id"] != first["reply_id"]
    assert runs[0][0] != runs[1][0] and len(snapshot()[0]) == 4
    assert pre.affection.on_message.await_count == pre.run_turn_effects.await_count == 2


def test_replacement_replay_throttle_and_stale_target(runs):
    first = terminal(send("initial"))
    old_id = first["reply_id"]
    assert snapshot()[0][-1]["id"] == old_id
    replacement = terminal(send("regen", target=old_id))
    assert replacement["done"] == "synthetic answer 2"
    assert replacement["reply_id"] != old_id
    assert runs[0][0] == runs[1][0]
    assert first["done"] not in str(runs[1][1])
    after = snapshot()
    assert [r["role"] for r in after[0]] == ["user", "bot"]
    assert len(after[1]) == len(after[2]) == len(after[3]) == 2
    assert replacement["done"] in str(after[1]) and first["done"] not in str(after)
    assert terminal(send("regen", target=old_id)) == replacement
    assert send("initial").status_code == 409
    assert send("stale", target=old_id).status_code == 409
    assert send("fast", target=replacement["reply_id"]).status_code == 429
    assert snapshot() == after and len(runs) == 2
    kv_set(persona_profiles.active_user_id(), "chat:regen_last_at", "1")
    third = terminal(send("later", target=replacement["reply_id"]))
    assert third["done"] == "synthetic answer 3"
    assert len(snapshot()[0]) == 2
    assert pre.affection.on_message.await_count == pre.run_turn_effects.await_count == 1


@pytest.mark.parametrize("where", ["generation", "model_write", "timeout", "cancel"])
def test_unsuccessful_replacement_preserves_old_answer(runs, monkeypatch, where):
    previous = terminal(send("original"))
    before = snapshot()
    if where == "model_write":
        monkeypatch.setattr(db, "add_long_memory", Mock(side_effect=RuntimeError("synthetic failure")))
    else:
        async def fail(self, turn):
            await turn.stream_cb("synthetic partial")
            if where == "timeout":
                raise asyncio.TimeoutError
            if where == "cancel":
                raise asyncio.CancelledError
            raise RuntimeError("synthetic failure")
        monkeypatch.setattr(GenerationRunner, "run", fail)
    assert "error" in terminal(send("retry", target=previous["reply_id"]))
    assert snapshot() == before
    assert terminal(send("original")) == previous
    assert send("retry", target=previous["reply_id"]).status_code == 409


def test_regenerated_wording_does_not_reissue_input_hooks_or_tool_actions(runs, monkeypatch):
    from backend.orchestration import context_assembler as assembler, hooks
    from backend.plugins import context as plugins

    transformed = "合成输入经插件处理"
    rewrite = Mock(return_value=transformed)
    events = Mock()
    monkeypatch.setattr(plugins, "apply_user_message", rewrite)
    monkeypatch.setattr(hooks, "publish", events)
    first = terminal(send("one-action"))
    # Make an accidental second tool pass observable even when the LLM is mocked.
    tools = Mock(return_value=True)
    draw = AsyncMock()
    monkeypatch.setattr(assembler, "_tool_loop_enabled", tools)
    monkeypatch.setattr(assembler.UnifiedContextAssembler, "_maybe_draw", draw)
    monkeypatch.setattr(assembler, "_needs_search", Mock(return_value=True))
    gather = AsyncMock(wraps=assembler.gather_all)
    monkeypatch.setattr(assembler, "gather_all", gather)
    second = terminal(send("replace-action", target=first["reply_id"]))
    assert "done" in second and len(runs) == 2
    assert terminal(send("replace-action", target=first["reply_id"])) == second
    assert len(runs) == 2
    assert transformed in str(snapshot()[2])
    rewrite.assert_called_once_with(TEXT)
    assert [type(call.args[0]).__name__ for call in events.call_args_list].count("TurnStarted") == 1
    assert [type(call.args[0]).__name__ for call in events.call_args_list].count("TurnCommitted") == 1
    tools.assert_not_called()
    draw.assert_not_awaited()
    assert gather.await_args.kwargs["needs_search"] is False


def test_pending_request_cannot_run_twice(runs):
    async def scenario():
        from starlette.requests import Request

        async def start():
            return await chat.api_chat(
                Request({"type": "http"}), text=TEXT, session_id="current", mock=True, image="",
                request_id="concurrent", ephemeral=False, regenerate=False, replace_reply_id=0)
        first = await start()
        # HTTP admission is complete, but the first SSE task hasn't started yet.
        duplicate = await start()
        assert duplicate.status_code == 409
        assert not runs
        assert "done" in "".join([part async for part in first.body_iterator])

    asyncio.run(scenario())
    assert len(runs) == 1 and len(snapshot()[0]) == 2


def test_timeout_is_replayed_as_failure_then_explicit_regeneration_accepts_once(runs, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(GenerationRunner, "run", AsyncMock(side_effect=asyncio.TimeoutError))
        failed = terminal(send("timeout"))
    assert "error" in failed and failed["reply_id"] > 0
    assert terminal(send("timeout")) == failed
    assert not runs
    accepted = terminal(send("recover", target=failed["reply_id"]))
    assert "done" in accepted and len(runs) == 1
    rows, model, copies, _ = snapshot()
    assert [r["role"] for r in rows] == ["user", "bot"]
    assert len(model) == len(copies) == 2
    assert pre.affection.on_message.await_count == pre.run_turn_effects.await_count == 1


def test_missing_final_receipt_never_appends_an_error_over_a_saved_reply(runs, monkeypatch):
    from backend.core.chat_requests import Receipt

    monkeypatch.setattr(Receipt, "finish", Mock(side_effect=RuntimeError("synthetic receipt failure")))
    assert "error" in terminal(send("pending-write"))
    before = snapshot()
    assert len(before[0]) == 2 and before[0][-1]["content"] == "synthetic answer 1"
    assert send("pending-write").status_code == 409
    assert len(runs) == 1 and snapshot() == before


def test_partial_failure_replays_the_same_notice_and_truncation_invalidates_it(runs, monkeypatch):
    async def interrupted(self, turn):
        await turn.stream_cb("synthetic partial")
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(GenerationRunner, "run", interrupted)
    failed = terminal(send("partial"))
    before = snapshot()
    assert "error" in failed and "synthetic partial" in before[0][-1]["content"]
    assert terminal(send("partial")) == failed and snapshot() == before
    response = client.post("/api/sessions/current/truncate", json={"keep_count": 0}, headers=HEADERS)
    assert response.status_code == 200
    assert send("partial").status_code == 409
    assert not snapshot()[0]


def test_personas_do_not_share_request_keys(runs):
    first_persona = persona_profiles.active_id()
    a = terminal(send("same-key"))
    other = persona_profiles.import_card(
        "Synthetic-B.md", b"# Synthetic-B\nA second fictional persona for synthetic tests only.\n"
    )["id"]
    try:
        persona_profiles.activate(other)
        b = terminal(send("same-key", "隔离样本乙"))
        assert a["done"] != b["done"]
        assert terminal(send("same-key", "隔离样本乙")) == b
    finally:
        persona_profiles.activate(first_persona)
    assert terminal(send("same-key")) == a and len(runs) == 2


def test_invalidated_source_cannot_be_replayed(runs):
    from backend.core.fact_lifecycle import delete_fact_everywhere

    terminal(send("withdrawn"))
    uid = persona_profiles.active_user_id()
    fid = db.add_fact(uid, TEXT, source_message_ids=json.dumps([runs[0][0]]))
    assert delete_fact_everywhere(uid, fid)
    db.close()
    assert send("withdrawn").status_code == 409
    assert len(runs) == 1


def test_replay_and_throttling_with_builtin_mock(isolated_data_dir, monkeypatch):
    """Keep the regular generator and committer, with no external model or network."""
    monkeypatch.setattr(config, "search_enabled", False)
    monkeypatch.setenv("TZTUZHAN_NO_SLEEP_GATE", "1")
    first = terminal(send("A"))
    saved = snapshot()
    assert terminal(send("A")) == first and snapshot() == saved
    assert tuple(map(len, saved)) == (2, 2, 2, 2)
    other = terminal(send("B"))
    assert first["reply_id"] != other["reply_id"]
    assert tuple(map(len, snapshot())) == (4, 4, 4, 4)
    new = terminal(send("C", target=other["reply_id"]))
    after = snapshot()
    assert new["reply_id"] != other["reply_id"]
    assert tuple(map(len, after)) == (4, 4, 4, 4)
    assert terminal(send("C", target=other["reply_id"])) == new
    assert send("D", target=new["reply_id"]).status_code == 429
    assert snapshot() == after
    assert terminal(send("A")) == first  # An older reply can still be looked up by ID.


def test_ephemeral_sends_have_no_durable_receipt(runs):
    before = snapshot()
    for n in (1, 2):
        assert terminal(send("private", ephemeral=True)) == {"done": f"synthetic answer {n}"}
    assert before == snapshot()
    assert not db.conn.execute("SELECT 1 FROM kv_store WHERE key LIKE 'chat:request:%'").fetchone()
