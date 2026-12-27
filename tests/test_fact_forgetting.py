"""P0.1 F04. All data is synthetic, including other personas and assistant echoes."""
import asyncio
import json
from datetime import date
from unittest.mock import AsyncMock, patch

import pytest

from backend.core import daily_facts, fact_lifecycle, fact_sources, llm, pipeline, profile
from backend.core import relationship_events as events
from backend.core import relationship_export as bundles
from backend.core.memory import compress, date_memory, long_term, realtime_facts, short_term
from backend.core.memory import vector_store as vectors
from backend.core.userdb import db, kv_get, kv_set

VALUE = "岚杏Q47奶茶"
MESSAGE = "我很爱喝" + VALUE
FACT = "用户最爱喝的饮品是" + VALUE
OTHER = "另一个对照是杉木M83咖啡杯"


def rows(uid, table, col="content"):
    return [r[0] for r in db.conn.execute(f"SELECT {col} FROM {table} WHERE user_id=?", (uid,))]


def seed(uid, message=MESSAGE, fact=FACT):
    db.ensure_user(uid)
    db.set_first_chat_done(uid)
    db.add_message(uid, "user", OTHER)
    db.add_long_memory(uid, OTHER)
    mid = db.add_message(uid, "user", message)
    fid = db.add_fact(uid, fact, source_message_ids=json.dumps([mid]))
    assert fid
    return mid, fid


def forget(uid, fid):
    assert fact_lifecycle.delete_fact_everywhere(uid, fid)
    assert fid not in rows(uid, "facts", "id")


def restore(uid):
    pack = bundles.export_bundle(uid)
    assert VALUE not in str(pack["data"])
    target = uid + "-restore"
    check = bundles.preview_restore(pack, target)
    assert check["ok"], check["errors"]
    with patch.object(bundles, "_schedule_vector_rebuild"):
        assert bundles.restore_bundle(pack, target)["ok"]
    assert VALUE not in str(bundles.export_bundle(target)["data"])


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["missing", "exact", "invalid", "legacy"])
async def test_daily_cannot_relearn_from_deleted_turn(shape):
    uid = "daily-a"
    db.ensure_user(uid)
    db.ensure_user("daily-b")
    db.add_fact("daily-b", FACT)
    db.add_message(uid, "user", OTHER)
    mid = db.add_message(uid, "user", MESSAGE)
    reply = db.add_message(uid, "assistant", "收到")
    db.add_long_memory(uid, "用户说：" + MESSAGE)
    seen = []

    async def propose(messages, **kwargs):
        body = messages[-1]["content"].split("对话记录：")[-1]
        seen.append(body)
        if MESSAGE not in body:
            return "{}"
        item = {"content": FACT}
        if shape == "exact":
            item["source_message_ids"] = [mid]
        elif shape == "invalid":
            item["source_message_ids"] = [reply, 99999, True]
        return json.dumps({"facts": [FACT if shape == "legacy" else item]})

    with patch.object(date_memory, "extract_from_transcript", AsyncMock(return_value=[])), \
         patch("backend.core.vector_store.index", return_value=True):
        await daily_facts.extract_facts(uid, date.today(), chat_fn=propose)
        fact = db.list_facts(uid, 10)[0]
        assert json.loads(fact["source_message_ids"]) == [mid]
        forget(uid, fact["id"])
        db.close()
        await daily_facts.extract_facts(uid, date.today(), chat_fn=propose)
        assert len(seen) == 2 and OTHER in seen[-1] and MESSAGE not in seen[-1]
        assert not db.list_facts(uid, 10)
        assert db.list_facts("daily-b", 10)[0]["content"] == FACT
        restore(uid)
        # Explicitly telling the assistant again must still work.
        db.add_message(uid, "user", MESSAGE)
        await daily_facts.extract_facts(uid, date.today(), chat_fn=propose)
        assert db.list_facts(uid, 10)[0]["content"] == FACT


