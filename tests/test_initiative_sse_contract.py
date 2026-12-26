# -*- coding: utf-8 -*-
"""initiative SSE 事件流契约测试（刀 0 第二批）。

迁移到 initiative_delivery.py 前锁死这些既有行为：

  1. sse_event_stream 必须是**异步生成器**（inspect.isasyncgenfunction）。
     若迁移时用普通 async def 包装再 return 内部生成器，它会变成协程，
     调用方无法 async for / anext，接口直接坏掉。
  2. 首帧：连接建立时立刻清一次待投递队列并把已有消息推出去（秒级送达）。
  3. 收到订阅推送时，只有「KV 里的 pending 解码后 == 这条消息」才删除 pending，
     否则保留（避免 10 秒兜底轮询把同一条再发一遍，也避免误删别的消息）。
  4. 帧格式：主动消息为 "event: initiative\\ndata: {json}\\n\\n"；心跳为 ": keepalive\\n\\n"。
  5. 兜底轮询：距上次轮询 ≥ _SSE_QUEUE_POLL_SEC 时再取一次 pending。
  6. finally 必须 unsubscribe：生成器被 aclose() 关闭后订阅表要清干净。
"""
from __future__ import annotations

import asyncio
import inspect
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("TZTUZHAN_DATA_DIR", tempfile.mkdtemp(prefix="tztuzhan_test_sse_"))
os.environ.setdefault("MEMORY_V2", "0")

from unittest.mock import patch  # noqa: E402

from backend.core import initiative as ini  # noqa: E402

ok = True
KV: dict = {}


def check(name, cond, detail=""):
    global ok
    ok &= bool(cond)
    print(("OK   " if cond else "FAIL ") + name + (f"  {detail}" if detail else ""))


def _kv_get(u, k):
    return KV.get((u, k))


def _kv_del(u, k):
    KV.pop((u, k), None)


def _kv_set(u, k, v):
    KV[(u, k)] = v


def _patched_kv():
    return (
        patch.object(ini, "kv_get", _kv_get),
        patch.object(ini, "kv_del", _kv_del),
        patch.object(ini, "kv_set", _kv_set),
    )


async def test_is_async_generator():
    check("sse_event_stream 是异步生成器函数",
          inspect.isasyncgenfunction(ini.sse_event_stream),
          str(ini.sse_event_stream))


async def test_first_frame_from_pending():
    KV.clear()
    KV[("s1", ini._PENDING_KEY)] = ini._encode_message(ini._message("待投递的"))
    p1, p2, p3 = _patched_kv()
    with p1, p2, p3:
        gen = ini.sse_event_stream("s1")
        try:
            frame = await gen.__anext__()
        finally:
            await gen.aclose()
    expect = f"event: initiative\ndata: {json.dumps(ini._message('待投递的'), ensure_ascii=False)}\n\n"
    check("首帧推出已有 pending", frame == expect, repr(frame[:60]))
    check("首帧消费后 pending 被清掉", ("s1", ini._PENDING_KEY) not in KV, str(KV))


async def test_subscriber_message_clears_matching_pending():
    """订阅分支：广播消息与 KV pending 相同时必须删除 pending。

    关键：pending 必须在**首帧之后**才放进去，否则首帧就把它吃掉，
    订阅分支的 kv_del 永远执行不到，测试会变成恒真。
    """
    KV.clear()  # 首帧时没有 pending
    msg = ini._message("实时推送的")
    p1, p2, p3 = _patched_kv()
    with p1, p2, p3:
        gen = ini.sse_event_stream("s2")
        task = asyncio.ensure_future(gen.__anext__())
        # 等生成器完成首帧（无内容则不 yield，会卡在 q.get），确认已订阅
        for _ in range(100):
            if "s2" in ini._SUBSCRIBERS:
                break
            await asyncio.sleep(0.01)
        # 现在才写入 pending，并广播同一条
        KV[("s2", ini._PENDING_KEY)] = ini._encode_message(msg)
        ini._notify_subscribers("s2", msg)
        frame = await task
        deleted = ("s2", ini._PENDING_KEY) not in KV
        await gen.aclose()
    check("订阅帧内容正确", "实时推送的" in frame, repr(frame[:50]))
    check("匹配时 pending 在订阅分支被删除", deleted, str(KV))


