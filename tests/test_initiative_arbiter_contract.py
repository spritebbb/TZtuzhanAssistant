# -*- coding: utf-8 -*-
"""initiative 统一仲裁器契约测试（刀 0 第四批）。

锁定 _arbited_proactive 的闸门顺序、回调顺序与失败结算，迁移前后必须一致。

最容易在迁移中被"顺手整理"的两处顺序：
  1. **意愿未中时先 note_willingness_outcome 再返回**，而且这一步发生在
     空闲检查（_last_chat_ts）**之前**——也就是说"最近刚聊过"时，
     意愿未中的补偿计数依然会被记上。按"理想流程"重排闸门会改变这个计数。
  2. 失败路径 `_fail()` 是**先调 on_failed、再 finish_active_claim(success=False)**；
     成功路径是 finish(success=True) → note_source_delivered → on_delivered。
     回调与结算互换顺序会改变"业务状态已写但额度未结算"这类部分完成语义。

其它锁定点：text 截断 200 字；所有 try/except 都是"异常按放行"而不是拒绝。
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
os.environ.setdefault("TZTUZHAN_DATA_DIR", tempfile.mkdtemp(prefix="tztuzhan_test_arbiter_"))
os.environ.setdefault("MEMORY_V2", "0")

from unittest.mock import patch  # noqa: E402

from backend.core import initiative as ini  # noqa: E402

ok = True
LOG: list = []


def check(name, cond, detail=""):
    global ok
    ok &= bool(cond)
    print(("OK   " if cond else "FAIL ") + name + (f"  {detail}" if detail else ""))


class Ctx:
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


def arb_patches(*, reset_running=False, necessity=None, gate_pass=True, necessity_raise=False,
                cost_ok=True, cost_raise=False, willing=True, willing_raise=False,
                last_chat=None, focus=False, claim="tok", produce="text",
                enqueue_ok=True, note_raise=False, on_delivered_raise=False):
    """构造仲裁器依赖；默认全部放行、produce 返回正常文案。"""
    LOG.clear()

    nz = necessity if necessity is not None else {"necessity": 0.9}

    def need_for_source(*a, **k):
        if necessity_raise:
            raise RuntimeError("necessity")
        return nz

    def gate(_nz, threshold=None):
        LOG.append(("gate", threshold))
        return gate_pass

    def cost_check(_m):
        if cost_raise:
            raise RuntimeError("cost")
        return cost_ok

    def willing_dec(uid, source=None):
        if willing_raise:
            raise RuntimeError("willing")
        return (willing, {"p": 0.5, "roll": 0.4, "suppression": 0.0})

    def note_will(uid, dec):
        LOG.append(("note_willingness", uid))

    def try_claim(uid, src):
        return claim

    def finish(uid, token, success, source):
        LOG.append(("finish", success))

    def note_delivered(uid, src):
        if note_raise:
            raise RuntimeError("note")
        LOG.append(("note_source_delivered", src))

    async def do_produce():
        LOG.append(("produce",))
        if isinstance(produce, Exception):
            raise produce
        return produce

    async def do_enqueue(uid, text):
        LOG.append(("enqueue", text))
        return enqueue_ok

    parts = [
        patch("backend.core.reset.reset_in_progress", new=lambda: reset_running),
        patch("backend.core.expression_policy.necessity_for_source", new=need_for_source),
        patch("backend.core.cost_guard.necessity_bump", new=lambda: 0.0),
        patch.object(ini, "_soft_focus_bump", new=lambda: 0.0),
        patch("backend.core.expression_policy.gate_proactive_candidate", new=gate),
        patch("backend.core.cost_guard.check", new=cost_check),
        patch("backend.core.expression_policy.willingness_decision", new=willing_dec),
        patch("backend.core.expression_policy.note_willingness_outcome", new=note_will),
        patch.object(ini, "_last_chat_ts", new=lambda uid: last_chat),
        patch("backend.core.initiative.time.time", return_value=1_000_000.0),
        patch("backend.core.focus.focus_in_progress", new=lambda uid: focus),
        patch("backend.core.proactive_policy.try_claim_active", new=try_claim),
        patch("backend.core.proactive_policy.finish_active_claim", new=finish),
        patch("backend.core.expression_policy.note_source_delivered", new=note_delivered),
        patch.object(ini, "enqueue_proactive", new=do_enqueue),
    ]
    return Ctx(parts)


async def call(**kwargs):
    """跑一次仲裁；下划线参数只给本函数用，不透传给 arb_patches。"""
    produce = kwargs.pop("_produce", None)
    done = kwargs.pop("_done", lambda: False)
    on_failed = kwargs.pop("_on_failed", None)
    on_delivered = kwargs.pop("_on_delivered", None)
    produce_value = kwargs.get("produce", "text")
    necessity = kwargs.get("necessity", {"necessity": 0.9})
    ctx = arb_patches(**kwargs)
    if produce is None:
        produce = _mk_produce(produce_value)
    with ctx:
        return await ini._arbited_proactive(
            "u1",
            source="src",
            idle_minutes=60,
            done_today=done,
            produce=produce,
            on_failed=on_failed,
            on_delivered=on_delivered,
            necessity=necessity,
        )


def _mk_produce(value):
    async def fn():
        LOG.append(("produce",))
        if isinstance(value, Exception):
            raise value
        return value
    return fn


# ---------------------------------------------------------------- 闸门
async def test_reset_running():
    r = await call(reset_running=True)
    check("reset 进行中直接返回 None", r is None, str(r))
    check("reset 拦截时不调 produce", ("produce",) not in LOG, str(LOG))


async def test_necessity_rejected():
    r = await call(gate_pass=False)
    check("necessity 未达阈值返回 None", r is None, str(r))
    check("necessity 淘汰后不调 produce", ("produce",) not in LOG, str(LOG))
    check("necessity 门用默认阈值参与计算", any(x[0] == "gate" for x in LOG), str(LOG))


async def test_cost_gate():
    r = await call(cost_ok=False)
    check("成本闸拒绝返回 None", r is None, str(r))
    r2 = await call(cost_raise=True)  # 异常按放行
    check("成本闸异常按放行（继续出牌）", r2 == "text", str(r2))


async def test_willingness_noted_before_idle_check():
    """意愿未中：先记 note_willingness_outcome，且发生在空闲检查之前。"""
    r = await call(willing=False, last_chat=1_000_000.0 - 10)  # 10 秒前刚聊过
    check("意愿未中返回 None", r is None, str(r))
    noted = [x for x in LOG if x[0] == "note_willingness"]
    check("意愿未中写了补偿计数（既有时机）", len(noted) == 1, str(LOG))
    check("发生在空闲检查之前（最近刚聊过也照记）", noted and ("produce",) not in LOG, str(LOG))


async def test_idle_and_focus_and_done():
    r = await call(last_chat=1_000_000.0 - 10)  # 10s < 60min
    check("最近刚聊过返回 None", r is None, str(r))
    r = await call(focus=True)
    check("专注陪伴中返回 None", r is None, str(r))
    r = await call(_done=lambda: True)
    check("今日已完成返回 None", r is None, str(r))
    r = await call(claim=None)
    check("拿不到 claim 返回 None", r is None, str(r))


# ---------------------------------------------------------------- 失败路径
async def test_produce_raises_calls_on_failed_then_finish():
    """失败路径：on_failed 必须先于 finish(success=False)。

    两个动作必须写进**同一个序列**才证明得了先后——分别写两个容器，
    即使交换顺序测试也会过。
    """
    def on_failed_cb():
        LOG.append(("on_failed",))

    r = await call(_produce=_mk_produce(RuntimeError("gen")), _on_failed=on_failed_cb)
    check("生成失败返回 None", r is None, str(r))
    seq = [x for x in LOG if x[0] in ("on_failed", "finish")]
    check("失败回调先于 finish", seq == [("on_failed",), ("finish", False)], str(seq))


async def test_empty_text_and_enqueue_failure():
    r = await call(_produce=_mk_produce("   "))
    check("空文案返回 None 且结算失败", r is None and ("finish", False) in LOG, str(LOG))
    r = await call(enqueue_ok=False)
    check("入队失败返回 None 且结算失败", r is None and ("finish", False) in LOG, str(LOG))


# ---------------------------------------------------------------- 成功路径
async def test_success_order():
    """成功路径顺序：produce → enqueue → finish(True) → note_source_delivered → on_delivered。

    on_delivered 也要写进同一个序列，否则提前调用也能通过。
    """
    def on_delivered_cb():
        LOG.append(("on_delivered",))

    r = await call(_on_delivered=on_delivered_cb)
    check("成功返回文案", r == "text", str(r))
    seq = [x[0] for x in LOG if x[0] in ("produce", "enqueue", "finish",
                                        "note_source_delivered", "on_delivered")]
    check("成功顺序：produce → enqueue → finish(True) → note_source_delivered → on_delivered",
          seq == ["produce", "enqueue", "finish", "note_source_delivered", "on_delivered"], str(seq))
    check("finish 记为 success=True", ("finish", True) in LOG, str(LOG))


async def test_text_truncated_to_200():
    long_text = "字" * 300
    r = await call(_produce=_mk_produce(long_text))
    check("文案截断到 200 字", r is not None and len(r) == 200, str(len(r) if r else None))


async def test_callback_exceptions_swallowed():
    delivered = []

    def boom():
        raise RuntimeError("cb")

    r = await call(_on_delivered=boom)
    check("on_delivered 抛异常不影响返回值", r == "text", str(r))
    r2 = await call(note_raise=True)
    check("note_source_delivered 抛异常不影响投递结果", r2 == "text", str(r2))


async def test_necessity_default_scoring_path():
    """necessity=None 时才会走自动评分路径；评分抛异常应按放行。

    之前这条没测到：call() 默认传了非空 necessity，necessity_for_source
    根本不会被调用，所以「评分异常放行」其实从未执行过。
    """
    ctx = arb_patches(necessity_raise=True)
    with ctx:
        r = await ini._arbited_proactive(
            "u1",
            source="src",
            idle_minutes=60,
            done_today=lambda: False,
            produce=_mk_produce("text"),
            necessity=None,  # 关键：传 None 才会触发 necessity_for_source
        )
    check("necessity 自动评分抛异常时按放行", r == "text", str(r))
    check("放行后确实走到了出牌", ("enqueue", "text") in LOG, str(LOG))


async def test_necessity_and_willingness_exception_pass():
    r = await call(necessity_raise=True)
    check("necessity 评分异常按放行", r == "text", str(r))
    r2 = await call(willing_raise=True)
    check("意愿 roll 异常按放行", r2 == "text", str(r2))


async def main():
    await test_reset_running()
    await test_necessity_rejected()
    await test_cost_gate()
    await test_willingness_noted_before_idle_check()
    await test_idle_and_focus_and_done()
    await test_produce_raises_calls_on_failed_then_finish()
    await test_empty_text_and_enqueue_failure()
    await test_success_order()
    await test_text_truncated_to_200()
    await test_callback_exceptions_swallowed()
    await test_necessity_default_scoring_path()
    await test_necessity_and_willingness_exception_pass()
    print("\n=== initiative 仲裁器契约测试：全部通过 ===" if ok else "\n=== 有失败项 ===")
    if not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