def test_legacy_window_and_short_values_are_not_global_delete_keys():
    uid = "legacy"
    db.ensure_user(uid)
    ids = [db.add_message(uid, "user", msg) for msg in (OTHER, MESSAGE, "另一种茶")]
    db.add_long_memory(uid, "用户说：" + MESSAGE)
    fid = db.add_fact(uid, FACT, source_message_ids=json.dumps(ids))
    forget(uid, fid)
    assert rows(uid, "messages") == [OTHER, "另一种茶"]
    assert not rows(uid, "long_memory")

    mid, fid = seed(uid, "我最喜欢岚杏茶", "岚杏茶")
    db.add_message(uid, "assistant", "你喜欢的饮品是岚杏茶")
    db.add_long_memory(uid, "用户说：我最喜欢岚杏茶")
    db.add_long_memory(uid, "合成助手说：你喜欢的饮品是岚杏茶")
    independent = "上周帮别人买了一盒岚杏茶"
    db.add_message(uid, "user", independent)
    db.add_long_memory(uid, independent)
    forget(uid, fid)
    assert mid not in rows(uid, "messages", "id")
    for table in ("messages", "long_memory"):
        assert [r for r in rows(uid, table) if "岚杏茶" in r] == [independent]


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["existing", "pending", "edit", "explicit"])
async def test_automatic_profile_does_not_reenter_the_prompt(scenario):
    uid = "profile-a"
    mid, fid = seed(uid)
    entered, release = asyncio.Event(), asyncio.Event()

    async def derive(messages, **kwargs):
        assert MESSAGE in str(messages)
        entered.set()
        await release.wait()
        item = "用户喜欢" + VALUE
        if scenario == "explicit":
            item = {"content": "用户每周会去一家特别的饮品店", "source_message_ids": [mid]}
        return json.dumps({"likes": [item]})

    with patch.object(llm, "chat", derive):
        task = asyncio.create_task(profile.extract_profile(uid, date.today()))
        await asyncio.wait_for(entered.wait(), 3)
        if scenario == "pending":
            forget(uid, fid)
        release.set()
        result = await asyncio.wait_for(task, 3)
    if scenario == "pending":
        assert not result and not db.get_last_profile_msg_id(uid)
    else:
        assert result and db.get_profile(uid)
        if scenario == "edit":
            assert fact_lifecycle.update_fact_everywhere(uid, fid, "用户现在爱喝矿泉水")
            assert db.list_facts(uid, 10)[0]["content"] == "用户现在爱喝矿泉水"
            assert VALUE not in str(events.active_events(uid))
        else:
            forget(uid, fid)
    db.close()
    assert not db.get_profile(uid, include_archived=True)
    assert OTHER in str(short_term.short_term_messages(uid))
    restore(uid)
    seen = []

    async def answer(messages, **kwargs):
        seen.append(str(messages))
        return "【思考】测试\n【回复】可以。"

    with patch.object(pipeline, "chat", answer):
        await pipeline.process(uid, "请根据我的兴趣爱好安排周末活动，说明理由", mock=True)
    assert seen and VALUE not in str(seen)


