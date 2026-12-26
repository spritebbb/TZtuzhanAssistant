# -*- coding: utf-8 -*-
"""``plugins/system`` 目录包回归（Part 1 收口）：配置闸门 / file:// 默认拒绝 /
截图落点 / 无 ctx 回退默认。

四条都是收口时**有意做出来的行为**，不是顺手加的断言：

1. 能力开关（``allow_kill_process`` 等）关闭时工具**仍注册**，调用即
   ``tool_failure``，且**不起任何子进程**——"先检查配置再 spawn"的顺序必须锁住，
   否则闸门只是文案、实际已经在杀进程；
2. ``browser_open`` 遇到 ``file://`` 默认拒绝（它能把手边任意本地文件交给浏览器
   解释），``allow_file_url=True`` 才放行到 ``webbrowser.open``；
3. ``_screenshot`` 落点必须是 ``config.data_dir/screenshots``——旧单文件实现用
   ``Path(__file__).parents[2]/"data"`` 猜项目根，目录包化后会偏到
   ``plugins/data/screenshots``，而 ``/api/images/screenshots/{name}`` 读的是数据
   目录，两边错位就成了"截图成功但打不开"；
4. 无 ctx（配置面不可用）时所有开关回退默认值——配置面挂了不许把工具整片搞坏。

独立可跑：``python tests/test_system_plugin.py``；也由 pytest 原生收集。
不真的杀进程、不开浏览器、不抓屏。
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.core.config import config  # noqa: E402
from backend.tools.base import ToolFailure  # noqa: E402
from plugins.system import plugin as system  # noqa: E402


# ---- 极简 ctx 替身：插件只用到 ctx.config.get(key, default) 这一个读口 ----

class _FakeConfig:
    def __init__(self, values: dict | None = None, *, broken: bool = False) -> None:
        self._values = dict(values or {})
        self._broken = broken

    def get(self, key: str, default=None):
        if self._broken:
            raise RuntimeError("配置面坏了（模拟）")
        return self._values.get(key, default)


class _FakeCtx:
    def __init__(self, values: dict | None = None, *, broken: bool = False) -> None:
        self.config = _FakeConfig(values, broken=broken)


@pytest.fixture(autouse=True)
def _reset_ctx():
    """每个用例前后都把模块级 _ctx 归零，配置不跨用例泄漏。"""
    system._ctx = None
    try:
        yield
    finally:
        system._ctx = None


def _proc_with_output(text: str):
    """造一个"子进程"替身：communicate() 返回给定文本，wait() 返回码 0。"""
    class _Proc:
        returncode = 0

        async def communicate(self):
            return text.encode("utf-8"), b""

        async def wait(self):
            return 0

    return _Proc()


# ============================ 1) 能力闸门 ============================


def test_kill_process_gate_blocks_subprocess(monkeypatch) -> None:
    """allow_kill_process=False：返回 tool_failure，且一个子进程都不许起。"""
    spawned: list[tuple] = []

    async def _boom_exec(*args, **kwargs):
        spawned.append(args)
        raise AssertionError("闸门关闭时不该起子进程")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _boom_exec)
    system._ctx = _FakeCtx({"allow_kill_process": False})

    for kwargs in ({"pid": 4321}, {"name": "notepad.exe"}):
        out = asyncio.run(system._kill_process(**kwargs))
        assert isinstance(out, ToolFailure), f"{kwargs} 应返回 tool_failure: {out!r}"
        assert "已在插件配置中关闭" in out, out
    assert spawned == [], f"闸门关闭时不该 spawn: {spawned}"

    # 打开开关后闸门放行（这里仍不让它真的起进程，只验"过了闸门"这一步）
    system._ctx = _FakeCtx({"allow_kill_process": True})
    assert system._allow_kill() is True
    print("[OK] kill_process 闸门：关闭时 tool_failure 且零 spawn")


def test_open_app_gate_blocks_subprocess(monkeypatch) -> None:
    """allow_open_app=False：open_app 直接拒绝，不起子进程。"""
    spawned: list[tuple] = []

    async def _boom_exec(*args, **kwargs):
        spawned.append(args)
        raise AssertionError("闸门关闭时不该起子进程")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _boom_exec)
    system._ctx = _FakeCtx({"allow_open_app": False})

    out = asyncio.run(system._open_app("notepad"))
    assert isinstance(out, ToolFailure) and "已在插件配置中关闭" in out, out
    assert spawned == [], spawned
    print("[OK] open_app 闸门：关闭时 tool_failure 且零 spawn")


# ====================== 2) browser_open 的 file:// ======================


def test_browser_open_file_url_rejected_by_default(monkeypatch) -> None:
    """默认 allow_file_url=False：file:// 被拒，一次都不 open。"""
    opened: list[str] = []
    import webbrowser

    monkeypatch.setattr(webbrowser, "open", lambda url, *a, **k: opened.append(url) or True)
    system._ctx = _FakeCtx({})  # 全部走默认值

    out = asyncio.run(system._browser_open("file:///C:/x"))
    assert isinstance(out, ToolFailure), out
    assert "file://" in out and "allow_file_url" in out, out
    assert opened == [], f"被拒时不该调用 webbrowser.open: {opened}"

    # 明确写 False 也一样
    system._ctx = _FakeCtx({"allow_file_url": False})
    assert isinstance(asyncio.run(system._browser_open("file:///C:/y")), ToolFailure)
    assert opened == []

    # 打开开关才放行
    system._ctx = _FakeCtx({"allow_file_url": True})
    out2 = asyncio.run(system._browser_open("file:///C:/x"))
    assert opened == ["file:///C:/x"], opened
    assert out2.startswith("✓"), out2
    print("[OK] browser_open：file:// 默认拒绝，开启 allow_file_url 后放行")


