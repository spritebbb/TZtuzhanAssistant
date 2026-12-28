# -*- coding: utf-8 -*-
"""SSE 流式对话接口。"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import AsyncGenerator

from fastapi import APIRouter, Form, Request
from fastapi.responses import JSONResponse, StreamingResponse

from ..core.log import logger
from ..core.pipeline import process
from ..core.current_user import current_user_id
from ..session.store import CURRENT_SESSION_ID, get_messages, save_chat_message
from ._schemas import ChatFeedbackResponse, OkResponse

# 公共会话 id 保持 current；数据层按当前人格映射到独立用户命名空间。
def _user_id(session_id: str) -> str:
    from ..core.persona_profiles import active_user_id

    return active_user_id()

router = APIRouter(prefix="/api", tags=["chat"])

# 后台生成任务的强引用集合：asyncio.create_task 返回的 Task 若无强引用，
# 可能在任意 await 点被 GC 回收导致 _runner 被静默取消（回复不落库）。
# 与 pipeline._memory_tasks / agent._agent_bg_tasks 同一做法。
_bg_tasks: set[asyncio.Task] = set()
_bg_by_request: dict[tuple[str, str], asyncio.Task] = {}

_MAX_TEXT_LENGTH = 20_000
_MAX_IMAGE_REF_LENGTH = 1_024


def _sse(obj: dict) -> str:
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


def _done(reply: str, reply_id: int = 0) -> str:
    return _sse({"done": reply, **({"reply_id": reply_id} if reply_id else {})})


def _replay_response(message: dict) -> StreamingResponse:
    # Only replay final presentation data, never tool/confirmation events.
    async def frames():
        if "error" in message:
            yield _sse({"error": message["error"], "reply_id": message["id"]})
            return
        if message.get("image"):
            yield _sse({"image_url": message["image"]})
        if message.get("explanation"):
            yield _sse({"explanation": message["explanation"]})
        yield _done(message["content"], message.get("id", 0))

    return StreamingResponse(frames(), media_type="text/event-stream")


@router.post("/chat", response_class=StreamingResponse, response_model=None)
async def api_chat(
    request: Request,
    text: str = Form(""),
    session_id: str = Form(""),
    mock: bool = Form(False),
    image: str = Form(""),
    request_id: str = Form(""),
    ephemeral: bool = Form(False),
    regenerate: bool = Form(False),
    replace_reply_id: int = Form(0),
):
    """SSE 流式对话：逐字推送 data: {"piece": "..."}，结束时发 {"done": "完整回复"}。

    单一会话模式：session_id 固定为 'current'。不传则自动使用固定会话；
    传了则校验是否为 'current'，其余 id 一律视为不存在。

    ephemeral=true 或文本明确表达“陪我说完但别记住”时，本轮只通过 SSE 暂时展示，
    不写 sessions、对话记忆、画像、日记或关系状态。

    同一次传输重试沿用 request_id。重复请求取回已保存结果，处理未完成时返回 409。
    regenerate=true 使用新的 request_id 和末条回复的 replace_reply_id，成功后才替换原回复。
    兼容末条为 user 的旧请求。与 ephemeral 互斥。

    可选 image：识图等场景下 user 消息附带的图片 URL（已落盘的 /api/images/...），
    会随 user 消息一起持久化，保证刷新/归档后仍能看到原图。
    """
    text = text.strip()
    if replace_reply_id < 0 or (replace_reply_id and not regenerate):
        return JSONResponse({"ok": False, "error": "无效的替换目标"}, status_code=400)
    if regenerate and image:
        return JSONResponse({"ok": False, "error": "重新生成不支持附带图片"}, status_code=400)
    if not text and not regenerate:
        return JSONResponse({"ok": False, "error": "消息为空"}, status_code=400)
    if len(text) > _MAX_TEXT_LENGTH:
        return JSONResponse({"ok": False, "error": "消息过长"}, status_code=413)
    if len(image) > _MAX_IMAGE_REF_LENGTH:
        return JSONResponse({"ok": False, "error": "图片引用过长"}, status_code=413)
    from ..core.privacy import is_ephemeral_request

    ephemeral = is_ephemeral_request(text, explicit=ephemeral)
    if regenerate and ephemeral:
        return JSONResponse({"ok": False, "error": "重新生成不支持临时模式"}, status_code=400)
    uid = _user_id(session_id)
    from ..core.reset import ResetSuperseded, reset_epoch, reset_in_progress, user_write_guard
    if reset_in_progress():
        return JSONResponse({"ok": False, "error": "正在重置，请稍后再试"}, status_code=409)
    request_epoch = reset_epoch()

    # 单一会话：无 session_id 时落到固定会话 'current'（首次写入时 store 已保证存在）
    if not session_id:
        session_id = CURRENT_SESSION_ID

    if session_id != CURRENT_SESSION_ID:
        return JSONResponse({"ok": False, "error": "会话不存在，请刷新页面"}, status_code=404)
    from ..core.persona_profiles import session_storage_id
    from ..core.chat_requests import Receipt, RequestConflict
    from ..core.session_turns import Source, request_source

    session_id = session_storage_id(session_id, profile_id=uid.partition("::persona::")[2] or "default")
    receipt = None
    source = None
    if not ephemeral:
        try:
            # Serialize admission (including reservation) only, never the model call.
            async with user_write_guard(request_epoch):
                if request_id:
                    receipt = Receipt.for_request(uid, request_id, regenerate, replace_reply_id, mock)
                    previous = await receipt.replay(session_id, text, image)
                    if previous is not None:
                        return _replay_response(previous)

                if regenerate:
                    msgs = await get_messages(session_id, with_ids=True, resolved=True, tail_only=True)
                    if msgs is None:
                        return JSONResponse({"ok": False, "error": "会话不存在，请刷新页面"}, status_code=404)
                    if replace_reply_id:
                        if (len(msgs) < 2 or msgs[-1]["id"] != replace_reply_id
                                or msgs[-1]["role"] != "bot" or msgs[-1].get("image")):
                            raise RequestConflict("原回复已变化，请刷新会话")
                        original = msgs[-2]
                    else:
                        # Compatibility for a legacy client that already truncated the answer.
                        original = msgs[-1] if msgs else None
                    if not original or original["role"] != "user":
                        return JSONResponse({"ok": False, "error": "最后一条不是你的消息，无法重新生成"},
                                            status_code=400)
                    text = str(original.get("content") or "").strip()
                    if not text or original.get("image") or is_ephemeral_request(text):
                        return JSONResponse({"ok": False, "error": "原消息不支持重新生成"}, status_code=400)
                    from ..core.userdb import kv_get, kv_set

                    now_ts = time.time()
                    last = kv_get(uid, "chat:regen_last_at")
                    if last and now_ts - float(last) < 60:
                        return JSONResponse({"ok": False, "error": "刚刚才重新生成过，稍等一下再试"},
                                            status_code=429)
                    kv_set(uid, "chat:regen_last_at", str(now_ts))
                if receipt:
                    receipt.reserve()
                if not regenerate:
                    original = {"role": "user", "content": text, "ts": time.time()}
                    if image:
                        original["image"] = image
                    original["id"] = await save_chat_message(session_id, original)
                source = Source(uid, session_id, original["ts"], original["id"],
                                replace_id=replace_reply_id, regenerate=regenerate)
        except RequestConflict as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)
        except ResetSuperseded:
            return JSONResponse({"ok": False, "error": "请求因重置而取消"}, status_code=409)

    q: asyncio.Queue = asyncio.Queue()
    # 共享状态：在 _runner（后台任务）和 SSE 生成器之间传递
    _state: dict = {"pending_img": None, "explanation": None}
    # 累积流式已推送的文本片段（不含控制标记 \x00...\x00）：供 _cb 追加、_runner 在
    # 流式中途失败时落库「已生成的部分回复」，避免刷新/归档后这段内容丢失。
    _partial: list[str] = []
    _tool_started_at: dict[str, list[float]] = {}

    async def _cb(piece: str) -> None:
        # 控制字符包裹的标记（\x00RESET\x00 / \x00IMAGESTART\x00）只用于前端指令，
        # 不计入「已生成的回复正文」；真正的文本片段才累积，供流式中途失败时落库。
        if piece == "\x00RESET\x00":
            _partial.clear()
        elif not (isinstance(piece, str) and piece.startswith("\x00") and piece.endswith("\x00")):
            _partial.append(piece)
        await q.put(piece)

    async def _image_cb(local_path: str) -> None:
        # 生图成功：把本地路径转成 Web URL 推给前端（前端据此渲染 <img>）
        name = Path(local_path).name
        url = f"/api/images/{name}"
        _state["pending_img"] = url
        await q.put(("__image__", url))

    async def _progress_cb(event: dict) -> None:
        # 工具循环阶段进展：把事件透传给前端（前端气泡显示「正在思考/调用 XX」）
        kind = str(event.get("type") or "")
        name = str(event.get("name") or "")
        if kind == "tool" and name:
            _tool_started_at.setdefault(name, []).append(time.monotonic())
        elif kind == "tool_done" and name:
            starts = _tool_started_at.get(name) or []
            started = starts.pop() if starts else None
            elapsed_ms = (time.monotonic() - started) * 1000 if started is not None else None
        await q.put(("__tool__", event))

    async def _explain_cb(snapshot: dict) -> None:
        _state["explanation"] = snapshot
        await q.put(("__explanation__", snapshot))

    async def _failure(note: str, partial: str = "") -> None:
        # A preview never supersedes a saved answer. On the first attempt,
        # keep any partial output and the failure notice in one retryable row.
        row_id = 0
        if _state.get("reply_saved"):
            # The answer is already visible in the session. A failed receipt
            # update must not append a second (error) answer to the same turn.
            note = "回复已保存，请刷新会话确认"
        elif source is not None and not replace_reply_id:
            try:
                async with user_write_guard(request_epoch):
                    body = f"{partial}\n{note}" if partial else note
                    message = {"role": "bot", "content": body, "ts": time.time()}
                    if partial and _state.get("pending_img"):
                        message["image"] = _state["pending_img"]
                    row_id = await save_chat_message(session_id, message)
                    if receipt:
                        receipt.finish(source.row_id, row_id, failed=True)
            except ResetSuperseded:
                note = "请求因重置而取消"
            except Exception:
                logger.exception("[chat] 错误提示落库失败")
        await q.put(("__error__", note, row_id))

    async def _runner() -> None:
        """后台生成任务：完成时自行持久化，不依赖 SSE 连接生命周期。"""
        # 设置当前会话的用户身份（工具/记忆/待办按此隔离）
        current_user_id.set(uid)
        request_source.set(source)
        # 设置当前会话的 SSE 推送器（供确认钩子把 confirm_request 推给前端）
        from ..tools.confirm import current_sse_push

        async def _push_event(event: dict) -> None:
            await q.put(("__confirm__", event))

        current_sse_push.set(_push_event)
        # _partial 在 api_chat 作用域定义，_cb 与 _runner 共享（流式片段累积 + 中途失败落库）
        # 总超时：process 内部虽有 LLM/子进程等各环节超时，但 to_thread 内的
        # 同步调用（embedding 下载/DNS 解析等）可能远超单环节超时，这里兜底，
        # 防止客户端断开后后台任务无限累积
        _PROCESS_TOTAL_TIMEOUT = 300
        try:
            from ..core.reset import epoch_is_current
            if not epoch_is_current(request_epoch):
                await q.put(("__error__", "请求因重置而取消"))
                return
            reply = await asyncio.wait_for(
                process(
                    uid, text, mock=mock, ephemeral=ephemeral, stream_cb=_cb,
                    image_cb=None if regenerate else _image_cb, progress_cb=_progress_cb, explain_cb=_explain_cb,
                ),
                timeout=_PROCESS_TOTAL_TIMEOUT,
            )
            if not epoch_is_current(request_epoch):
                await q.put(("__error__", "请求因重置而取消"))
                return
            answer_id = 0
            if source is not None:
                async with user_write_guard(request_epoch):
                    if reply:
                        bot_msg = {"role": "bot", "content": reply, "ts": time.time()}
                        if _state.get("pending_img"):
                            bot_msg["image"] = _state["pending_img"]
                        if _state.get("explanation"):
                            bot_msg["explanation"] = _state["explanation"]
                        answer_id = await save_chat_message(session_id, bot_msg, replace_id=replace_reply_id)
                        _state["reply_saved"] = True
                    elif replace_reply_id:
                        await q.put(("__error__", "没有生成新的回复，请稍后再试"))
                        return
                    if receipt:
                        receipt.finish(source.row_id, answer_id)
            await q.put(("__done__", reply, answer_id))
        except ResetSuperseded:
            # reset 可在 epoch 检查和落库之间开始。无论发生在哪个写入点，
            # SSE 都必须有终止帧，不能让前端永久等待 q.get()。
            await q.put(("__error__", "请求因重置而取消"))
        except asyncio.CancelledError:
            await _failure("（已停止）")
            raise
        except asyncio.TimeoutError:
            logger.warning("[chat] 处理超时（{}s）", _PROCESS_TOTAL_TIMEOUT)
            await _failure(f"处理超时（>{_PROCESS_TOTAL_TIMEOUT}s），请重试或换个说法")
        except Exception:
            logger.exception("[chat] 处理用户消息失败（会话 {}）", session_id)
            await _failure("回复生成中断，请重试", "".join(_partial).strip())
        finally:
            current_sse_push.set(None)

    async def sse() -> AsyncGenerator[str, None]:
        task = asyncio.create_task(_runner())
        _bg_tasks.add(task)
        task.add_done_callback(_bg_tasks.discard)
        if request_id:
            _bg_by_request[uid, request_id] = task
            def _drop_request(done: asyncio.Task) -> None:
                if _bg_by_request.get((uid, request_id)) is done:
                    _bg_by_request.pop((uid, request_id), None)
            task.add_done_callback(_drop_request)
        try:
            while True:
                item = await q.get()
                if isinstance(item, tuple) and item[0] == "__confirm__":
                    # 工具确认请求：转发给前端，用户批准后 POST /api/confirm
                    yield _sse({"confirm_request": item[1]})
                    continue
                if isinstance(item, tuple) and item[0] == "__image__":
                    yield _sse({"image_url": item[1]})
                    continue
                if isinstance(item, tuple) and item[0] == "__tool__":
                    # 工具循环进度事件：转发给前端展示「正在思考/调用 XX」
                    yield _sse({"tool": item[1]})
                    continue
                if isinstance(item, tuple) and item[0] == "__explanation__":
                    yield _sse({"explanation": item[1]})
                    continue
                if isinstance(item, tuple) and item[0] == "__done__":
                    yield _done(item[1], item[2] if request_id else 0)
                    break
                if isinstance(item, tuple) and item[0] == "__error__":
                    extra = {"reply_id": item[2]} if request_id and len(item) > 2 and item[2] else {}
                    yield _sse({"error": item[1], **extra})
                    break
                if item == "\x00RESET\x00":
                    # 重复回复重写：让前端清空当前气泡重新累积
                    yield _sse({"reset": True})
                    continue
                if item == "\x00IMAGESTART\x00":
                    # 生图开始：前端显示占位提示（生图较慢）
                    yield _sse({"image_start": True})
                    continue
                yield _sse({"piece": item})
        finally:
            # 客户端断开 / 生成器关闭：不 cancel 任务，
            # 让后台继续完成生成并持久化到原会话
            pass

    return StreamingResponse(sse(), media_type="text/event-stream")


@router.post("/chat/{request_id}/cancel", response_model=OkResponse)
async def api_chat_cancel(request_id: str):
    task = _bg_by_request.get((_user_id(""), request_id))
    if task is None or task.done():
        return JSONResponse({"ok": False, "error": "请求不存在或已结束"}, status_code=404)
    task.cancel()
    return {"ok": True}


@router.post("/chat/feedback", response_model=ChatFeedbackResponse)
async def api_chat_feedback(request: Request):
    """38项#32 整轮反馈：「这轮回答不好」→ reply_quality 学习候选。

    整轮方案（零 id 链路改造）：不收消息 id，服务端定位最近一轮
    （userdb messages 最近 assistant 行 + 其前 user 行）后走
    learning_pipeline.propose；候选先入账，确认权在用户（候选管理 UI），
    V1 确认后仅入档、不自动改行为参数。body 可选 {"reason": "≤80 字"}。
    """
    try:
        body = await request.json()
        body = body if isinstance(body, dict) else {}
    except Exception:
        body = {}
    reason = str(body.get("reason") or "").strip()[:80] or None
    uid = _user_id("")
    from ..core.learning_pipeline import LearningError, propose_reply_quality

    try:
        result = await asyncio.to_thread(propose_reply_quality, uid, reason=reason)
    except LearningError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=422)
    if not result.get("duplicate"):
        logger.info("[反馈] {} 标记整轮回复不佳（候选 #{}）", uid, result.get("id"))
    return {"ok": True, **result}