@pytest.mark.asyncio
async def test_manual_records_survive_but_same_source_auto_date_is_withdrawn():
    uid = "calendar"
    mid, fid = seed(uid, "今天是" + VALUE + "纪念日", VALUE)
    assert db.add_profile(uid, "likes", "用户喜欢" + VALUE, "manual")
    stamp = date.today().strftime("%m-%d")
    manual = "家人和" + VALUE + "的故事"
    assert date_memory.save_important_date(uid, stamp, manual)
    day = dict(date=stamp, label=VALUE + "纪念日", kind="anniversary")
    response = json.dumps({"dates": [day, dict(day, label=manual)]})
    with patch.object(date_memory, "chat", AsyncMock(return_value=response)):
        assert len(await date_memory.extract_from_message(uid, "今天是" + VALUE + "纪念日")) == 1
    did = max(rows(uid, "important_dates", "id"))
    events.refresh_important_date(uid, dict(day, id=did), date.today())
    forget(uid, fid)
    assert rows(uid, "important_dates", "label") == [manual]
    assert db.get_profile(uid)[0]["source"] == "manual"
    assert VALUE not in str(events.active_events(uid))


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["daily", "realtime", "compressed", "date"])
async def test_delayed_model_response_is_discarded(kind):
    uid = "late"
    mid, fid = seed(uid)
    called = []

    async def delayed(*args, **kwargs):
        called.append(True)
        forget(uid, fid)
        return json.dumps({"facts": ["旧值" + VALUE], "关键事实": FACT,
                           "dates": [{"date": "03-04", "label": VALUE}]})

    if kind == "daily":
        await daily_facts.extract_facts(uid, date.today(), chat_fn=delayed)
    elif kind == "realtime":
        with patch.object(realtime_facts, "chat", delayed):
            await realtime_facts.capture_realtime_facts(uid, "我喜欢" + VALUE)
    elif kind == "compressed":
        for i in range(compress.COMPACT_TOTAL_TRIGGER + 5):
            db.add_message(uid, "user", "无关片段" + str(i))
        with patch.object(compress, "chat", delayed):
            assert await compress.compact_context(uid) is None
    else:
        with patch.object(date_memory, "chat", delayed):
            assert not await date_memory.extract_from_transcript(uid, MESSAGE)
    assert called == [True]
    assert not rows(uid, "important_dates", "id")
    assert not db.list_facts(uid, 10)
    assert not compress.load_compact_summary(uid) and not kv_get(uid, "compact_cursor")


@pytest.mark.asyncio
async def test_delete_after_retrieval_before_model():
    from backend.orchestration import context_assembler
    uid = "racing"
    _, fid = seed(uid)
    db.add_long_memory(uid, FACT)
    real = context_assembler.gather_all
    captures, prompts = [], []

    async def between(*args, **kwargs):
        result = await real(*args, **kwargs)
        captures.append(VALUE in str(result[0]))
        if len(captures) == 1:
            forget(uid, fid)
        return result

    async def answer(messages, **kwargs):
        prompts.append(str(messages))
        return "【思考】好\n【回复】好"

    with patch.object(context_assembler, "gather_all", between), patch.object(pipeline, "chat", answer):
        await pipeline.process(uid, "奶茶", mock=True)
    assert captures == [True, False]
    assert len(prompts) == 1 and VALUE not in prompts[0]


@pytest.mark.asyncio
async def test_late_reply_does_not_repopulate_history():
    uid = "late-answer"
    _, fid = seed(uid)

    async def reply(*args, **kwargs):
        forget(uid, fid)
        return "【思考】好\n【回复】" + VALUE

    with patch.object(pipeline, "chat", reply):
        answer = await pipeline.process(uid, "请推荐饮品", mock=True)
    assert VALUE not in answer
    assert VALUE not in str(rows(uid, "long_memory") + rows(uid, "messages"))


def test_revoke_summary_stale_export_and_correction_audit():
    uid = "bundle"
    _, fid = seed(uid)
    assert compress.save_compact_summary(uid, FACT)
    kv_set(uid, "compact_cursor", "7")
    before = bundles.export_bundle(uid)
    assert fact_lifecycle.update_fact_everywhere(uid, fid, "新的独立偏好")
    assert not bundles.preview_restore(before, "new")["ok"]
    assert not kv_get(uid, "compact_summary") and not kv_get(uid, "compact_cursor")
    forget(uid, fid)
    assert VALUE not in str(rows(uid, "relationship_events", "payload_json"))
    restore(uid)


def test_transaction_failure_keeps_original_epoch_and_source():
    uid = "rollback"
    mid, fid = seed(uid)
    stamp = fact_sources.epoch(uid)
    with patch.object(fact_lifecycle, "delete_fact_cascade", side_effect=RuntimeError("test")):
        with pytest.raises(RuntimeError):
            fact_lifecycle.delete_fact_everywhere(uid, fid)
    assert stamp == fact_sources.epoch(uid)
    assert fid in rows(uid, "facts", "id") and mid in rows(uid, "messages", "id")