def test_browser_open_capability_gate(monkeypatch) -> None:
    """allow_browser_open=False：连 http 都不开。"""
    opened: list[str] = []
    import webbrowser

    monkeypatch.setattr(webbrowser, "open", lambda url, *a, **k: opened.append(url) or True)
    system._ctx = _FakeCtx({"allow_browser_open": False})

    out = asyncio.run(system._browser_open("https://example.com"))
    assert isinstance(out, ToolFailure) and "已在插件配置中关闭" in out, out
    assert opened == [], opened
    print("[OK] browser_open 总闸门：关闭时连 http 也不开")


# ========================= 3) 截图落点 =========================


def test_screenshot_lands_in_config_data_dir(monkeypatch) -> None:
    """截图必须落到 config.data_dir/screenshots（与 /api/images 的读取根一致）。"""
    pil_image = pytest.importorskip("PIL.Image")

    saved: list[Path] = []

    class _Img:
        def save(self, path, fmt=None):  # noqa: ARG002 - 签名对齐 Pillow
            p = Path(path)
            saved.append(p)
            pil_image.new("RGB", (2, 2)).save(p, "PNG")

    monkeypatch.setattr("PIL.ImageGrab.grab", lambda *a, **k: _Img())

    out = asyncio.run(system._screenshot())
    assert out.startswith("screenshots/"), out
    assert saved, "应真的写过一次文件"
    assert saved[0].parent == Path(config.data_dir) / "screenshots", (
        f"截图落点应为 {Path(config.data_dir) / 'screenshots'}，实际 {saved[0].parent}")
    assert saved[0].is_file(), "截图文件应真实存在"

    # 返回值是相对路径，前端拼 /api/images/screenshots/{name} 能对上
    assert saved[0].name == out.split("/", 1)[1], (out, saved[0].name)
    print(f"[OK] screenshot 落点 = config.data_dir/screenshots（{out}）")


# ====================== 4) 无 ctx / 坏配置回退默认 ======================


def test_defaults_without_ctx() -> None:
    """没有 ctx：全部回退 manifest 声明的默认值。"""
    system._ctx = None
    assert system._allow_kill() is True
    assert system._allow_open_app() is True
    assert system._allow_browser_open() is True
    assert system._allow_file_url() is False
    assert system._process_list_limit() == 50
    assert system._window_list_limit() == 30
    assert system._command_timeout() == 10
    print("[OK] 无 ctx：7 项配置全部回退默认值")


def test_broken_or_bad_config_falls_back() -> None:
    """配置面抛异常 / 类型不对 / 空值：一律回退默认（越界值夹到声明上下界）。"""
    system._ctx = _FakeCtx(broken=True)
    assert system._allow_kill() is True
    assert system._process_list_limit() == 50

    system._ctx = _FakeCtx({"allow_kill_process": "yes", "process_list_limit": True,
                            "window_list_limit": "abc", "command_timeout": None})
    assert system._allow_kill() is True, "字符串不该被当成 True"
    assert system._process_list_limit() == 50, "bool 不该被当成数字"
    assert system._window_list_limit() == 30
    assert system._command_timeout() == 10

    # 越界：夹到 min/max（保留用户意图，但不越出声明范围）
    system._ctx = _FakeCtx({"process_list_limit": 9999, "window_list_limit": 1,
                            "command_timeout": 1000})
    assert system._process_list_limit() == 500
    assert system._window_list_limit() == 10
    assert system._command_timeout() == 60
    print("[OK] 坏配置/越界：回退默认或夹到上下界")


def test_process_list_limit_is_live_and_truncates(monkeypatch) -> None:
    """process_list_limit 实时生效：limit=10 时只列 10 行并标注总数。"""
    rows = "\r\n".join(f'"proc{i}.exe","{1000 + i}","Console","1","1,024 K"'
                       for i in range(12))

    async def _fake_exec(*args, **kwargs):
        return _proc_with_output(rows)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)

    system._ctx = _FakeCtx({"process_list_limit": 10})
    out = asyncio.run(system._list_process(""))
    body = out.split("\n")
    assert len([line for line in body if line.startswith("proc")]) == 10, out
    assert "…（共 12 个，仅显示前 10）" in out, out

    # 默认值 50：12 条全给，不加省略行
    system._ctx = None
    out_default = asyncio.run(system._list_process(""))
    assert "仅显示前" not in out_default, out_default
    assert len([line for line in out_default.split("\n") if line.startswith("proc")]) == 12
    print("[OK] process_list_limit 实时生效并标注总数")


def main() -> None:
    """原生入口：只跑无副作用的配置面用例（闸门/截图/浏览器由 pytest 带 monkeypatch 跑）。"""
    test_defaults_without_ctx()
    test_broken_or_bad_config_falls_back()
    system._ctx = None
    print("\n=== plugins/system 目录包: 手工单跑（仅无副作用项）===")


if __name__ == "__main__":
    main()
