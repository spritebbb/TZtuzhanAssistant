# -*- coding: utf-8 -*-
"""MCP 外部服务器持久化回归测试：注册落盘、恢复重连、卸载同步。"""
import os
import sys
import tempfile
from pathlib import Path

# 隔离数据目录：必须在导入 backend 之前设置——mcp_server._PERSIST_PATH 与
# 日志路径都在导入时按 config.data_dir 定位，晚了会把测试数据写进真实 data/。
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("TZTUZHAN_DATA_DIR", tempfile.mkdtemp(prefix="tztuzhan_test_mcp_"))
os.environ.setdefault("MEMORY_V2", "0")

import asyncio

from backend.tools import mcp_server as m

# 关键：持久化路径由运行期数据目录决定。**不要在模块级读一次存成常量**——
# conftest 的 isolated_data_dir 每个用例都会把 mcp_server._PERSIST_PATH 改到
# 该用例自己的 tmp_path，模块级快照会一直指着导入期那个目录（断言
# `_PERSIST_PATH.exists()` 恒假、读回也读不到刚写的记录）。
from backend.tools.mcp_server import (  # noqa: E402
    _EXTERNAL_SERVERS,
    _load_persisted,
    list_external_servers,
    register_external_server,
    restore_persisted_servers,
    unregister_external_server,
)


def _persist_path() -> Path:
    """每次都现取 mcp_server 模块上的当前路径（夹具换目录后自动跟随）。"""
    return Path(m._PERSIST_PATH)


def test_persist_roundtrip():
    """注册落盘 → 清内存 → 从盘恢复登记。"""
    # 伪造一个外部服务器登记（不真正连网），直接写入内存表并落盘
    _EXTERNAL_SERVERS["fake-server"] = {
        "name": "fake-server", "url": "http://127.0.0.1:9999", "tools": 2
    }
    m._persist_servers()
    assert _persist_path().exists(), f"持久化文件应已创建：{_persist_path()}"

    # 清空内存（模拟重启）
    _EXTERNAL_SERVERS.clear()
    saved = _load_persisted()
    assert any(s["name"] == "fake-server" for s in saved), f"应能从盘恢复: {saved}"
    print(f"[OK] 注册落盘 + 重启后可读回登记: {saved}")

    # 卸载时同步清理持久化
    _EXTERNAL_SERVERS["fake-server"] = {"name": "fake-server", "url": "http://127.0.0.1:9999", "tools": 2}
    ok = unregister_external_server("fake-server")
    assert ok, "卸载应成功"
    assert "fake-server" not in _EXTERNAL_SERVERS
    saved = _load_persisted()
    assert not any(s["name"] == "fake-server" for s in saved), "卸载后盘上不应再有记录"
    print("[OK] 卸载同步移除持久化记录")


async def test_restore_skips_dead_server():
    """恢复：连不上的服务器保留登记但不崩溃，返回 0。"""
    # 伪造一个无法连接的登记
    _EXTERNAL_SERVERS["dead-server"] = {
        "name": "dead-server", "url": "http://127.0.0.1:1", "tools": 0
    }
    m._persist_servers()
    _EXTERNAL_SERVERS.clear()
    n = await restore_persisted_servers()
    assert n == 0, f"死服务器恢复数应为 0，实际 {n}"
    # 恢复失败不应崩溃，登记仍保留（等待下次启动）
    saved = _load_persisted()
    assert any(s["name"] == "dead-server" for s in saved), "死服务器登记应保留"
    _EXTERNAL_SERVERS.clear()
    m._persist_servers()
    print("[OK] 死服务器恢复不崩溃、登记保留")


def main():
    test_persist_roundtrip()
    asyncio.run(test_restore_skips_dead_server())
    print("\n=== MCP 持久化回归: 全部通过 ===")


if __name__ == "__main__":
    main()
