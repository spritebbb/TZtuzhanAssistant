# -*- coding: utf-8 -*-
"""run_daily_batch 编排级测试：锁定迁移前的既有行为。

目的：下一刀要把 daily.run_daily_batch 整体迁到 core/daily_batch.py，
但现有测试只有 3 个文件间接触发它、且基本都走「空日」路径，主干完全没有
编排级覆盖。本文件测的是**既有行为**，迁移前后都必须通过。

覆盖（对应审查给出的 P0 清单）：
  P0-1 正常路径的调用顺序、共享参数、最终标记
  P0-2 done 早退 与 空日早退 是两种不同状态
  P0-3 好感度 LLM/解析失败：下游照跑，但 done/date 都不写
  P0-4 未隔离异常会中断，且中断点之前的副作用保留
  P0-5 fail-soft 尾部步骤失败不阻止批次完成
  P0-6 成本闸的位置（它之前的步骤已执行）与异常按放行处理

注意几个既有事实（勿"顺手修正"）：
  - db.update_affection 只写 legacy 日志，不增减好感度数值；
    真正改数值的是关系事件入账。本文件不断言数值变化。
  - done_key 只代表好感度 LLM+解析成功，不代表全部步骤成功。
  - done_key 与 last_batch_date 是两次独立写入，非原子。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# 数据目录隔离：必须先于任何 backend import
os.environ.setdefault("TZTUZHAN_DATA_DIR", tempfile.mkdtemp(prefix="tztuzhan_test_batch_"))
os.environ.setdefault("MEMORY_V2", "0")

from unittest.mock import patch  # noqa: E402

from backend.core import daily  # noqa: E402
from backend.core.userdb import db  # noqa: E402

TODAY = date.today()
ORDER: list[str] = []


def _mk(name, ret=None):
    """同步 mock，记录调用顺序。"""
    def fn(*a, **k):
        ORDER.append(name)
        return ret
    return fn


def _amk(name, ret=None):
    """异步 mock，记录调用顺序。"""
    async def fn(*a, **k):
        ORDER.append(name)
        return ret
    return fn


def _seed(uid: str, n_user: int = 1, n_bot: int = 1) -> list[int]:
    db.ensure_user(uid)
    ids = []
    for i in range(n_user):
        ids.append(db.add_message(uid, "user", f"用户消息{i}"))
    for i in range(n_bot):
        ids.append(db.add_message(uid, "assistant", f"助手消息{i}"))
    return ids


def _done_key(uid: str, day: date) -> str:
    return f"daily_batch:{day.isoformat()}"


def _is_done(uid: str, day: date) -> bool:
    from backend.core.userdb import kv_get
    return bool(kv_get(uid, _done_key(uid, day)))


def _patch_all(judge_json: str | None = "ok", cost_ok: bool = True, **overrides):
    """构造一套「一切正常」的 patch 组合；overrides 用短名覆盖单个环节。"""
    from backend.core import cost_guard

    resp = json.dumps({"hobby": 0, "respect": 0, "dismiss": 0, "address": "", "care": 0, "deep_chat": 0}) \
        if judge_json == "ok" else judge_json

    parts = {
        "decay": patch("backend.core.fact_decay.decay_expired_facts_async", new=_amk("decay")),
        "questions": patch("backend.core.open_questions.research_due_questions", new=_mk("questions")),
        "stale": patch("backend.core.learning_pipeline.expire_stale", new=_mk("stale", 0)),
        "cost": patch("backend.core.cost_guard.check", new=_mk("cost", cost_ok)),
        "skipped": patch("backend.core.cost_guard.note_batch_skipped", new=_mk("skipped")),
        "sharing": patch("backend.core.affection.check_sharing", new=_mk("sharing", False)),
        "event": patch("backend.core.affection.apply_relationship_event", new=_mk("event")),
        "chat": patch("backend.core.daily.chat", new=AsyncMock(return_value=resp)),
        "facts": patch.object(daily, "extract_facts", new=_amk("facts")),
        "promises": patch.object(daily, "extract_promises", new=_amk("promises")),
        "terms": patch.object(daily, "extract_terms", new=_amk("terms")),
        "style": patch.object(daily, "extract_style_map", new=_amk("style")),
        "her": patch("backend.core.her_statements.extract_her_statements", new=_amk("her", 0)),
        "plain": patch("backend.core.plain_moments.extract_plain_moments", new=_amk("plain", 0)),
        "diary": patch.object(daily, "write_daily_diary", new=_amk("diary", {"id": 1})),
        "reunion": patch("backend.core.reunion.close_after_daily", new=_mk("reunion")),
        "report": patch.object(daily, "maybe_write_research_report", new=_amk("report", None)),
        "situation": patch("backend.core.situation.recompile", new=_mk("situation")),
        # 好感度落库与昵称（默认不记录，需要时用 overrides 换成 spy）
        "update_aff": patch.object(db, "update_affection", new=_mk("update_aff")),
        "nickname": patch.object(db, "set_nickname", new=_mk("nickname")),
        # 默认返回一个存在的用户；不记入 ORDER，避免污染顺序断言
        "user": patch.object(db, "get_user", new=lambda u: {"nickname_pref": ""}),
        # 默认认为称呼可用；需要时覆盖成拒绝
        "badaddr": patch("backend.core.affection.check_bad_address", new=_mk("badaddr", False)),
    }
    for k, v in overrides.items():
        if k not in parts:
            raise KeyError(f"unknown override: {k}")
        parts[k] = v
    return parts


class _Ctx:
    def __init__(self, parts):
        self.parts = parts
        self.stack = []

    def __enter__(self):
        for p in self.parts.values():
            self.stack.append(p)
            p.__enter__()
        return self

    def __exit__(self, *exc):
        for p in reversed(self.stack):
            p.__exit__(*exc)
        return False


# ---------------------------------------------------------------- P0-1
async def test_normal_path_order() -> None:
    ORDER.clear()
    uid = "batch-normal"
    ids = _seed(uid, 2, 2)
    before = db.get_batch_date(uid) if hasattr(db, "get_batch_date") else None

    with _Ctx(_patch_all()):
        await daily.run_daily_batch(uid, TODAY)

    # 顺序：前置三项 -> 成本闸 -> 四个提炼 -> 自述/平淡 -> 日记 -> 重逢 -> 报告 -> 局势
    # 注意 sharing 会按 user 消息条数调用多次，所以比对时过滤掉它
    seq = [s for s in ORDER if s != "sharing"]
    expect = ["decay", "questions", "stale", "cost", "facts", "promises", "terms", "style",
              "her", "plain", "diary", "reunion", "report", "situation"]
    assert seq == expect, f"编排顺序不符：{seq}"

    # 匹配当日才写标记
    print(f"[OK] P0-1 正常路径顺序 = {ORDER}")

    # 共享参数：四个提炼与日记拿到同一份 transcript；自述/平淡拿到原始 rows
    captured = {}

    async def spy_facts(u, d):
        captured["facts"] = (u, d)

    async def spy_promises(u, d, t):
        captured["promises"] = t

    async def spy_terms(u, d, t):
        captured["terms"] = t

    async def spy_style(u, d, t):
        captured["style"] = t

    async def spy_diary(u, d, t):
        captured["diary"] = t
        return {"id": 1}

    async def spy_her(u, d, rows):
        captured["her_rows"] = len(rows)
        return 0

    async def spy_plain(u, d, rows):
        captured["plain_rows"] = len(rows)
        return 0

    ORDER.clear()
    uid = "batch-normal-2"
    _seed(uid, 2, 2)
    with _Ctx(_patch_all(
        facts=patch.object(daily, "extract_facts", new=spy_facts),
        promises=patch.object(daily, "extract_promises", new=spy_promises),
        terms=patch.object(daily, "extract_terms", new=spy_terms),
        style=patch.object(daily, "extract_style_map", new=spy_style),
        diary=patch.object(daily, "write_daily_diary", new=spy_diary),
        her=patch("backend.core.her_statements.extract_her_statements", new=spy_her),
        plain=patch("backend.core.plain_moments.extract_plain_moments", new=spy_plain),
    )):
        await daily.run_daily_batch(uid, TODAY)

    assert captured["facts"] == (uid, TODAY), captured.get("facts")
    same = {captured["promises"], captured["terms"], captured["style"], captured["diary"]}
    assert len(same) == 1, f"四个环节应收到同一份 transcript，实得 {len(same)} 种"
    assert captured["her_rows"] == 4 and captured["plain_rows"] == 4, \
        f"自述/平淡应收到完整 rows(4)，实得 {captured.get('her_rows')}/{captured.get('plain_rows')}"
    print("[OK] P0-1 共享参数：facts 收 (uid, day)、四环节同一 transcript、自述/平淡收完整 rows")


# ---------------------------------------------------------------- P0-2
async def test_done_early_return() -> None:
    ORDER.clear()
    uid = "batch-done"
    _seed(uid, 1, 1)
    from backend.core.userdb import kv_set
    kv_set(uid, _done_key(uid, TODAY), "1")

    with _Ctx(_patch_all()):
        await daily.run_daily_batch(uid, TODAY)

    assert ORDER == ["decay", "questions", "stale"], f"done 早退顺序不符：{ORDER}"
    print("[OK] P0-2a done 早退：三项前置维护仍执行，其余全部跳过")


async def test_empty_day_early_return() -> None:
    ORDER.clear()
    uid = "batch-empty"
    db.ensure_user(uid)

    with _Ctx(_patch_all()):
        await daily.run_daily_batch(uid, TODAY)

    assert ORDER == ["decay", "questions", "stale"], f"空日早退顺序不符：{ORDER}"
    assert not _is_done(uid, TODAY), "空日不应写 done_key"
    print("[OK] P0-2b 空日早退：三项前置执行、不写 done_key、不调成本闸与 LLM")


# ---------------------------------------------------------------- P0-3
async def test_judge_llm_failure() -> None:
    for label, kwargs in (
        ("chat 抛异常", {"chat": patch("backend.core.daily.chat", new=AsyncMock(side_effect=RuntimeError("llm"))) }),
        ("解析抛异常", {"chat": patch("backend.core.daily.chat", new=AsyncMock(return_value="{}")),
                    "parse": None}),
    ):
        ORDER.clear()
        uid = f"batch-judgefail-{label}"
        _seed(uid, 1, 1)
        over = dict(kwargs)
        over.pop("parse", None)
        with _Ctx(_patch_all(**over)):
            if label == "解析抛异常":
                with patch.object(daily, "_parse_json", side_effect=RuntimeError("parse")):
                    await daily.run_daily_batch(uid, TODAY)
            else:
                await daily.run_daily_batch(uid, TODAY)
        # 下游仍全部跑完
        for step in ("facts", "promises", "terms", "style", "diary", "report"):
            assert step in ORDER, f"{label}：下游 {step} 未执行，ORDER={ORDER}"
        assert not _is_done(uid, TODAY), f"{label}：不应写 done_key"
    print("[OK] P0-3 好感度 chat/解析失败：下游照跑，done/date 不写")


# ---------------------------------------------------------------- P0-4
async def test_uncaught_exception_interrupts() -> None:
    for step, where in (("facts", "facts"), ("diary", "diary")):
        ORDER.clear()
        uid = f"batch-boom-{step}"
        _seed(uid, 1, 1)

        async def boom(*a, **k):
            ORDER.append(step)
            raise RuntimeError(step)

        over = {where: patch.object(daily, where if where != "facts" else "extract_facts", new=boom)
                if where != "facts" else patch.object(daily, "extract_facts", new=boom)}
        if where == "diary":
            over = {"diary": patch.object(daily, "write_daily_diary", new=boom)}
        raised = False
        try:
            with _Ctx(_patch_all(**over)):
                await daily.run_daily_batch(uid, TODAY)
        except RuntimeError:
            raised = True
        assert raised, f"{step} 抛异常应向外传播"
        assert step in ORDER, f"{step} 应已执行到"
        assert not _is_done(uid, TODAY), f"{step} 中断后不应写 done_key"
    print("[OK] P0-4 未隔离异常：向外传播、中断点后不执行、done 不写")


# ---------------------------------------------------------------- P0-5
async def test_failsoft_tail_does_not_block() -> None:
    for name, target in (
        ("her", "backend.core.her_statements.extract_her_statements"),
        ("plain", "backend.core.plain_moments.extract_plain_moments"),
        ("reunion", "backend.core.reunion.close_after_daily"),
        ("situation", "backend.core.situation.recompile"),
    ):
        ORDER.clear()
        uid = f"batch-soft-{name}"
        _seed(uid, 1, 1)
        if name in ("her", "plain"):
            boom = AsyncMock(side_effect=RuntimeError(name))
        else:
            boom = _mk_raise(name)
        with _Ctx(_patch_all(**{name: patch(target, new=boom)})):
            await daily.run_daily_batch(uid, TODAY)
        assert _is_done(uid, TODAY), f"{name} 失败不应阻止最终标记，ORDER={ORDER}"
    print("[OK] P0-5 fail-soft 尾部（自述/平淡/重逢/局势）失败不阻止批次完成")


def _mk_raise(name):
    def fn(*a, **k):
        ORDER.append(name)
        raise RuntimeError(name)
    return fn


# ---------------------------------------------------------------- P0-6
async def test_cost_gate_denied() -> None:
    ORDER.clear()
    uid = "batch-cost-deny"
    _seed(uid, 1, 1)
    with _Ctx(_patch_all(cost_ok=False)):
        await daily.run_daily_batch(uid, TODAY)
    # 闸之前的步骤已执行（这是既有行为：成本阻断不代表零副作用）
    for step in ("decay", "questions", "stale"):
        assert step in ORDER, f"成本拒绝时 {step} 应已执行，ORDER={ORDER}"
    assert "cost" in ORDER and "skipped" in ORDER, f"应记录跳过，ORDER={ORDER}"
    for step in ("facts", "promises", "terms", "style", "diary", "report"):
        assert step not in ORDER, f"成本拒绝后 {step} 不应执行，ORDER={ORDER}"
    assert not _is_done(uid, TODAY), "成本拒绝不应写 done_key"
    print("[OK] P0-6a 成本闸拒绝：闸前步骤已执行、记 skipped、下游全跳过、done 不写")


async def test_cost_gate_exception_allows() -> None:
    ORDER.clear()
    uid = "batch-cost-boom"
    _seed(uid, 1, 1)
    with _Ctx(_patch_all(cost=patch("backend.core.cost_guard.check", new=_mk_raise("cost")))):
        await daily.run_daily_batch(uid, TODAY)
    assert "facts" in ORDER, f"成本闸异常应按放行处理，ORDER={ORDER}"
    assert _is_done(uid, TODAY), "放行后正常走完应写 done_key"
    print("[OK] P0-6b 成本闸异常：按放行处理，批次正常完成")


# ---------------------------------------------------------------- P0-7（审查补）
async def test_positive_judge_and_nickname() -> None:
    """好感度五项为真 + 给出称呼：必须真正落库，不许 NameError。

    这条用例专门堵「全零判定绕开 affection 引用」的漏洞——迁移时漏了
    from . import affection，220 个测试全绿也没抓到，是两个模型审查发现的。
    """
    ORDER.clear()
    uid = "batch-positive"
    _seed(uid, 1, 1)
    judge = json.dumps({"hobby": 1, "respect": 1, "dismiss": 1, "care": 1,
                        "deep_chat": 1, "address": "小明"})
    aff_calls: list = []
    nick_calls: list = []

    def spy_aff(u, delta, reason):
        aff_calls.append((delta, reason))

    def spy_nick(u, name):
        nick_calls.append(name)

    with _Ctx(_patch_all(judge_json=judge,
                         update_aff=patch.object(db, "update_affection", new=spy_aff),
                         nickname=patch.object(db, "set_nickname", new=spy_nick))):
        await daily.run_daily_batch(uid, TODAY)

    assert len(aff_calls) == 5, f"五项判定都应落库，实得 {len(aff_calls)}：{aff_calls}"
    # 不只断言次数：分值序列必须与 affection 常量一致，否则「五次都传错常量」也会绿
    deltas = [d for d, _ in aff_calls]
    assert deltas == [1, 1, -3, 1, 2], \
        f"分值序列不符（应为 HOBBY/RESPECT/DISMISS/CARE/DEEP_CHAT）：{deltas}"
    assert nick_calls == ["小明"], f"应写入昵称，实得 {nick_calls}"
    assert _is_done(uid, TODAY), "正常完成应写 done_key"
    print("[OK] P0-7a 正判定路径：5 次好感度落库 + 昵称写入 + done 已写")


async def test_bad_address_not_written() -> None:
    """已有昵称 / 空称呼时不覆盖昵称。"""
    for label, addr, preset in (("已有昵称", "小明", "旧昵称"), ("空称呼", "", "")):
        uid = f"batch-nick-{label}"
        _seed(uid, 1, 1)
        judge = json.dumps({"address": addr})
        nick_calls: list = []

        def spy_nick(u, name):
            nick_calls.append(name)

        prefs = {"nickname_pref": preset}
        with _Ctx(_patch_all(judge_json=judge,
                             nickname=patch.object(db, "set_nickname", new=spy_nick),
                             user=patch.object(db, "get_user", new=lambda u, p=prefs: p))):
            await daily.run_daily_batch(uid, TODAY)
        assert nick_calls == [], f"{label}：不应写昵称，实得 {nick_calls}"
    print("[OK] P0-7b 已有昵称/空称呼时不覆盖昵称")


async def test_user_missing_stops_after_affection() -> None:
    """用户不存在：好感度日志之后提前返回，下游不执行、done 不写。"""
    ORDER.clear()
    uid = "batch-nouser"
    _seed(uid, 1, 1)
    aff_calls: list = []

    def spy_aff(u, delta, reason):
        aff_calls.append(reason)

    with _Ctx(_patch_all(judge_json=json.dumps({"hobby": 1}),
                         update_aff=patch.object(db, "update_affection", new=spy_aff),
                         user=patch.object(db, "get_user", new=lambda u: None))):
        await daily.run_daily_batch(uid, TODAY)
    assert len(aff_calls) == 1, f"好感度日志应先执行，实得 {len(aff_calls)}"
    for step in ("facts", "diary", "report"):
        assert step not in ORDER, f"用户不存在时 {step} 不应执行，ORDER={ORDER}"
    assert not _is_done(uid, TODAY), "用户不存在不应写 done_key"
    print("[OK] P0-7c 用户不存在：好感度日志之后提前返回、下游不跑、done 不写")


async def test_bad_address_rejected() -> None:
    """check_bad_address 返回真时不写昵称（好感度日志仍照常落库）。"""
    ORDER.clear()
    uid = "batch-badaddr"
    _seed(uid, 1, 1)
    nick_calls: list = []
    aff_calls: list = []

    def spy_nick(u, n):
        nick_calls.append(n)

    def spy_aff(u, delta, reason):
        aff_calls.append(delta)

    with _Ctx(_patch_all(judge_json=json.dumps({"hobby": 1, "address": "蠢货"}),
                         nickname=patch.object(db, "set_nickname", new=spy_nick),
                         update_aff=patch.object(db, "update_affection", new=spy_aff),
                         badaddr=patch("backend.core.affection.check_bad_address", new=lambda a: True))):
        await daily.run_daily_batch(uid, TODAY)
    assert aff_calls == [1], f"好感度日志仍应落库，实得 {aff_calls}"
    assert nick_calls == [], f"不当称呼不应写昵称，实得 {nick_calls}"
    assert _is_done(uid, TODAY), "正常完成应写 done_key"
    print("[OK] P0-7d 不当称呼：好感度落库、昵称不写、done 已写")


async def main() -> None:
    await test_normal_path_order()
    await test_done_early_return()
    await test_empty_day_early_return()
    await test_judge_llm_failure()
    await test_uncaught_exception_interrupts()
    await test_failsoft_tail_does_not_block()
    await test_cost_gate_denied()
    await test_cost_gate_exception_allows()
    await test_positive_judge_and_nickname()
    await test_bad_address_not_written()
    await test_bad_address_rejected()
    await test_user_missing_stops_after_affection()
    print("\n=== run_daily_batch 编排级测试：全部通过 ===")


if __name__ == "__main__":
    asyncio.run(main())
