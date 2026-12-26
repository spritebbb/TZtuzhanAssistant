"""主动消息投递层：消息模型、待投递队列、会话落库、订阅广播、SSE 事件流。

从 core/initiative.py 抽出（刀 1）。**不含 `_deliver` 与 `_deliver_hook`** ——
那 13 行依赖门面上的 hook 标量，留在门面比搬出来再反向读更安全。

## 为什么内部调用都写 `ini.xxx`

原实现里，`_persist_proactive` 读 `_message`、`enqueue_proactive` 读 `_PENDING_KEY`
等等，都是**模块全局名字查找**。所以 `patch.object(initiative, "_message", ...)`
在原代码里能生效。搬迁之后若直接调本模块自己的同名符号，这些补丁会静默失效。

因此本模块每个函数先 `ini = _facade()`，对**所有**原先会经模块全局查找的名字
一律写成 `ini.xxx`（编解码、`_PENDING_KEY`、SSE 两个阈值都在内）。这样门面的
当前属性被读到，patch 语义与原实现一致。

`_facade()` 只在函数调用时执行，模块加载期不触发，避免循环导入。

⚠️ 门面对这些名字用**直接别名**而不是包装函数。理由不是"包装一定递归"——
包装只有在调用链绕回自身时才递归；真正的原因是别名不额外增加一层调用，
且实现内部已经统一走 `ini.xxx`，别名已足够让 patch 生效。

⚠️ 状态所有权：
- `_SUBSCRIBERS`（dict）留在门面，由 subscribe / unsubscribe / _notify_subscribers
  以参数接收同一对象操作，不在本模块另建一份。若建第二份，enqueue 会推进一张表、
  SSE 等另一张，实时消息永远送不到。
- `kv_get / kv_set / kv_del` 留在门面（`from .userdb import`），本模块经门面读。

⚠️ 时间与 asyncio：`patch("backend.core.initiative.time.monotonic")` 改的是共享
time 模块对象的属性，本模块 `import time` 拿到同一对象，补丁照样生效（已实测）。
但 `patch.object(initiative, "time", fake)` 这种**整体替换门面绑定**的做法不会传到
本模块——这一点与原实现的差别仅在于原实现是直接 `time.monotonic()`；本模块同样
直接用它，故行为一致。

⚠️ sse_event_stream 必须是**异步生成器**。门面包装时用了 `async for` 转发 +
`finally: await inner.aclose()`；只写裸转发的话，外层 aclose() 不会立即关闭内层，
退订会被推迟到两轮事件循环之后，违背"关闭后订阅表立即清空"的契约。
已知差异：`athrow()` 不会被 `async for` 转发给内层（原生生成器协议边缘），
当前唯一消费方 api/initiative.py 用 StreamingResponse，不使用 athrow。
"""
import asyncio
import json
import time
from typing import TypedDict

from .deferred import module as _deferred_module
from .log import logger


def _facade():
    """运行时取门面模块；只在函数调用时执行，不在模块加载时执行。

    Slice 1.5b-1：门面 ``initiative.py`` 在导入期就把本模块拉起来，本模块若反向
    ``from . import initiative`` 就是「门面 ↔ 实现」的 2-环（6 个子模块各一条）。
    这里按名惰性取：运行时解析、跟着 ``patch.object(initiative, ...)`` 走，
    静态依赖图里不留这条边。
    """
    return _deferred_module("initiative")


class ProactiveMessage(TypedDict):
    text: str
    image: str | None


def _message(text: str, image: str | None = None) -> ProactiveMessage:
    return {"text": text, "image": image or None}


def _decode_message(raw: str | None) -> ProactiveMessage | None:
    """兼容旧版 kv 里的纯文本和新版 JSON 消息。"""
    ini = _facade()
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return ini._message(raw)
    if not isinstance(data, dict) or not str(data.get("text", "")).strip():
        return ini._message(raw)
    return ini._message(
        str(data["text"]), str(data["image"]) if data.get("image") else None
    )


def _encode_message(message: ProactiveMessage) -> str:
    return json.dumps(message, ensure_ascii=False, separators=(",", ":"))


# ---- 待投递队列（离线消息不丢失）----
_PENDING_KEY = "initiative:pending"


def _safe_proactive_message(message: ProactiveMessage) -> ProactiveMessage | None:
    """检查主动消息最终文字；图片字段原样保留。"""
    ini = _facade()
    from .output_hygiene import HygieneContext, protect_visible_text

    result = protect_visible_text(
        message.get("text", ""),
        context=HygieneContext(kind="proactive", source_namespace="initiative"),
        fallback="刚才那句话没组织好，等我想清楚再来找你。",
    )
    return ini._message(result.text, message.get("image")) if result.text else None


async def _persist_proactive(
    user_id: str,
    text: str,
    *,
    image: str | None = None,
    epoch: int | None = None,
) -> bool:
    """把主动消息写入当前会话的 messages 表（真正持久化 + 幂等）。

    ⚠️ 底层 `append_proactive_message` 幂等去重时会返回 False，但本函数**仍返回 True**
    ——既有行为，不要"简化"成透传返回值，否则正常去重会被当成投递失败。
    """
    ini = _facade()
    safe = ini._safe_proactive_message(ini._message(text, image))
    if safe is None:
        return False
    text, image = safe["text"], safe["image"]
    try:
        from ..session import store as _store
        from .reset import ResetSuperseded, reset_epoch, user_write_guard

        write_epoch = reset_epoch() if epoch is None else epoch
        async with user_write_guard(write_epoch):
            await _store.append_proactive_message(_store.CURRENT_SESSION_ID, text, image)
        return True
    except ResetSuperseded:
        return False
    except Exception as e:
        logger.warning("[主动性] 主动消息落库失败: {}", e)
        return False


