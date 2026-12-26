# -*- coding: utf-8 -*-
"""投递层的「门面补丁跟随」回归测试（刀 1 补充）。

背景：投递层从 initiative.py 迁到 initiative_delivery.py 之后，实现内部原先
是模块全局查找的名字（`_message` / `_encode_message` / `_decode_message` /
`_PENDING_KEY` / `_SSE_HEARTBEAT_SEC` / `_SSE_QUEUE_POLL_SEC`），必须改成经门面
读取，否则 `patch.object(initiative, "xxx", ...)` 会静默失效。

原本那两份契约测试**没有覆盖这些 patch**——GPT 审查指出后补的这一份。
每条都是「打补丁 → 若实现仍读本地符号则断言失败」的形态。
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
os.environ.setdefault("TZTUZHAN_DATA_DIR", tempfile.mkdtemp(prefix="tztuzhan_test_patch_"))
os.environ.setdefault("MEMORY_V2", "0")

from unittest.mock import patch  # noqa: E402

from backend.core import initiative as ini  # noqa: E402

ok = True
KV: dict = {}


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


def base_patches(*, persist=True, notify=True):
    """KV 全内存化 + reset/落库/广播放行，便于观察实现到底读的是谁。"""
    def kv_set(u, k, v):
        KV[(u, k)] = v

    def kv_get(u, k):
        return KV.get((u, k))

    def kv_del(u, k):
        KV.pop((u, k), None)

    async def do_persist(*a, **k):
        return persist

    def do_notify(u, m):
        KV[("__notified__", u)] = m

    parts = [
        patch.object(ini, "kv_set", kv_set),
        patch.object(ini, "kv_get", kv_get),
        patch.object(ini, "kv_del", kv_del),
        patch.object(ini, "_persist_proactive", do_persist),
        patch("backend.core.reset.reset_epoch", new=lambda: 1),
        patch("backend.core.reset.epoch_is_current", new=lambda e: True),
    ]
    if notify:
        parts.append(patch.object(ini, "_notify_subscribers", do_notify))
    return parts


# ---------------------------------------------------------------- 编解码与键
async def test_message_patch_followed():
    """patch 门面的 _message，enqueue 内部必须用替身。"""
    KV.clear()
    sentinel = {"text": "PATCHED-BY-FACADE", "image": None}
    with Ctx(base_patches() + [
        patch.object(ini, "_message", lambda t, i=None: dict(sentinel)),
        patch.object(ini, "_safe_proactive_message", lambda m: dict(m)),
    ]):
        r = await ini.enqueue_proactive("u1", "原始文本")
    stored = KV.get(("u1", ini._PENDING_KEY))
    payload = json.loads(stored) if stored else {}
    check("enqueue 返回成功", r is True, str(r))
    check("_message 补丁在 enqueue 内生效", payload.get("text") == "PATCHED-BY-FACADE", str(payload))


async def test_encode_patch_followed():
    """patch 门面的 _encode_message，写入 KV 的内容必须用替身。"""
    KV.clear()
    with Ctx(base_patches() + [
        patch.object(ini, "_encode_message", lambda m: "ENCODED-MARKER"),
    ]):
        await ini.enqueue_proactive("u2", "任意")
    check("_encode_message 补丁生效",
          KV.get(("u2", ini._PENDING_KEY)) == "ENCODED-MARKER",
          str(KV.get(("u2", ini._PENDING_KEY))))


async def test_pending_key_patch_followed():
    """patch 门面的 _PENDING_KEY，读写必须落在新键上。"""
    KV.clear()
    with Ctx(base_patches()):
        with patch.object(ini, "_PENDING_KEY", "custom:pending"):
            await ini.enqueue_proactive("u3", "任意")
            wrote_custom = ("u3", "custom:pending") in KV
            wrote_default = ("u3", "initiative:pending") in KV
            m = ini.dequeue_proactive_message("u3")
            read_back = m is not None
    check("写入落在补丁后的键上", wrote_custom, str(list(KV.keys())))
    check("没有写到原键", not wrote_default, str(list(KV.keys())))
    check("读取也跟随补丁后的键", read_back, str(m))


async def test_decode_patch_followed():
    """patch 门面的 _decode_message，出队必须用替身。"""
    KV.clear()
    KV[("u4", ini._PENDING_KEY)] = "whatever"
    with Ctx(base_patches() + [
        patch.object(ini, "_decode_message", lambda raw: {"text": "DECODED-BY-FACADE", "image": None}),
    ]):
        m = ini.dequeue_proactive_message("u4")
    check("_decode_message 补丁在出队内生效",
          m == {"text": "DECODED-BY-FACADE", "image": None}, str(m))


async def test_safe_patch_followed_in_persist():
    """patch 门面的 _safe_proactive_message，落库路径必须用替身。"""
    seen = {}

    async def fake_persist(uid, text, image=None, epoch=None):
        seen["text"] = text
        return True

    with Ctx([
        patch.object(ini, "kv_set", lambda *a: None),
        patch.object(ini, "kv_get", lambda *a: None),
        patch.object(ini, "_persist_proactive", fake_persist),
        patch.object(ini, "_notify_subscribers", lambda *a: None),
        patch("backend.core.reset.reset_epoch", new=lambda: 1),
        patch("backend.core.reset.epoch_is_current", new=lambda e: True),
        patch.object(ini, "_safe_proactive_message",
                     lambda m: {"text": "SAFE-REPLACED", "image": None}),
    ]):
        await ini.enqueue_proactive("u5", "任意")
    check("净化补丁生效（落库拿到替身文本）", seen.get("text") == "SAFE-REPLACED", str(seen))


# ---------------------------------------------------------------- SSE 阈值
async def test_sse_heartbeat_threshold_followed():
    """patch 门面的 _SSE_HEARTBEAT_SEC，SSE 必须跟随（否则拿不到心跳帧）。"""
    KV.clear()
    polled = {"n": 0}

    def fake_wait_for(aw, timeout):
        if inspect.iscoroutine(aw):
            aw.close()
        polled["n"] += 1
        if polled["n"] > 3:
            raise StopAsyncIteration
        raise asyncio.TimeoutError

    seq = [0.0, 0.0, 5.0, 5.0, 5.0, 5.0]
    with Ctx(base_patches()), \
         patch.object(ini, "_SSE_HEARTBEAT_SEC", 0), \
         patch.object(ini, "_SSE_QUEUE_POLL_SEC", 99999), \
         patch("backend.core.initiative.time.monotonic", side_effect=seq), \
         patch("backend.core.initiative.asyncio.wait_for", new=fake_wait_for):
        gen = ini.sse_event_stream("s1")
        try:
            frame = await gen.__anext__()
        finally:
            await gen.aclose()
    check("心跳阈值补丁生效（0 秒即发心跳）", frame == ": keepalive\n\n", repr(frame))


async def test_sse_poll_threshold_followed():
    """patch 门面的 _SSE_QUEUE_POLL_SEC，轮询分支必须跟随。"""
    KV.clear()
    polled = {"n": 0}

    def fake_wait_for(aw, timeout):
        if inspect.iscoroutine(aw):
            aw.close()
        polled["n"] += 1
        if polled["n"] == 1:
            KV[("s2", ini._PENDING_KEY)] = json.dumps({"text": "轮询取到", "image": None})
        raise asyncio.TimeoutError

    seq = [0.0, 0.0, 5.0]
    with Ctx(base_patches()), \
         patch.object(ini, "_SSE_QUEUE_POLL_SEC", 0), \
         patch.object(ini, "_SSE_HEARTBEAT_SEC", 99999), \
         patch("backend.core.initiative.time.monotonic", side_effect=seq), \
         patch("backend.core.initiative.asyncio.wait_for", new=fake_wait_for):
        gen = ini.sse_event_stream("s2")
        try:
            frame = await gen.__anext__()
        finally:
            await gen.aclose()
    check("轮询阈值补丁生效（0 秒即轮询）", "轮询取到" in frame, repr(frame))


async def main():
    await test_message_patch_followed()
    await test_encode_patch_followed()
    await test_pending_key_patch_followed()
    await test_decode_patch_followed()
    await test_safe_patch_followed_in_persist()
    await test_sse_heartbeat_threshold_followed()
    await test_sse_poll_threshold_followed()
    print("\n=== 投递层门面补丁跟随测试：全部通过 ===" if ok else "\n=== 有失败项 ===")
    if not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
