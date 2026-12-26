# -*- coding: utf-8 -*-
"""stdio → Streamable HTTP 桥：把任意 stdio MCP 服务器接进菟菚。

为什么需要它：生态里大多数 MCP 服务器（含 Playwright MCP 默认模式）只讲
**stdio**（子进程 stdin/stdout 上的换行分隔 JSON-RPC），而菟菚的 MCP 客户端
讲标准 **Streamable HTTP**。本桥把两者接起来，不改动服务器本身。

用法（在项目根目录）：

    .venv/Scripts/python.exe -m backend.tools.mcp_stdio_bridge \
        --port 8932 -- npx @playwright/mcp@latest

然后在菟菚设置页注册：名称任意，URL 填 http://127.0.0.1:8932/mcp
（另需 .env 里 AGENT_MCP_ALLOW_LOOPBACK=1 才允许回环地址）。

协议要点：
- 子进程 stdout 每行一条 JSON-RPC 消息；stderr 原样转发到本进程 stderr 便于排错；
- 桥给每条客户端请求分配独立 id（避免与服务器主动请求撞号），响应时还原；
- 通知（无 id / notifications/*）立即返回 202，不等响应；
- 只监听回环地址，不对外暴露。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

_REQUEST_TIMEOUT = 60.0
# P2-7：桥内部 id 从大数起分配——服务器自身主动请求（sampling/elicitation）
# 的 id 通常是小整数，不偏移会撞进 _pending 被误当响应投递。
_BRIDGE_ID_BASE = 1_000_000_000


def resolve_command(command: list[str]) -> list[str]:
    """把命令名解析成可执行文件绝对路径（Windows 下 npx → npx.cmd）。

    Popen 不按 PATHEXT 解析扩展名，直接给 ``npx`` 会 WinError 2；
    这里用 shutil.which 解析，解析不到就原样返回（由 Popen 报清晰错误）。
    """
    import shutil

    if not command:
        return command
    resolved = shutil.which(command[0])
    if resolved:
        return [resolved, *command[1:]]
    return command


class StdioBridge:
    """把子进程的 stdio JSON-RPC 转成请求/响应。"""

    def __init__(self, command: list[str]) -> None:
        self.command = resolve_command(command)
        self._lock = threading.Lock()
        self._next_id = _BRIDGE_ID_BASE
        self._pending: dict[int, dict] = {}
        try:
            self._proc = subprocess.Popen(
                self.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=None,           # 子进程日志直接进本进程 stderr
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
        except FileNotFoundError as exc:
            raise SystemExit(
                f"[bridge] 启动失败：找不到命令 {command[0]!r}。"
                "请确认它已安装并在 PATH 里（Windows 下 npx 实为 npx.cmd）。"
            ) from exc
        self._reader = threading.Thread(target=self._read_loop, daemon=True,
                                        name="mcp-stdio-reader")
        self._reader.start()
        # 就绪探针：子进程（npx/Playwright）启动要几秒到几十秒，探针成功后
        # GET /health 才返回 200，启动器据此判断「桥真的能用了」再起后端。
        self.ready = False
        threading.Thread(target=self._probe_until_ready, daemon=True,
                         name="mcp-stdio-probe").start()

    def _probe_until_ready(self) -> None:
        from .mcp_client import PROTOCOL_VERSION, _CLIENT_INFO

        for _ in range(20):          # 最多约 60 秒
            try:
                resp = self.request({
                    "jsonrpc": "2.0", "id": 0, "method": "initialize",
                    "params": {"protocolVersion": PROTOCOL_VERSION,
                               "capabilities": {}, "clientInfo": _CLIENT_INFO},
                })
                if isinstance(resp.get("result"), dict):
                    self.notify({"jsonrpc": "2.0", "method": "notifications/initialized"})
                    self.ready = True
                    server = resp["result"].get("serverInfo") or {}
                    print(f"✅ MCP 子进程就绪：{server.get('name', '?')} "
                          f"{server.get('version', '')}", file=sys.stderr)
                    return
            except Exception:
                pass
            time.sleep(3)
        print("[bridge] 警告：子进程 60 秒内未就绪，/health 将保持 503", file=sys.stderr)

    # ---- 子进程 → 桥 ----

    def _read_loop(self) -> None:
        assert self._proc.stdout is not None
        for line in self._proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                print(f"[bridge] 非 JSON 输出（已忽略）：{line[:200]}", file=sys.stderr)
                continue
            msg_id = message.get("id")
            # P2-7：非整数 id（JSON-RPC 允许字符串 id；服务器主动请求如
            # sampling/elicitation 也走这里）不做 int() 转换——旧实现直接
            # int(msg_id) 抛 ValueError 杀死读线程，之后无人消费 stdout，
            # 子进程管道塞满后自身阻塞，整桥永久挂死。
            if not isinstance(msg_id, int) or isinstance(msg_id, bool):
                print(f"[bridge] 服务器通知/主动请求（不匹配等待者，已忽略）：{line[:200]}",
                      file=sys.stderr)
                continue
            with self._lock:
                slot = self._pending.pop(msg_id, None)
            if slot is not None:
                slot["result"] = message
                slot["event"].set()
        # 子进程退出：唤醒所有等待者
        with self._lock:
            waiters = list(self._pending.values())
            self._pending.clear()
        for slot in waiters:
            slot["result"] = {"jsonrpc": "2.0", "id": slot["client_id"],
                              "error": {"code": -32000, "message": "MCP 子进程已退出"}}
            slot["event"].set()

    def _send(self, payload: dict) -> None:
        assert self._proc.stdin is not None
        self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self._proc.stdin.flush()

    # ---- 桥 → 客户端 ----

    def request(self, message: dict) -> dict:
        with self._lock:
            self._next_id += 1
            bridge_id = self._next_id
            slot: dict[str, Any] = {
                "event": threading.Event(), "result": None,
                "client_id": message.get("id"),
            }
            self._pending[bridge_id] = slot
        forward = dict(message)
        forward["id"] = bridge_id
        try:
            self._send(forward)
        except Exception as exc:
            with self._lock:
                self._pending.pop(bridge_id, None)
            return {"jsonrpc": "2.0", "id": message.get("id"),
                    "error": {"code": -32000, "message": f"写入子进程失败：{exc}"}}
        if not slot["event"].wait(_REQUEST_TIMEOUT):
            with self._lock:
                self._pending.pop(bridge_id, None)
            return {"jsonrpc": "2.0", "id": message.get("id"),
                    "error": {"code": -32000, "message": "MCP 服务器响应超时"}}
        result = dict(slot["result"] or {})
        result["id"] = message.get("id")     # 还原客户端原始 id
        return result

    def notify(self, message: dict) -> None:
        forward = {k: v for k, v in message.items() if k != "id"}
        self._send(forward)

    def close(self) -> None:
        """关闭子进程整棵进程树（P2-8）。

        terminate() 只杀直接子进程：实际命令是 npx.cmd → cmd.exe → node 多层，
        node 孙进程会残留吃内存。Windows 用 taskkill /T /F 杀树（与
        plugins/workspace/_exec.py 的 _kill_tree 同口径），POSIX 先 terminate 再兜底 kill。
        """
        proc = getattr(self, "_proc", None)
        if proc is None:
            return
        try:
            if sys.platform == "win32":
                subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    capture_output=True, timeout=10, check=False,
                )
            else:
                proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        except Exception:
            pass


def make_handler(bridge: StdioBridge):
    class _Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def _reply(self, payload: dict, status: int = 200, extra: dict | None = None):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if self.path.rstrip("/") != "/mcp":
                return self._reply({"error": "not found"}, status=404)
            length = int(self.headers.get("Content-Length") or 0)
            try:
                message = json.loads(self.rfile.read(length) or b"{}")
            except json.JSONDecodeError:
                return self._reply({"jsonrpc": "2.0", "id": None,
                                    "error": {"code": -32700, "message": "parse error"}},
                                   status=400)
            method = str(message.get("method") or "")
            if message.get("id") is None or method.startswith("notifications/"):
                bridge.notify(message)
                return self._reply({}, status=202)
            response = bridge.request(message)
            extra = {"Mcp-Session-Id": "stdio-bridge"} if method == "initialize" else None
            return self._reply(response, extra=extra)

        def do_GET(self):
            # 健康探针：桥 + 子进程都就绪才 200（启动器据此决定何时起后端）
            if self.path.rstrip("/") == "/health":
                if bridge.ready:
                    return self._reply({"ok": True, "ready": True})
                return self._reply({"ok": False, "ready": False}, status=503)
            # Streamable HTTP 允许 GET 开 SSE 流；本桥只支持请求/响应模式
            self._reply({"error": "this bridge only supports POST /mcp"}, status=405)

    return _Handler


def main() -> int:
    ap = argparse.ArgumentParser(description="stdio MCP → Streamable HTTP 桥")
    ap.add_argument("--port", type=int, default=8932, help="本地监听端口（仅回环）")
    ap.add_argument("--host", default="127.0.0.1", help="监听地址（默认仅本机）")
    ap.add_argument("command", nargs=argparse.REMAINDER,
                    help="-- 后面是要启动的 stdio MCP 服务器命令")
    args = ap.parse_args()
    command = [c for c in args.command if c != "--"]
    if not command:
        print("用法：python -m backend.tools.mcp_stdio_bridge --port 8932 -- npx @playwright/mcp@latest",
              file=sys.stderr)
        return 2
    bridge = StdioBridge(command)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(bridge))
    print(f"🌉 MCP stdio 桥已启动：http://{args.host}:{args.port}/mcp")
    print(f"   子进程：{' '.join(command)}")
    print("   在菟菚设置页注册上面的地址（需 .env 里 AGENT_MCP_ALLOW_LOOPBACK=1）")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        bridge.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