async def enqueue_proactive(
    user_id: str,
    text: str,
    *,
    image: str | None = None,
    epoch: int | None = None,
) -> bool:
    """把一条主动消息放入待投递队列（持久化，跨重启不丢）。"""
    ini = _facade()
    from .reset import epoch_is_current, reset_epoch

    write_epoch = reset_epoch() if epoch is None else epoch
    if not epoch_is_current(write_epoch):
        return False
    message = ini._safe_proactive_message(ini._message(text, image))
    if message is None:
        return False
    text = message["text"]
    encoded = ini._encode_message(message)
    ini.kv_set(user_id, ini._PENDING_KEY, encoded)
    if not await ini._persist_proactive(user_id, text, image=image, epoch=write_epoch):
        # ⚠️ 条件删除：只有 KV 里仍是自己写的这条才删。无条件 kv_del 会删掉
        # 并发写入的另一条真实 pending，造成消息丢失。
        if ini.kv_get(user_id, ini._PENDING_KEY) == encoded:
            ini.kv_del(user_id, ini._PENDING_KEY)
        return False
    ini._notify_subscribers(user_id, message)
    return True


def dequeue_proactive(user_id: str) -> str | None:
    """兼容旧调用：取出消息后只返回文字。"""
    ini = _facade()
    message = ini.dequeue_proactive_message(user_id)
    return message["text"] if message else None


def dequeue_proactive_message(user_id: str) -> ProactiveMessage | None:
    """取出并删除完整主动消息（文字 + 可选图片）。"""
    ini = _facade()
    message = ini._decode_message(ini.kv_get(user_id, ini._PENDING_KEY))
    if message is None:
        return None
    ini.kv_del(user_id, ini._PENDING_KEY)
    return message


# ---- SSE 发布订阅 ----
# 注意：订阅表本体留在门面（initiative._SUBSCRIBERS），本模块通过参数操作同一对象。


def subscribe(user_id: str, subscribers: dict) -> asyncio.Queue:
    """SSE 连接订阅某 user 的主动消息，返回一个队列。"""
    q: asyncio.Queue = asyncio.Queue(maxsize=8)
    subscribers.setdefault(user_id, set()).add(q)
    return q


def unsubscribe(user_id: str, q: asyncio.Queue, subscribers: dict) -> None:
    """SSE 连接断开时取消订阅。"""
    subs = subscribers.get(user_id)
    if subs:
        subs.discard(q)
        if not subs:
            subscribers.pop(user_id, None)


def _notify_subscribers(user_id: str, message: ProactiveMessage, subscribers: dict) -> None:
    """入队时广播：唤醒所有订阅该 user 的 SSE 连接。"""
    subs = subscribers.get(user_id)
    if not subs:
        return
    for q in list(subs):
        try:
            q.put_nowait(message)
        except asyncio.QueueFull:
            pass  # 连接积压则丢弃（原实现注释写"下一条会覆盖"，实际是丢弃新消息）


# SSE 长连接：服务端推送的「心跳 + 主动消息」事件流。
_SSE_HEARTBEAT_SEC = 15
_SSE_QUEUE_POLL_SEC = 10


async def sse_event_stream(user_id: str):
    """SSE 事件流：订阅主动消息推送 + 心跳保活。

    ⚠️ 必须是异步生成器。门面包装用 async for 转发 + finally aclose 内层，
    否则外层关闭不会立即触发这里的 finally（退订会延后两轮事件循环）。
    """
    ini = _facade()
    q = ini.subscribe(user_id)
    try:
        # 首帧：立即清一次队列，把已有的待投递消息秒级送达
        pending = ini.dequeue_proactive_message(user_id)
        if pending:
            yield f"event: initiative\ndata: {json.dumps(pending, ensure_ascii=False)}\n\n"

        last_poll = time.monotonic()
        last_beat = time.monotonic()
        while True:
            try:
                message = await asyncio.wait_for(q.get(), timeout=1.0)
                # 入队同时写了持久化 pending。实时队列已投递成功时，仅在内容仍
                # 匹配的情况下清除 pending，避免 10 秒兜底轮询把同一条再发一遍。
                if ini._decode_message(ini.kv_get(user_id, ini._PENDING_KEY)) == message:
                    ini.kv_del(user_id, ini._PENDING_KEY)
                yield f"event: initiative\ndata: {json.dumps(message, ensure_ascii=False)}\n\n"
                continue
            except asyncio.TimeoutError:
                pass

            now = time.monotonic()
            if now - last_poll >= ini._SSE_QUEUE_POLL_SEC:
                last_poll = now
                pending = ini.dequeue_proactive_message(user_id)
                if pending:
                    yield f"event: initiative\ndata: {json.dumps(pending, ensure_ascii=False)}\n\n"
            if now - last_beat >= ini._SSE_HEARTBEAT_SEC:
                last_beat = now
                yield ": keepalive\n\n"
    finally:
        ini.unsubscribe(user_id, q)
