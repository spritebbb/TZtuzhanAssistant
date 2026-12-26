# -*- coding: utf-8 -*-
"""initiative 主循环与拉模式契约测试（刀 0 第三批）。

锁定 _tick_once / poll_message_for / initiative_loop 的既有行为，迁移前后必须一致。

其中几条反直觉、最容易被"顺手修正"的：
  1. _last_global_run 在**冷却判断之后立刻推进**，即使随后因成本闸/无候选提前返回，
     冷却也已消耗——不是"生成成功后"才推进。
  2. _soft_focus_active 每轮 tick **先重置为 False**，不跨 tick 残留。
  3. 实时投递成功但落库失败时：仍然 finish_active_claim(success=True) 且 count += 1
     —— 因为消息已经送到用户手上，必须消耗额度，否则下一轮会重复发。
  4. 次级源仲裁失败被吞掉后，**仍继续走通用候选**，不是整轮放弃。
  5. poll 模式里成本闸异常是**静默放行**（pass），而 tick 里是记日志后放行。
  6. 一轮最多主动 3 人（count >= 3 时 break）。
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("TZTUZHAN_DATA_DIR", tempfile.mkdtemp(prefix="tztuzhan_test_tick_"))
os.environ.setdefault("MEMORY_V2", "0")

from unittest.mock import patch  # noqa: E402

from backend.core import initiative as ini  # noqa: E402
from backend.core.userdb import db  # noqa: E402

ok = True


def check(name, cond, detail=""):
    global ok
    ok &= bool(cond)
    print(("OK   " if cond else "FAIL ") + name + (f"  {detail}" if detail else ""))


class Ctx:
    """把一堆 patch 收在一起。"""

    def __init__(self, parts):
        self.parts = parts
        self.entered = []

    def __enter__(self):
        for p in self.parts:
            p.__enter__()
            self.entered.append(p)
        return self

    def __exit__(self, *exc):
        for p in reversed(self.entered):
            p.__exit__(*exc)
        return False


def tick_patches(*, cooldown=0, last_run=0.0, now=1_000_000.0, cost_ok=True, cost_raise=False,
                 desktop=False, probe=None, users=None, active_uid="u1",
                 user_exists=True, focus=False, claim="tok", epoch_ok=True,
                 gen="msg", deliver=True, enqueue=True, persist=True,
                 secondary_raise=False):
    """构造 _tick_once 的完整依赖集合；默认全成功。"""
    calls = {"finish": [], "secondary": 0, "enqueue": 0, "persist": 0}

    def cost_check(_mod):
        if cost_raise:
            raise RuntimeError("cost")
        return cost_ok

    def try_claim(uid, src, now=None):
        return claim

    def finish(uid, token, success, source):
        calls["finish"].append((uid, success))

    async def gen_content(uid):
        return {"text": "主动一句", "image": None} if gen == "msg" else None

    async def do_deliver(uid, message):
        return deliver

    async def do_enqueue(uid, text, image=None, epoch=None):
        calls["enqueue"] += 1
        return enqueue

    async def do_persist(uid, text, image=None, epoch=None):
        calls["persist"] += 1
        return persist

    async def do_secondary(uid):
        calls["secondary"] += 1
        if secondary_raise:
            raise RuntimeError("secondary")
        return False

    probe_fn = lambda: (probe or {"category": "other", "idle_seconds": 999})
    user_row = {"affection": 80} if user_exists else None

    parts = [
        patch.object(ini.config, "proactive_global_cooldown_sec", cooldown),
        patch.object(ini.config, "desktop_awareness", desktop),
        patch.object(ini, "_last_global_run", last_run),
        patch.object(ini, "_soft_focus_active", False),
        patch("backend.core.initiative.time.time", return_value=now),
        patch("backend.core.cost_guard.check", new=cost_check),
        patch("backend.core.desktop_probe.probe_foreground", new=probe_fn),
        patch("backend.core.persona_profiles.active_user_id", new=lambda: active_uid),
        patch("backend.core.focus.focus_in_progress", new=lambda uid: focus),
        patch.object(db, "get_user", new=lambda uid: user_row),
        patch("backend.core.proactive_policy.try_claim_active", new=try_claim),
        patch("backend.core.proactive_policy.finish_active_claim", new=finish),
        patch("backend.core.reset.reset_epoch", new=lambda: 7),
        patch("backend.core.reset.epoch_is_current", new=lambda e: epoch_ok),
        patch.object(ini, "_eligible_users", new=lambda: users if users is not None else [{"user_id": "u1"}]),
        patch.object(ini, "generate_proactive_content", new=gen_content),
        patch.object(ini, "_deliver", new=do_deliver),
        patch.object(ini, "enqueue_proactive", new=do_enqueue),
        patch.object(ini, "_persist_proactive", new=do_persist),
        patch.object(ini, "_arbitrate_secondary", new=do_secondary),
    ]
    return Ctx(parts), calls


# ---------------------------------------------------------------- _tick_once
async def test_cooldown_blocks():
    ctx, calls = tick_patches(cooldown=900, last_run=1_000_000.0, now=1_000_100.0)
    with ctx:
        n = await ini._tick_once()
        last_after = ini._last_global_run
    check("冷却未到返回 0", n == 0, str(n))
    check("冷却未到时不消耗冷却（_last_global_run 不变）",
          last_after == 1_000_000.0, str(last_after))
    check("冷却未到时不调次级源", calls["secondary"] == 0, str(calls))


async def test_cooldown_advances_even_if_no_users():
    """冷却推进发生在判断之后、扫描之前——即使本轮无人可发，冷却也已消耗。"""
    ctx, calls = tick_patches(cooldown=100, last_run=1_000_000.0, now=1_000_500.0, users=[])
    with ctx:
        n = await ini._tick_once()
        last_after = ini._last_global_run
    check("无候选用户返回 0", n == 0, str(n))
    check("冷却已推进（既有时机）", last_after == 1_000_500.0, str(last_after))


async def test_soft_focus_reset_each_tick():
    """每轮 tick 开头把 _soft_focus_active 置 False，上一轮的值不残留。"""
    ctx, _ = tick_patches(cooldown=0, last_run=0.0, now=1_000_000.0)
    with ctx:
        ini._soft_focus_active = True  # 模拟上一轮残留
        await ini._tick_once()
        soft_after = ini._soft_focus_active
    check("_soft_focus_active 每轮被重置为 False", soft_after is False, str(soft_after))


async def test_cost_gate_denied_and_exception():
    ctx, calls = tick_patches(cost_ok=False)
    with ctx:
        n = await ini._tick_once()
    check("成本闸拒绝返回 0", n == 0, str(n))
    check("成本闸拒绝时不调次级源", calls["secondary"] == 0, str(calls))

    ctx, calls = tick_patches(cost_raise=True)
    with ctx:
        n = await ini._tick_once()
    check("成本闸异常按放行处理（继续执行并发出 1 条）", n == 1, str(n))


async def test_desktop_fullscreen_and_soft_focus():
    ctx, _ = tick_patches(desktop=True, probe={"category": "fullscreen", "idle_seconds": 0})
    with ctx:
        n = await ini._tick_once()
    check("全屏时整体静默返回 0", n == 0, str(n))

    ctx, _ = tick_patches(desktop=True, probe={"category": "code", "idle_seconds": 5})
    with ctx:
        n = await ini._tick_once()
        soft = ini._soft_focus_active
    check("写代码且输入密集：软勿扰置位", soft is True, str(soft))
    check("软勿扰不阻止出牌（照常 1 条）", n == 1, str(n))


async def test_secondary_failure_does_not_stop_flow():
    ctx, calls = tick_patches(secondary_raise=True)
    with ctx:
        n = await ini._tick_once()
    check("次级源异常被吞", calls["secondary"] == 1, str(calls))
    check("次级源异常后仍走通用候选", n == 1, str(n))


async def test_happy_path():
    ctx, calls = tick_patches()
    with ctx:
        n = await ini._tick_once()
    check("正常一轮发出 1 条", n == 1, str(n))
    check("实时投递成功 → 落库 1 次", calls["persist"] == 1, str(calls))
    check("实时投递成功 → 不入队", calls["enqueue"] == 0, str(calls))
    check("成功结算 success=True", calls["finish"] == [("u1", True)], str(calls["finish"]))


async def test_delivered_but_persist_failed_still_consumes_quota():
    """已实时送到用户，落库失败也必须算成功、消耗额度——否则下一轮重复发。"""
    ctx, calls = tick_patches(deliver=True, persist=False)
    with ctx:
        n = await ini._tick_once()
    check("落库失败但仍计 1 条", n == 1, str(n))
    check("结算记为 success=True（额度必须消耗）", calls["finish"] == [("u1", True)], str(calls["finish"]))


async def test_deliver_failed_falls_back_to_enqueue():
    ctx, calls = tick_patches(deliver=False, enqueue=True)
    with ctx:
        n = await ini._tick_once()
    check("投递失败转入队", calls["enqueue"] == 1, str(calls))
    check("入队成功计 1 条", n == 1, str(n))

    ctx, calls = tick_patches(deliver=False, enqueue=False)
    with ctx:
        n = await ini._tick_once()
    check("入队也失败则计 0", n == 0, str(n))
    check("入队失败结算 success=False", calls["finish"] == [("u1", False)], str(calls["finish"]))


async def test_generation_none_and_epoch_change():
    ctx, calls = tick_patches(gen=None)
    with ctx:
        n = await ini._tick_once()
    check("生成空消息计 0 且结算失败", n == 0 and calls["finish"] == [("u1", False)], str(calls["finish"]))

    ctx, calls = tick_patches(epoch_ok=False)
    with ctx:
        n = await ini._tick_once()
    check("epoch 变化计 0 且结算失败", n == 0 and calls["finish"] == [("u1", False)], str(calls["finish"]))


async def test_no_claim_skips_user():
    ctx, calls = tick_patches(claim=None)
    with ctx:
        n = await ini._tick_once()
    check("拿不到 claim 的用户被跳过", n == 0, str(n))
    check("拿不到 claim 时不结算", calls["finish"] == [], str(calls["finish"]))


async def test_max_three_per_tick():
    users = [{"user_id": f"u{i}"} for i in range(5)]
    ctx, calls = tick_patches(users=users)
    with ctx:
        n = await ini._tick_once()
    check("一轮最多主动 3 人", n == 3, str(n))


# ---------------------------------------------------------------- poll_message_for
def poll_patches(*, reset_in_progress=False, cost_ok=True, cost_raise=False, user=True,
                 affection=80, done=False, focus=False, last_chat=None, claim="tok",
                 epoch_ok=True, gen="msg", persist=True):
    calls = {"finish": []}

    def cost_check(_m):
        if cost_raise:
            raise RuntimeError("cost")
        return cost_ok

    def finish(uid, token, success, source):
        calls["finish"].append(success)

    async def gen_content(uid):
        return {"text": "拉模式一条", "image": None} if gen == "msg" else None

    async def do_persist(uid, text, image=None, epoch=None):
        return persist

    parts = [
        patch("backend.core.reset.reset_in_progress", new=lambda: reset_in_progress),
        patch("backend.core.cost_guard.check", new=cost_check),
        patch("backend.core.reset.reset_epoch", new=lambda: 7),
        patch("backend.core.reset.epoch_is_current", new=lambda e: epoch_ok),
        patch.object(db, "get_user", new=lambda uid: ({"affection": affection} if user else None)),
        patch.object(ini, "_proactive_done_today", new=lambda uid: done),
        patch("backend.core.focus.focus_in_progress", new=lambda uid: focus),
        patch.object(ini, "_last_chat_ts", new=lambda uid: last_chat),
        patch.object(ini, "_idle_hours_for_user", new=lambda uid: 6),
        patch("backend.core.proactive_policy.try_claim_active", new=lambda uid, src: claim),
        patch("backend.core.proactive_policy.finish_active_claim", new=finish),
        patch.object(ini, "generate_proactive_content", new=gen_content),
        patch.object(ini, "_persist_proactive", new=do_persist),
    ]
    return Ctx(parts), calls


async def test_poll_early_exits():
    for label, kwargs in (
        ("reset 进行中", {"reset_in_progress": True}),
        ("成本闸拒绝", {"cost_ok": False}),
        ("用户不存在", {"user": False}),
        ("关系阶段不够", {"affection": 5}),
        ("今天已主动过", {"done": True}),
        ("专注陪伴中", {"focus": True}),
        ("最近刚聊过", {"last_chat": 1_000_000.0}),
        ("拿不到 claim", {"claim": None}),
    ):
        ctx, _ = poll_patches(**kwargs)
        with ctx, patch("backend.core.initiative.time.time", return_value=1_000_100.0):
            r = await ini.poll_message_for("p1")
        check(f"poll 早退：{label} → None", r is None, str(r))


async def test_poll_cost_exception_passes_silently():
    ctx, _ = poll_patches(cost_raise=True)
    with ctx, patch("backend.core.initiative.time.time", return_value=1_000_100.0):
        r = await ini.poll_message_for("p1")
    check("poll 成本闸异常按放行处理", r is not None and r["text"] == "拉模式一条", str(r))


async def test_poll_success_and_failures():
    ctx, calls = poll_patches()
    with ctx, patch("backend.core.initiative.time.time", return_value=1_000_100.0):
        r = await ini.poll_message_for("p1")
    check("poll 成功返回消息", r == {"text": "拉模式一条", "image": None}, str(r))
    check("poll 成功结算 True", calls["finish"] == [True], str(calls["finish"]))

    ctx, calls = poll_patches(persist=False)
    with ctx, patch("backend.core.initiative.time.time", return_value=1_000_100.0):
        r = await ini.poll_message_for("p1")
    check("poll 落库失败返回 None", r is None, str(r))
    check("poll 落库失败结算 False", calls["finish"] == [False], str(calls["finish"]))

    ctx, calls = poll_patches(gen=None)
    with ctx, patch("backend.core.initiative.time.time", return_value=1_000_100.0):
        r = await ini.poll_message_for("p1")
    check("poll 生成空消息返回 None 且结算 False",
          r is None and calls["finish"] == [False], str(calls["finish"]))


# ---------------------------------------------------------------- initiative_loop
async def test_loop_skips_when_migration_gate():
    ticks = []

    async def fake_tick():
        ticks.append(1)
        return 1

    class StopLoop(Exception):
        pass

    async def fake_sleep(_sec):
        raise StopLoop

    rt = type("RT", (), {"migration_gate_engaged": staticmethod(lambda: True)})()
    import backend.storage.runtime as rt_mod

    with patch.object(rt_mod, "migration_gate_engaged", new=lambda: True), \
         patch.object(ini, "_tick_once", new=fake_tick), \
         patch("backend.core.initiative.asyncio.sleep", new=fake_sleep):
        try:
            await ini.initiative_loop()
        except StopLoop:
            pass
    check("迁移闸启用时跳过 tick", ticks == [], str(ticks))


async def test_loop_swallows_tick_exception():
    ticked = []

    async def boom_tick():
        ticked.append(1)
        raise RuntimeError("tick boom")

    class StopLoop(Exception):
        pass

    async def fake_sleep(_sec):
        raise StopLoop

    rt = type("RT", (), {"migration_gate_engaged": staticmethod(lambda: False)})()
    import backend.storage.runtime as rt_mod

    with patch.object(rt_mod, "migration_gate_engaged", new=lambda: False), \
         patch.object(ini, "_tick_once", new=boom_tick), \
         patch("backend.core.initiative.asyncio.sleep", new=fake_sleep):
        try:
            await ini.initiative_loop()
        except StopLoop:
            pass
    check("tick 抛异常被吞、循环继续（未向调用方抛出）", ticked == [1], str(ticked))


async def main():
    await test_cooldown_blocks()
    await test_cooldown_advances_even_if_no_users()
    await test_soft_focus_reset_each_tick()
    await test_cost_gate_denied_and_exception()
    await test_desktop_fullscreen_and_soft_focus()
    await test_secondary_failure_does_not_stop_flow()
    await test_happy_path()
    await test_delivered_but_persist_failed_still_consumes_quota()
    await test_deliver_failed_falls_back_to_enqueue()
    await test_generation_none_and_epoch_change()
    await test_no_claim_skips_user()
    await test_max_three_per_tick()
    await test_poll_early_exits()
    await test_poll_cost_exception_passes_silently()
    await test_poll_success_and_failures()
    await test_loop_skips_when_migration_gate()
    await test_loop_swallows_tick_exception()
    print("\n=== initiative 主循环契约测试：全部通过 ===" if ok else "\n=== 有失败项 ===")
    if not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
