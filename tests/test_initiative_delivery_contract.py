# -*- coding: utf-8 -*-
"""initiative 投递层契约测试（刀 0）。

目的：在把「消息模型 + 队列 + hook + 持久化 + SSE」迁到
initiative_delivery.py 之前，先锁死这些既有行为，迁移前后跑同一套断言。

覆盖的关键点（多数来自两轮审查点名）：
  1. _message / _encode_message / _decode_message 的往返与三种兼容路径
  2. _deliver：hook 未注册 / 净化失败 / **原地 clear+update** / hook 抛异常
  3. _persist_proactive：底层幂等去重返回 False 时，本函数仍返回 True
     （若迁移时"简化"成透传返回值，会把正常去重当投递失败）
  4. enqueue_proactive：KV 先写、再落库；落库失败**条件删除**（只删自己写的那条）
  5. enqueue_proactive：epoch 非当前直接拒绝，不写 KV
  6. subscribe / unsubscribe / 多订阅者广播 / QueueFull 静默丢弃
  7. dequeue_proactive_message：读到即删；空队列返回 None

注意：本文件只锁定既有行为，不修任何缺陷。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("TZTUZHAN_DATA_DIR", tempfile.mkdtemp(prefix="tztuzhan_test_delivery_"))
os.environ.setdefault("MEMORY_V2", "0")

from unittest.mock import patch  # noqa: E402

from backend.core import initiative as ini  # noqa: E402

ok = True


def check(name, cond, detail=""):
    global ok
    ok &= bool(cond)
    print(("OK   " if cond else "FAIL ") + name + (f"  {detail}" if detail else ""))


# ---------------------------------------------------------------- 1. 编解码
def test_codec():
    m = ini._message("你好")
    check("_message 无图时 image 为 None", m == {"text": "你好", "image": None}, str(m))
    m2 = ini._message("你好", "http://x/1.png")
    check("_message 带图", m2 == {"text": "你好", "image": "http://x/1.png"}, str(m2))
    m3 = ini._message("你好", "")
    check("_message 空串图归一为 None", m3["image"] is None, str(m3))

    enc = ini._encode_message(m2)
    check("_encode_message 紧凑且不转义中文", enc == '{"text":"你好","image":"http://x/1.png"}', enc)

    check("_decode_message(None) -> None", ini._decode_message(None) is None)
    check("_decode_message('') -> None", ini._decode_message("") is None)
    back = ini._decode_message(enc)
    check("编解码往返一致", back == m2, str(back))

    # 旧版纯文本（非 JSON）要当作 text 兼容
    legacy = ini._decode_message("一句老格式的话")
    check("非 JSON 旧文本兼容为 text", legacy == {"text": "一句老格式的话", "image": None}, str(legacy))
    # JSON 但不是 dict / text 为空，也要回落成原文
    check("JSON 数组回落为原文", ini._decode_message("[1,2]")["text"] == "[1,2]")
    check("JSON 但 text 为空回落为原文",
          ini._decode_message('{"text":"  "}')["text"] == '{"text":"  "}',
          str(ini._decode_message('{"text":"  "}')))
    # 去掉 image 空值
    check("decode 去空图", ini._decode_message('{"text":"hi","image":""}')["image"] is None)


# ---------------------------------------------------------------- 2. _deliver
async def test_deliver_hook_none():
    with patch.object(ini, "_deliver_hook", None):
        r = await ini._deliver("u1", ini._message("hi"))
    check("_deliver 无 hook 返回 False", r is False, str(r))


async def test_deliver_inplace_replace():
    """hook 收到净化后的消息，且**调用方持有的同一对象被原地修改**。"""
    seen = {}

    async def hook(uid, msg):
        seen["msg"] = dict(msg)
        return True

    original = ini._message("原始文本")
    holder = original
    with patch.object(ini, "_deliver_hook", hook), \
         patch.object(ini, "_safe_proactive_message", return_value=ini._message("净化后")):
        r = await ini._deliver("u1", original)
    check("_deliver 成功返回 True", r is True, str(r))
    check("hook 收到净化后的文本", seen["msg"]["text"] == "净化后", str(seen.get("msg")))
    check("同一对象被原地替换（不是返回新对象）",
          holder["text"] == "净化后" and holder is original, str(holder))


async def test_deliver_sanitize_none():
    with patch.object(ini, "_deliver_hook", AsyncMock(return_value=True)), \
         patch.object(ini, "_safe_proactive_message", return_value=None):
        r = await ini._deliver("u1", ini._message("x"))
    check("净化失败返回 False", r is False, str(r))


async def test_deliver_hook_raises():
    async def boom(uid, msg):
        raise RuntimeError("hook")

    with patch.object(ini, "_deliver_hook", boom), \
         patch.object(ini, "_safe_proactive_message", return_value=ini._message("ok")):
        r = await ini._deliver("u1", ini._message("x"))
    check("hook 抛异常被吞、返回 False", r is False, str(r))


# ---------------------------------------------------------------- 3. _persist_proactive
async def test_persist_ok_when_store_dedups():
    """底层幂等去重（append 返回 False）时，本函数**仍返回 True**。"""
    import backend.session.store as store_mod

    class _Guard:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *a):
            return False

    with patch.object(store_mod, "append_proactive_message", AsyncMock(return_value=False)), \
         patch("backend.core.reset.reset_epoch", return_value=1), \
         patch("backend.core.reset.user_write_guard", return_value=_Guard()):
        r = await ini._persist_proactive("u1", "内容", epoch=1)
    check("落库去重仍返回 True（既有行为）", r is True, str(r))


async def test_persist_reset_superseded():
    from backend.core.reset import ResetSuperseded

    with patch("backend.core.reset.reset_epoch", return_value=1), \
         patch("backend.core.reset.user_write_guard", side_effect=ResetSuperseded()):
        r = await ini._persist_proactive("u1", "内容", epoch=1)
    check("ResetSuperseded 返回 False", r is False, str(r))


async def test_persist_sanitize_none():
    with patch.object(ini, "_safe_proactive_message", return_value=None):
        r = await ini._persist_proactive("u1", "x")
    check("落库前净化失败返回 False", r is False, str(r))


# ---------------------------------------------------------------- 4/5. enqueue
async def test_enqueue_kv_before_persist_and_conditional_delete():
    ORDER = []
    stored = {}

    def fake_kv_set(uid, key, val):
        ORDER.append("kv_set")
        stored[(uid, key)] = val

    def fake_kv_get(uid, key):
        ORDER.append("kv_get")
        return stored.get((uid, key))

    def fake_kv_del(uid, key):
        ORDER.append("kv_del")
        stored.pop((uid, key), None)

    async def fail_persist(*a, **k):
        ORDER.append("persist_fail")
        return False

    with patch.object(ini, "kv_set", fake_kv_set), \
         patch.object(ini, "kv_get", fake_kv_get), \
         patch.object(ini, "kv_del", fake_kv_del), \
         patch.object(ini, "_persist_proactive", fail_persist), \
         patch("backend.core.reset.reset_epoch", return_value=1), \
         patch("backend.core.reset.epoch_is_current", return_value=True):
        r = await ini.enqueue_proactive("u1", "你好")
    check("落库失败时 enqueue 返回 False", r is False, str(r))
    check("先写 KV 再落库", ORDER[:2] == ["kv_set", "persist_fail"], str(ORDER))
    check("失败后条件删除自己的 pending", "kv_del" in ORDER and ("u1", ini._PENDING_KEY) not in stored, str(ORDER))


async def test_enqueue_does_not_delete_others_pending():
    """落库失败时，若 pending 已被别的请求覆盖，不能删掉别人的。"""
    stored = {("u1", ini._PENDING_KEY): "OTHER-MESSAGE"}

    with patch.object(ini, "kv_set", lambda u, k, v: None), \
         patch.object(ini, "kv_get", lambda u, k: stored.get((u, k))), \
         patch.object(ini, "kv_del", side_effect=lambda u, k: stored.pop((u, k), None)), \
         patch.object(ini, "_persist_proactive", AsyncMock(return_value=False)), \
         patch("backend.core.reset.reset_epoch", return_value=1), \
         patch("backend.core.reset.epoch_is_current", return_value=True):
        r = await ini.enqueue_proactive("u1", "你好")
    check("不删别人的 pending（避免真实消息丢失）",
          r is False and stored.get(("u1", ini._PENDING_KEY)) == "OTHER-MESSAGE", str(stored))


async def test_enqueue_rejects_stale_epoch():
    called = []

    with patch.object(ini, "kv_set", lambda *a: called.append("kv_set")), \
         patch("backend.core.reset.reset_epoch", return_value=1), \
         patch("backend.core.reset.epoch_is_current", return_value=False):
        r = await ini.enqueue_proactive("u1", "你好")
    check("epoch 非当前直接拒绝", r is False, str(r))
    check("拒绝时不写 KV", called == [], str(called))


async def test_enqueue_success_notifies():
    notified = []
    stored = {}

    def fake_set(u, k, v):
        stored[(u, k)] = v

    with patch.object(ini, "kv_set", fake_set), \
         patch.object(ini, "kv_get", lambda u, k: stored.get((u, k))), \
         patch.object(ini, "_persist_proactive", AsyncMock(return_value=True)), \
         patch.object(ini, "_notify_subscribers", lambda u, m: notified.append((u, dict(m)))), \
         patch("backend.core.reset.reset_epoch", return_value=1), \
         patch("backend.core.reset.epoch_is_current", return_value=True):
        r = await ini.enqueue_proactive("u1", "你好", image="i.png")
    check("成功后返回 True", r is True, str(r))
    check("成功后广播订阅者", len(notified) == 1 and notified[0][1]["text"] == "你好", str(notified))
    check("成功后 pending 留在 KV", ("u1", ini._PENDING_KEY) in stored, str(stored))


# ---------------------------------------------------------------- 6. 订阅广播
async def test_subscribe_broadcast_and_queuefull():
    q1 = ini.subscribe("sub-user")
    q2 = ini.subscribe("sub-user")
    try:
        with patch.object(ini, "_persist_proactive", AsyncMock(return_value=True)), \
             patch.object(ini, "kv_set", lambda *a: None), \
             patch.object(ini, "kv_get", lambda *a: None), \
             patch("backend.core.reset.reset_epoch", return_value=1), \
             patch("backend.core.reset.epoch_is_current", return_value=True):
            await ini.enqueue_proactive("sub-user", "广播一")
        check("多订阅者都收到", q1.qsize() == 1 and q2.qsize() == 1, f"{q1.qsize()}/{q2.qsize()}")

        # 灌满 q1（maxsize=8，已有 1 条广播，再补 7 条）后再来一条，只能静默丢弃
        while not q1.full():
            q1.put_nowait({"text": "fill", "image": None})
        check("q1 已满", q1.full(), str(q1.qsize()))
        ini._notify_subscribers("sub-user", ini._message("溢出"))
        check("QueueFull 静默丢弃不抛异常", q1.qsize() == 8, str(q1.qsize()))
        check("其它订阅者仍收到", q2.qsize() == 2, str(q2.qsize()))
    finally:
        ini.unsubscribe("sub-user", q1)
        ini.unsubscribe("sub-user", q2)
    check("退订后订阅表清空", "sub-user" not in ini._SUBSCRIBERS, str(ini._SUBSCRIBERS.keys()))


# ---------------------------------------------------------------- 7. dequeue
async def test_dequeue_reads_and_deletes():
    stored = {("d1", ini._PENDING_KEY): ini._encode_message(ini._message("待取"))}
    with patch.object(ini, "kv_get", lambda u, k: stored.get((u, k))), \
         patch.object(ini, "kv_del", side_effect=lambda u, k: stored.pop((u, k), None)):
        m = ini.dequeue_proactive_message("d1")
        m2 = ini.dequeue_proactive_message("d1")
    check("dequeue 返回完整消息", m == {"text": "待取", "image": None}, str(m))
    check("dequeue 读取即删除", ("d1", ini._PENDING_KEY) not in stored, str(stored))
    check("二次 dequeue 返回 None", m2 is None, str(m2))


async def main():
    test_codec()
    await test_deliver_hook_none()
    await test_deliver_inplace_replace()
    await test_deliver_sanitize_none()
    await test_deliver_hook_raises()
    await test_persist_ok_when_store_dedups()
    await test_persist_reset_superseded()
    await test_persist_sanitize_none()
    await test_enqueue_kv_before_persist_and_conditional_delete()
    await test_enqueue_does_not_delete_others_pending()
    await test_enqueue_rejects_stale_epoch()
    await test_enqueue_success_notifies()
    await test_subscribe_broadcast_and_queuefull()
    await test_dequeue_reads_and_deletes()
    print("\n=== initiative 投递层契约测试：全部通过 ===" if ok else "\n=== 有失败项 ===")
    if not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