async def test_subscriber_message_keeps_different_pending():
    """KV 里的 pending 与推送消息不同 → 不能删（可能是另一条真实待投递）。"""
    KV.clear()
    other = ini._encode_message(ini._message("别人的消息"))
    KV[("s3", ini._PENDING_KEY)] = other
    msg = ini._message("新推送的")
    p1, p2, p3 = _patched_kv()
    with p1, p2, p3:
        gen = ini.sse_event_stream("s3")
        try:
            first = await gen.__anext__()  # 首帧会取走 pending 并删掉
            # 重新放一条不同的 pending，模拟首帧之后又有新消息入队
            KV[("s3", ini._PENDING_KEY)] = other
            ini._notify_subscribers("s3", msg)
            second = await gen.__anext__()
        finally:
            await gen.aclose()
    check("首帧推出旧 pending", "别人的消息" in first, repr(first[:50]))
    check("订阅帧推出新消息", "新推送的" in second, repr(second[:50]))
    check("内容不同时不删 pending", KV.get(("s3", ini._PENDING_KEY)) == other, str(KV))


async def test_heartbeat_and_poll_frames():
    """等不到订阅消息时，按时间阈值发兜底轮询帧与心跳帧。

    关键：pending 必须在**兜底轮询那一步之前**才写入，否则首帧就把它取走，
    测到的其实是首帧而不是轮询分支。
    """
    KV.clear()  # 首帧无 pending
    polled = {}

    def fake_wait_for(aw, timeout):
        """模拟超时；在超时后写入 pending，让兜底轮询能取到它。"""
        if inspect.iscoroutine(aw):
            aw.close()
        if "done" not in polled:
            KV[("s4", ini._PENDING_KEY)] = ini._encode_message(ini._message("兜底取到的"))
            polled["done"] = True
        raise asyncio.TimeoutError

    seq = [0.0, 0.0, 999.0]  # last_poll=0, last_beat=0, 循环内 now=999 → 两个阈值都触发
    p1, p2, p3 = _patched_kv()
    with p1, p2, p3, \
         patch("backend.core.initiative.time.monotonic", side_effect=seq), \
         patch("backend.core.initiative.asyncio.wait_for", new=fake_wait_for):
        gen = ini.sse_event_stream("s4")
        try:
            f1 = await gen.__anext__()
            f2 = await gen.__anext__()
        finally:
            await gen.aclose()
    check("兜底轮询帧来自轮询分支而非首帧",
          f1.startswith("event: initiative\ndata: ") and "兜底取到的" in f1, repr(f1[:60]))
    check("心跳帧格式正确", f2 == ": keepalive\n\n", repr(f2))


async def test_aclose_unsubscribes():
    """生成器关闭后必须退订，订阅表不能残留。"""
    KV.clear()
    captured = {}
    real_subscribe = ini.subscribe

    def spy_subscribe(uid):
        q = real_subscribe(uid)
        captured["q"] = q
        return q

    p1, p2, p3 = _patched_kv()
    with p1, p2, p3, patch.object(ini, "subscribe", spy_subscribe):
        gen = ini.sse_event_stream("s5")
        task = asyncio.ensure_future(gen.__anext__())
        # 等生成器执行到 subscribe 并卡在 q.get()
        for _ in range(100):
            if "q" in captured:
                break
            await asyncio.sleep(0.01)
        subscribed = "s5" in ini._SUBSCRIBERS and len(ini._SUBSCRIBERS["s5"]) == 1
        # 唤醒它，让它 yield 一帧后挂起（挂起状态才允许 aclose）
        captured["q"].put_nowait(ini._message("唤醒"))
        await task
        await gen.aclose()

    check("执行期间确实订阅了", subscribed, str({k: len(v) for k, v in ini._SUBSCRIBERS.items()}))
    check("aclose 后退订干净", "s5" not in ini._SUBSCRIBERS,
          str({k: len(v) for k, v in ini._SUBSCRIBERS.items()}))


async def main():
    await test_is_async_generator()
    await test_first_frame_from_pending()
    await test_subscriber_message_clears_matching_pending()
    await test_subscriber_message_keeps_different_pending()
    await test_heartbeat_and_poll_frames()
    await test_aclose_unsubscribes()
    print("\n=== initiative SSE 契约测试：全部通过 ===" if ok else "\n=== 有失败项 ===")
    if not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
