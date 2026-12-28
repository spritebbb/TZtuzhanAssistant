# -*- coding: utf-8 -*-
"""关键修复回归：工具失败、SSRF、确认淘汰、LAN GET 鉴权与输入上限。"""
from __future__ import annotations

import asyncio
import os
import socket
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# 本文件被 pytest 收集时，不得改动父进程环境、也不得在收集期初始化应用：
# app / TestClient 等一律改到使用处惰性导入，本块只在直接执行脚本时配置轻量测试环境。
if __name__ == "__main__":
    os.environ["MEMORY_EMBED_FORCE"] = "1"
    os.environ["MEMORY_V2"] = "0"
    os.environ["MEMORY_MEM0"] = "0"
    os.environ["MOOD_CITY"] = ""


async def _tool_checks() -> None:
    from backend.tools.base import FunctionTool, tool_failure

    expected = FunctionTool("expected", "", lambda: tool_failure("no"), is_async=False)
    result = await expected.execute({})
    assert result.ok is False and result.error == "no"

    def broken():
        return None + 1

    internal = FunctionTool("broken", "", broken, is_async=False)
    result = await internal.execute({})
    assert result.ok is False and result.error.startswith("TypeError:")


def _ssrf_checks() -> None:
    from backend.tools.safety import resolve_public_url

    mixed = [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 80)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80)),
    ]
    with patch("socket.getaddrinfo", return_value=mixed):
        ok, error, resolved = resolve_public_url("http://example.test/x")
    assert ok is False and "内网" in error and resolved is None

    public = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
    with patch("socket.getaddrinfo", return_value=public):
        ok, error, resolved = resolve_public_url("https://example.test/x")
    assert ok is True and not error and resolved == "93.184.216.34"


async def _confirm_eviction_check() -> None:
    from backend.tools.confirm import ConfirmService

    old = ConfirmService._PENDING_MAX
    ConfirmService._PENDING_MAX = 1
    first = {"event": asyncio.Event(), "decision": None, "ts": 0}
    ConfirmService._pending = {"old": first}
    try:
        ConfirmService._gc_pending_locked(60)
        assert first["event"].is_set() and first["decision"] == "deny"
    finally:
        ConfirmService._pending = {}
        ConfirmService._PENDING_MAX = old


async def _chat_cancel_check() -> None:
    from backend.api import chat as chat_api

    task = asyncio.create_task(asyncio.sleep(60))
    key = (chat_api._user_id(""), "cancel-me")
    chat_api._bg_by_request[key] = task
    response = await chat_api.api_chat_cancel("cancel-me")
    assert response == {"ok": True}
    await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()
    chat_api._bg_by_request.pop(key, None)


def _http_checks() -> None:
    from fastapi.testclient import TestClient

    from backend.app import app

    # 通过替换鉴权判定验证敏感 GET 确实进入统一中间件；健康探针保持公开。
    with patch("backend.tools.safety.remote_token_ok_by_peer", return_value=False) as auth:
        with TestClient(app) as client:
            assert client.get("/api/meta").status_code == 403
            assert auth.called
            auth.reset_mock()
            assert client.get("/api/health").status_code == 200
            assert not auth.called
    with TestClient(app) as client:
        assert client.post("/api/chat", data={"text": "x" * 20_001}).status_code == 413

    # Prune-1：/api/remote/task（远程任务入口）随 remote 路由整片下线，body-token
    # 协议不再存在；这里只保留「按需路由不得残留」这一条负向断言。
    assert not any(getattr(r, "path", "") == "/api/remote/task" for r in app.routes), (
        "/api/remote/task 已随 Prune-1 下线，不应再挂载"
    )

    # reset 恰好发生在最终 bot 消息落库时，也必须给 SSE 一个终止帧。
    from backend.core.reset import ResetSuperseded
    writes = 0

    @asynccontextmanager
    async def reset_between_writes(_epoch):
        nonlocal writes
        writes += 1
        if writes > 1:
            raise ResetSuperseded("test reset")
        yield

    async def completed_process(*_args, **_kwargs):
        return "reply"

    with (
        patch("backend.core.reset.user_write_guard", reset_between_writes),
        patch("backend.api.chat.process", new=completed_process),
    ):
        with TestClient(app) as client:
            response = client.post("/api/chat", data={"text": "reset race"})
            assert response.status_code == 200
            assert '"error": "请求因重置而取消"' in response.text

    async def failed_reset():
        return {"ok": False, "failures": ["vector failed"]}

    with patch("backend.core.reset.reset_everything", failed_reset):
        with TestClient(app) as client:
            assert client.post("/api/user/reset").status_code == 500


def main() -> None:
    asyncio.run(_tool_checks())
    _ssrf_checks()
    asyncio.run(_confirm_eviction_check())
    asyncio.run(_chat_cancel_check())
    _http_checks()
    print("[OK] security regressions")


def test_main() -> None:
    """原生入口：验证工具失败、SSRF 拦截、确认淘汰、远程任务取消、LAN 鉴权与输入上限。"""
    main()


if __name__ == "__main__":
    main()