@pytest.mark.asyncio
async def test_stale_vector_text_is_never_authoritative():
    uid = "stale"
    _, fid = seed(uid)
    lid = db.add_long_memory(uid, FACT)
    assert fact_lifecycle.update_fact_everywhere(uid, fid, "喜欢牛奶")
    def stale(user, query, n, kind):
        return [vectors.SearchHit(fid if kind == "facts" else lid, .1, FACT)]
    with patch.object(long_term.config, "memory_v2", True), patch.object(vectors, "search", stale):
        for query in ("饮品", "你还记得以前的饮品吗"):
            assert VALUE not in str(await long_term.recall(uid, query, mock=True))
            assert VALUE not in str(await long_term.recall_facts(uid, query, mock=True))

@pytest.mark.asyncio
async def test_full_restore_rebinds_origins_only_inside_target():
    uid, target = "primary", "fresh"
    db.ensure_user(uid)
    db.set_first_chat_done(uid)
    reply = "合成回复，不含目标词"
    with patch.object(pipeline, "chat", AsyncMock(return_value="【思考】好\\n【回复】" + reply)):
        await pipeline.process(uid, MESSAGE, mock=True)
    mid = db.conn.execute("select id from messages where user_id=? and role='user'", (uid,)).fetchone()[0]
    db.add_fact(uid, FACT, source_message_ids=json.dumps([mid]))
    answer = json.dumps({"likes": [{"content": "用户喜欢特别饮品", "source_message_ids": [mid]}]})
    with patch.object(llm, "chat", AsyncMock(return_value=answer)):
        assert await profile.extract_profile(uid, date.today())
    pack = bundles.export_bundle(uid)
    assert {x[0] for x in pack["fact_links"]} == {"turn", "profile"}
    with patch.object(bundles, "_schedule_vector_rebuild"):
        assert bundles.restore_bundle(pack, target)["ok"]
    fact = db.list_facts(target, 10)[0]
    [mapped] = json.loads(fact["source_message_ids"])
    assert mapped != mid and mapped in rows(target, "messages", "id")
    forget(target, fact["id"])
    for table in ("messages", "long_memory", "facts", "user_profile"):
        assert not rows(target, table), table
        assert rows(uid, table), table


def test_repeated_old_sources_do_not_keep_copies_or_erase_other_owners():
    uid = "repeat-legacy"
    db.ensure_user(uid)
    mids = [db.add_message(uid, "user", msg) for msg in (MESSAGE, OTHER, MESSAGE)]
    db.add_long_memory(uid, "用户说：" + MESSAGE)
    manual = db.add_long_memory(uid, MESSAGE, pinned=True)
    fid = db.add_fact(uid, FACT, source_message_ids=json.dumps(mids))
    forget(uid, fid)
    assert rows(uid, "messages") == [OTHER]
    assert rows(uid, "long_memory", "id") == [manual]


@pytest.mark.asyncio
async def test_unknown_legacy_window_cannot_silently_regenerate_unsupported_facts():
    uid = "no-attribution"
    db.ensure_user(uid)
    phrase = "用户偏爱口味清淡的食物"
    mids = [db.add_message(uid, "user", msg) for msg in ("外卖我都会备注少放油盐", OTHER)]
    fid = db.add_fact(uid, phrase, source_message_ids=json.dumps(mids))
    forget(uid, fid)
    # No confident match. Do not erase the entire conversation or trust unattributed replays.
    assert rows(uid, "messages") == ["外卖我都会备注少放油盐", OTHER]
    result = json.dumps({"facts": [phrase, {"content": "用户有一个咖啡杯",
                                           "source_message_ids": [mids[1]]}]})
    with patch.object(date_memory, "extract_from_transcript", AsyncMock(return_value=[])), \
         patch("backend.core.vector_store.index", return_value=True):
        await daily_facts.extract_facts(uid, date.today(), chat_fn=AsyncMock(return_value=result))
    assert rows(uid, "facts") == ["用户有一个咖啡杯"]


@pytest.mark.asyncio
async def test_realtime_records_the_actual_turn_and_not_later_background_work():
    uid = "realtime"
    db.ensure_user(uid)
    mid = db.add_message(uid, "user", "我喜欢" + VALUE)
    stamp = fact_sources.epoch(uid)
    proposal = AsyncMock(return_value=json.dumps({"facts": [FACT]}))
    with patch.object(realtime_facts, "chat", proposal):
        [fid] = await realtime_facts.capture_realtime_facts(
            uid, "我喜欢" + VALUE, message_id=mid, expected_epoch=stamp)
        assert json.loads(db.list_facts(uid, 10)[0]["source_message_ids"]) == [mid]
        forget(uid, fid)
        assert not await realtime_facts.capture_realtime_facts(
            uid, "我喜欢" + VALUE, message_id=mid, expected_epoch=stamp)
    assert proposal.await_count == 1
    assert not rows(uid, "messages") and not rows(uid, "facts")


def test_invalid_origin_metadata_is_rejected_on_preview():
    uid = "invalid-origins"
    seed(uid)
    pack = bundles.export_bundle(uid)
    pack["fact_links"] = [["turn", 1, [True, 2]]]
    assert not bundles.preview_restore(pack, "empty")["ok"]


@pytest.mark.asyncio
async def test_original_unlinked_archive_is_not_a_source_for_rebuild():
    from backend.core import persona_profiles, turn_prompt
    from backend.core.memory import embedding, migration
    from backend.session import store

    persona_profiles.ensure_library()
    uid = persona_profiles.active_user_id()
    db.ensure_user(uid)
    db.ensure_user("separate")
    store.init()
    assert await store.append_messages("current", [{"role": "user", "content": FACT}])
    await store.archive_current()
    fid = db.add_fact(uid, FACT)
    db.add_message(uid, "user", FACT)
    db.add_long_memory(uid, FACT)
    db.add_long_memory(uid, OTHER)
    db.add_fact("separate", FACT)
    assert compress.save_compact_summary(uid, "提炼摘要" + FACT)
    forget(uid, fid)
    db.close()

    assert await store.search_archives(VALUE)  # 独立存档仍能由本人查阅
    assert VALUE not in str(short_term.short_term_messages(uid))
    assert not compress.load_compact_summary(uid)
    prompt = []
    await turn_prompt.inject_memory_block(
        prompt, uid, compact_summary=None,
        remembered=await long_term.recall(uid, VALUE, mock=True),
        facts=await long_term.recall_facts(uid, VALUE, mock=True),
    )
    assert VALUE not in str(prompt)
    restore(uid)
    inputs = []

    def capture(owner, partition, record, text, **kwargs):
        inputs.append((owner, partition, text))
        return True

    with patch.object(vectors, "enabled", return_value=True), \
         patch.object(embedding, "is_loaded", return_value=True), \
         patch.object(vectors, "add", capture):
        assert not migration.migrate()["skipped"]
    for owner in (uid, uid + "-restore"):
        assert (owner, "lm", OTHER) in inputs
        assert not any(who == owner and VALUE in body for who, _, body in inputs)
    assert ("separate", "facts", FACT) in inputs


@pytest.mark.asyncio
async def test_stream_does_not_forward_chunks_arriving_after_deletion():
    from backend.orchestration.generation_runner import GenerationRunner
    from backend.orchestration.turn_preprocessor import TurnContext

    uid = "stream-deletion"
    _, fid = seed(uid)
    sent = []

    async def stream(*args, **kwargs):
        yield "第一段"
        forget(uid, fid)
        yield "不应发送" + VALUE

    async def receive(piece):
        sent.append(piece)

    turn = TurnContext(user_id=uid, text="推荐饮品", memory_epoch=fact_sources.epoch(uid),
                       stream_cb=receive, messages=[{"role": "user", "content": "推荐饮品"}])
    with patch.object(pipeline, "chat_stream", stream), pytest.raises(fact_sources.WithdrawnContext):
        await GenerationRunner().run(turn)
    assert sent == ["第一段"]
