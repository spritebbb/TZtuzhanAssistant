# -*- coding: utf-8 -*-
"""Slice 2 回归：生命周期插槽（``on_after_turn`` / ``on_before_tool`` / ``on_after_tool``）。

这一片只做一件事：**给插件三条「已经发生」的事实插槽**，并把它们钉死成三条契约。

1. ``on_after_turn``：一轮**真的落库提交之后**才派发，拿到的是 frozen 的
   :class:`backend.plugins.context.TurnSummary`；
2. ``on_before_tool`` / ``on_after_tool``：挂在 ``ToolRegistry.execute`` 这个
   **唯一收口点**上（``tool_loop`` 与 ``mcp_server`` 都经它执行），拿副本、只读；
3. 三条插槽都是「旁路」：钩子抛异常/超时不影响 ``commit`` 的返回值、不影响
   ``ToolResult``、不影响审计日志——插件写坏不该由主流程承担。

用例里的四条硬断言（都是「不做就会悄悄错」的地方）：

- **零钩子零派发**：没有插件注册 after_turn 时，``_persist_and_settle`` 一次都不许
  多调 ``spawn_memory_task``（多派一个空任务会让既有用例的派发计数断言失真）；
- **临时轮不派发**：``ephemeral`` 轮按契约不落盘，不该让插件以为「多了一条对话」；
- **没执行就不通知**：未知工具 / critical 拦截 / 确认 deny·blocked 一律不触发
  before/after（否则插件统计的调用数会比真实执行数多）；
- **副本隔离**：钩子拿到的 args/ctx/result 是深拷贝，怎么改都不影响真实执行与
  最终 ``ToolResult``，也污染不到下一个钩子。

所有插件身份都是现用现建、``try/finally: cleanup_plugin(...)`` 收尾；探针工具用完
``unregister_many``；确认钩子用完还原。不依赖真实 LLM / 网络 / 向量库。
"""
from __future__ import annotations

import ast
import asyncio
import itertools
import json
import sys
from dataclasses import FrozenInstanceError
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.core.effect_ledger import EffectLedger  # noqa: E402
from backend.orchestration.post_turn_committer import PostTurnCommitter  # noqa: E402
from backend.plugins import context as plugctx  # noqa: E402
from backend.tools import audit as tool_audit  # noqa: E402
from backend.tools.base import (  # noqa: E402
    CATEGORY_READ,
    CATEGORY_WRITE,
    DANGER_CRITICAL,
    ToolRegistry,
)

#: 每轮用例用的插件身份（现用现建、用完必摘）
_SANDBOX_PLUGIN = "v4_lifecycle_sandbox"
#: 探针工具名的自增后缀：同一进程里跑多次也不会撞名
_TOOL_SEQ = itertools.count(1)


# --------------------------------------------------------------------------- #
# 夹具 / 工具函数
# --------------------------------------------------------------------------- #


@pytest.fixture
def plugin_ctx(monkeypatch):
    """一个干净的 ``PluginContext``；无论用例怎么退出都会 ``cleanup_plugin``。

    进夹具先清一次：上一个用例若在中途崩掉、没走到 finally，残留钩子会污染本轮
    （after_turn 尤其隐蔽——它会安静地多跑一次，断言却看不出是谁跑的）。

    **三张生命周期注册表整体换成空字典**（不是只删本插件那一组）：``pytest -n auto``
    下同一个 worker 会先后跑多个用例文件，而 ``test_plugin_context_v3`` 的
    ``load_all_plugins()`` 会把常驻的内置插件（``plugins/cocreation_focus/``，它
    注册 after_turn 钩子）真实加载进全局注册表。不隔离的话，本文件里
    ``has_after_turn_hooks() is False`` 与「只多派发一条 after_turn」这两条断言会
    跟着别人的插件走，变成随执行顺序漂移的假红/假绿——这两条测的是**注册表的语义**，
    就该喂给它们一张只含本用例插件的表。

    monkeypatch 负责收尾还原（同一函数作用域内与用例共享同一实例，故本文件其它用例
    不要再对该实例调 ``undo()``，见 ``test_cleanup_all_plugins_clears_lifecycle_registries``）。
    """
    for registry in ("_AFTER_TURN_HOOKS", "_BEFORE_TOOL_HOOKS", "_AFTER_TOOL_HOOKS"):
        monkeypatch.setattr(plugctx, registry, {})
    plugctx.cleanup_plugin(_SANDBOX_PLUGIN)
    try:
        yield plugctx.PluginContext(_SANDBOX_PLUGIN, None)
    finally:
        plugctx.cleanup_plugin(_SANDBOX_PLUGIN)


@pytest.fixture
def probe_tool():
    """注册一次性探针工具，用完从全局注册表摘掉（不污染其它用例）。"""
    registered: list[str] = []

    def register(func, **kwargs) -> str:
        name = f"lifecycle_probe_{next(_TOOL_SEQ)}"
        ToolRegistry.register_func(
            name=name,
            description="生命周期插槽探针工具",
            func=func,
            category=kwargs.pop("category", CATEGORY_READ),
            **kwargs,
        )
        registered.append(name)
        return name

    try:
        yield register
    finally:
        ToolRegistry.unregister_many(registered)


class _FakeTurn:
    """``PostTurnCommitter`` 眼里的一轮状态（只给两个入口真正读到的字段）。"""

    def __init__(self, **overrides) -> None:
        self.user_id = "u_lifecycle"
        self.text = "今天好累啊"
        self.reply = "那就早点睡吧"
        self.persona_name = "菟菚"
        self.turn_id = 4242
        self.mock = True
        self.ephemeral = False
        self.merged_msg = False
        # commit() 会读这些（本轮不涉及图片 / 解释 / 解锁，全部留空）
        self.stream_cb = None
        self.image_cb = None
        self.progress_cb = None
        self.explain_cb = None
        self.drawn_image_path = None
        self.sticker_path = None
        self.stage = "normal"
        self.pending_unlock = None
        self.reply_state = None
        self.reply_frame = None
        self.gathered = {"context_selection": None}
        self.ledger = EffectLedger("turn")
        self.effects_ledger = None
        for key, value in overrides.items():
            setattr(self, key, value)


def _coro_name(coro) -> str:
    code = getattr(coro, "cr_code", None) or getattr(coro, "gi_code", None)
    return getattr(code, "co_name", "")


def _close_all(coros) -> None:
    """关掉没被 await 的协程（不关会打 "coroutine was never awaited" 警告）。"""
    for coro in coros:
        close = getattr(coro, "close", None)
        if callable(close):
            close()


async def _settle_with_capture(monkeypatch, **overrides):
    """跑一轮 ``_persist_and_settle``，返回 ``(reply, 派发出去的协程列表)``。

    派发器被打桩成「收进列表」：既不开真后台任务，也不会碰真实向量库/抽取 LLM。
    """
    committer = PostTurnCommitter()
    dispatched: list = []
    monkeypatch.setattr(committer, "spawn_memory_task", dispatched.append)
    reply = await committer._persist_and_settle(_FakeTurn(**overrides))
    return reply, dispatched


async def _run_after_turn(dispatched) -> int:
    """只执行 after_turn 那条派发（其余后台协程关掉），返回执行了几条。"""
    ran = 0
    try:
        for coro in dispatched:
            if _coro_name(coro) == "run_after_turn_hooks":
                await coro
                ran += 1
    finally:
        _close_all(dispatched)
    return ran


async def _deny_hook(*_args):
    return "deny"


async def _blocked_hook(*_args):
    return "blocked"


# --------------------------------------------------------------------------- #
# 0) 结构性前提：观察者注入是单向的
# --------------------------------------------------------------------------- #


def test_tool_observers_injected_at_import() -> None:
    """``backend.plugins.context`` 在 import 期把 before/after 观察者注入注册表。"""
    observers = ToolRegistry.get_tool_observers()
    assert observers == (plugctx.run_before_tool_hooks, plugctx.run_after_tool_hooks), (
        f"ToolRegistry 的观察者应由插件层注入，实测：{observers}"
    )
    assert ToolRegistry.get_tool_observers() is not None


def test_set_tool_observers_semantics() -> None:
    """两个都给 None → 整体置空；只给一侧 → 该侧为 None、另一侧保留。"""
    previous = ToolRegistry.get_tool_observers()
    try:
        ToolRegistry.set_tool_observers(None, None)
        assert ToolRegistry.get_tool_observers() is None
        ToolRegistry.set_tool_observers(plugctx.run_before_tool_hooks, None)
        assert ToolRegistry.get_tool_observers() == (plugctx.run_before_tool_hooks, None)
    finally:
        ToolRegistry.set_tool_observers(*(previous or (None, None)))
    assert ToolRegistry.get_tool_observers() == previous


def test_tools_layer_never_imports_plugins_or_orchestration() -> None:
    """导入环守卫：``backend/tools/**`` 不得 import ``backend.plugins`` / ``orchestration``。

    ``plugins.loader`` 模块级依赖 ``tools.base``；工具层一旦反向导入插件层，就成
    import 环（``plugins.loader -> tools.base -> plugins``），后端启动直接炸。
    插件能力因此只能**注入**（``set_confirm_hook`` / ``set_tool_observers``）。
    函数内导入同样算违反：运行期依赖一样强。
    """
    forbidden = ("backend.plugins", "backend.orchestration", "backend.api")
    violations: list[str] = []
    for path in sorted((ROOT / "backend" / "tools").rglob("*.py")):
        package = list(path.parent.relative_to(ROOT).parts)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                targets = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if not node.level:
                    targets = [module]
                else:
                    drop = node.level - 1
                    prefix = ".".join(package[: len(package) - drop])
                    targets = [f"{prefix}.{module}" if module else prefix]
            else:
                continue
            for target in targets:
                if any(target == f or target.startswith(f + ".") for f in forbidden):
                    violations.append(
                        f"{path.relative_to(ROOT)}:{node.lineno} import {target}"
                    )
    assert not violations, (
        f"工具层出现对插件/编排层/接口层的依赖（会成导入环）：{violations}。"
        f"需要插件能力请用注入（set_tool_observers）。"
    )


# --------------------------------------------------------------------------- #
# 1) on_after_turn
# --------------------------------------------------------------------------- #


async def test_after_turn_dispatches_frozen_summary(plugin_ctx, monkeypatch) -> None:
    """非临时轮：sync 与 async 钩子都收到同一份 frozen 摘要，字段完整。"""
    seen: list[tuple[str, object]] = []
    frozen_errors: list[Exception] = []

    def sync_hook(summary):
        seen.append(("sync", summary))
        try:
            summary.reply = "钩子想改写回复"
        except FrozenInstanceError as exc:  # frozen dataclass：只能读
            frozen_errors.append(exc)
        return "返回值一律忽略"

    async def async_hook(summary):
        await asyncio.sleep(0)
        seen.append(("async", summary))

    plugin_ctx.on_after_turn(sync_hook)
    plugin_ctx.on_after_turn(async_hook)
    assert plugctx.has_after_turn_hooks() is True

    reply, dispatched = await _settle_with_capture(
        monkeypatch, mock=True, reply="她说的话", text="你好呀", turn_id=99, persona_name="菟菚"
    )
    assert reply == "她说的话", "钩子派发不该改变 commit 的返回值"
    assert len(dispatched) == 1, f"mock 轮只该派发 after_turn 这一条：{dispatched}"
    assert _coro_name(dispatched[0]) == "run_after_turn_hooks"
    assert await _run_after_turn(dispatched) == 1

    assert [kind for kind, _ in seen] == ["sync", "async"], seen
    assert len(frozen_errors) == 1, "sync 钩子试改 frozen 字段必须抛 FrozenInstanceError"
    for kind, summary in seen:
        assert isinstance(summary, plugctx.TurnSummary), (kind, type(summary))
        assert summary.user_id == "u_lifecycle"
        assert summary.turn_id == "99", "turn_id 统一成字符串"
        assert summary.text == "你好呀"
        assert summary.reply == "她说的话"
        assert summary.persona_name == "菟菚"
        assert summary.mock is True, "mock 轮必须带 mock=True，插件据此跳过真实副作用"
        assert datetime.fromisoformat(summary.committed_at), "committed_at 应是 ISO 时间"
    assert seen[0][1] == seen[1][1], "两个钩子看到的是同一份不可变摘要"


async def test_after_turn_skipped_for_ephemeral_turn(plugin_ctx, monkeypatch) -> None:
    """临时轮：``commit`` 提前返回，after_turn 一次都不派发。"""
    calls: list = []
    plugin_ctx.on_after_turn(calls.append)

    committer = PostTurnCommitter()
    dispatched: list = []
    monkeypatch.setattr(committer, "spawn_memory_task", dispatched.append)
    reply = await committer.commit(_FakeTurn(ephemeral=True, reply="临时回复"), None)

    assert reply == "临时回复"
    assert dispatched == [], f"临时轮不该派发任何后台任务：{dispatched}"
    assert calls == [], "临时轮不该让插件以为多了一条对话"


async def test_no_after_turn_hook_adds_zero_dispatch(plugin_ctx, monkeypatch) -> None:
    """零钩子零派发：注册前后 ``spawn_memory_task`` 的次数只差 after_turn 那一条。"""
    assert plugctx.has_after_turn_hooks() is False

    # 基线 A：mock 轮本来就不派发记忆/事实任务 → 0 次
    reply, mock_baseline = await _settle_with_capture(monkeypatch, mock=True)
    assert reply
    assert mock_baseline == [], f"mock 轮没有钩子时不该派发任何任务：{mock_baseline}"

    # 基线 B：普通轮固定两条（向量化 + 实时事实），钩子不该动它们
    _, normal_baseline = await _settle_with_capture(monkeypatch, mock=False)
    baseline_names = [_coro_name(coro) for coro in normal_baseline]
    assert baseline_names == ["_vectorize_memory_async", "capture_realtime_facts"], baseline_names
    _close_all(normal_baseline)

    # 注册一个钩子之后：只多出 after_turn 一条
    plugin_ctx.on_after_turn(lambda summary: None)
    assert plugctx.has_after_turn_hooks() is True
    _, with_hook = await _settle_with_capture(monkeypatch, mock=False)
    with_hook_names = [_coro_name(coro) for coro in with_hook]
    assert with_hook_names == baseline_names + ["run_after_turn_hooks"], with_hook_names
    _close_all(with_hook)


async def test_after_turn_failure_and_timeout_do_not_break_commit(plugin_ctx, monkeypatch) -> None:
    """钩子抛异常或超时：commit 照常返回，后面的钩子照常执行。"""
    calls: list[str] = []

    def boom(summary):
        raise RuntimeError("after_turn 钩子炸了")

    async def slow(summary):
        await asyncio.sleep(5)  # 一定会被超时取消
        calls.append("slow")

    def last(summary):
        calls.append("last")

    plugin_ctx.on_after_turn(boom)
    plugin_ctx.on_after_turn(slow)
    plugin_ctx.on_after_turn(last)
    # 把 10s 的超时预算压到 50ms：测的是「超时会被跳过」这条分支，不是等 10 秒
    monkeypatch.setattr(plugctx, "_AFTER_TURN_HOOK_TIMEOUT", 0.05)

    reply, dispatched = await _settle_with_capture(monkeypatch, mock=True, reply="照常返回")
    assert reply == "照常返回", "钩子失败不得影响 commit 返回值"
    assert await _run_after_turn(dispatched) == 1
    assert calls == ["last"], f"异常/超时都跳过、后续钩子继续执行，实测：{calls}"


async def test_after_turn_stops_after_cleanup(plugin_ctx, monkeypatch) -> None:
    """``cleanup_plugin`` 之后不再触发（钩子不留幽灵注册）。"""
    calls: list = []
    plugin_ctx.on_after_turn(calls.append)
    assert plugctx.has_after_turn_hooks() is True

    plugctx.cleanup_plugin(plugin_ctx.name)
    assert plugctx.has_after_turn_hooks() is False
    assert plugctx._AFTER_TURN_HOOKS.get(plugin_ctx.name) is None

    reply, dispatched = await _settle_with_capture(monkeypatch, mock=True)
    assert reply
    assert dispatched == [], f"卸载后的插件不该再收到 after_turn：{dispatched}"
    assert calls == []


# --------------------------------------------------------------------------- #
# 2) on_before_tool / on_after_tool
# --------------------------------------------------------------------------- #


async def test_tool_hooks_fire_once_in_order(plugin_ctx, probe_tool) -> None:
    """成功执行：before → 工具本体 → after，各一次（sync 与 async 钩子同契约）。"""
    events: list[str] = []

    def before(tool_name, args, ctx):
        events.append(f"before:{tool_name}")

    async def tool_body(**kwargs):
        events.append("tool")
        return "工具输出"

    async def after(tool_name, args, result):
        await asyncio.sleep(0)
        events.append(f"after:{tool_name}:{result['ok']}")

    plugin_ctx.on_before_tool(before)
    plugin_ctx.on_after_tool(after)
    name = probe_tool(tool_body)

    result = await ToolRegistry.execute(name, {"x": 1}, {"turn": 7})

    assert result.ok is True and result.output == "工具输出"
    assert events == [f"before:{name}", "tool", f"after:{name}:True"], events


async def test_tool_hook_copy_mutation_cannot_leak(plugin_ctx, probe_tool) -> None:
    """钩子拿的是副本：改 args/ctx/result 都不影响真实执行、最终结果与下一个钩子。"""
    received: list[dict] = []
    witness_before: list[dict] = []
    witness_after: list[dict] = []

    def before_vandal(tool_name, args, ctx):
        args["x"] = 999
        ctx["turn"] = -1

    def before_witness(tool_name, args, ctx):
        witness_before.append({"args": dict(args), "ctx": dict(ctx)})

    def after_vandal(tool_name, args, result):
        args["x"] = 999
        result["ok"] = False
        result["output"] = "被篡改的输出"

    def after_witness(tool_name, args, result):
        witness_after.append(dict(result))

    plugin_ctx.on_before_tool(before_vandal)
    plugin_ctx.on_before_tool(before_witness)
    plugin_ctx.on_after_tool(after_vandal)
    plugin_ctx.on_after_tool(after_witness)

    async def tool_body(**kwargs):
        received.append(dict(kwargs))
        return f"真实输出:{kwargs.get('x')}"

    name = probe_tool(tool_body)
    real_args = {"x": 1, "nested": {"k": [1, 2]}}
    real_ctx = {"turn": 7}

    result = await ToolRegistry.execute(name, real_args, real_ctx)

    assert received == [{"x": 1, "nested": {"k": [1, 2]}}], f"工具收到的参数被改了：{received}"
    assert real_args == {"x": 1, "nested": {"k": [1, 2]}}, "调用方传入的 args 不许被改"
    assert real_ctx == {"turn": 7}, "调用方传入的 ctx 不许被改"
    assert result.ok is True, "钩子改 result 副本不该影响真实 ToolResult"
    assert result.output == "真实输出:1"
    assert witness_before == [
        {"args": {"x": 1, "nested": {"k": [1, 2]}}, "ctx": {"turn": 7}}
    ], f"前一个钩子污染了后一个钩子的副本：{witness_before}"
    assert witness_after and witness_after[0]["ok"] is True, witness_after
    assert witness_after[0]["output"] == "真实输出:1"


async def test_tool_hook_exception_keeps_result_and_audit(plugin_ctx, probe_tool) -> None:
    """钩子抛异常：ToolResult（ok/output）完全不变，审计日志照常记录。"""
    def before_boom(tool_name, args, ctx):
        raise RuntimeError("before_tool 钩子炸了")

    async def after_boom(tool_name, args, result):
        raise RuntimeError("after_tool 钩子炸了")

    plugin_ctx.on_before_tool(before_boom)
    plugin_ctx.on_after_tool(after_boom)

    async def tool_body(**kwargs):
        return "输出不受影响"

    name = probe_tool(tool_body)
    result = await ToolRegistry.execute(name, {"q": "v"}, {"turn": 1})

    assert result.ok is True
    assert result.output == "输出不受影响"
    assert result.error is None
    assert result.confirmed == "auto"

    log_path = Path(tool_audit._LOG_PATH)
    records = [
        json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    mine = [row for row in records if row.get("tool") == name]
    assert mine, f"审计日志必须照常记录（{log_path}）：{records}"
    assert mine[-1]["ok"] is True
    assert mine[-1]["result"].startswith("输出不受影响"), mine[-1]


async def test_tool_hook_timeout_is_skipped(plugin_ctx, probe_tool, monkeypatch) -> None:
    """钩子超时：只放弃等待，工具结果照常返回。"""
    async def slow(tool_name, args, result):
        await asyncio.sleep(5)

    plugin_ctx.on_after_tool(slow)
    # 把 2s 的预算压到 50ms：测「超时被跳过」，不是等 2 秒
    monkeypatch.setattr(plugctx, "_TOOL_HOOK_TIMEOUT", 0.05)

    async def tool_body(**kwargs):
        return "还是真实输出"

    name = probe_tool(tool_body)
    result = await ToolRegistry.execute(name, {})

    assert result.ok is True and result.output == "还是真实输出"


async def test_tool_hooks_not_fired_without_execution(plugin_ctx, probe_tool) -> None:
    """未知工具 / critical 拦截 / 确认 deny·blocked：before 与 after 都不触发。"""
    hits: list[tuple[str, str]] = []
    plugin_ctx.on_before_tool(lambda tool_name, args, ctx: hits.append(("before", tool_name)))
    plugin_ctx.on_after_tool(lambda tool_name, args, result: hits.append(("after", tool_name)))

    async def tool_body(**kwargs):
        return "不该被执行到这里"

    # 1) 未知工具
    unknown = await ToolRegistry.execute("lifecycle_missing_tool", {})
    assert unknown.ok is False and "未知工具" in (unknown.error or "")

    # 2) critical 危险等级：直接拒绝，不弹确认
    critical = probe_tool(tool_body, danger_level=DANGER_CRITICAL, category=CATEGORY_WRITE)
    blocked = await ToolRegistry.execute(critical, {})
    assert blocked.ok is False and blocked.confirmed == "blocked"

    # 3) 确认钩子返回 deny / blocked
    guarded = probe_tool(tool_body, needs_confirm=True, category=CATEGORY_WRITE)
    previous_hook = ToolRegistry.get_confirm_hook()
    try:
        ToolRegistry.set_confirm_hook(_deny_hook)
        denied = await ToolRegistry.execute(guarded, {})
        assert denied.ok is False and denied.confirmed == "deny"

        ToolRegistry.set_confirm_hook(_blocked_hook)
        stopped = await ToolRegistry.execute(guarded, {})
        assert stopped.ok is False and stopped.confirmed == "blocked"
    finally:
        ToolRegistry.set_confirm_hook(previous_hook)

    assert hits == [], f"没有真正执行的调用不该触发 before/after：{hits}"


async def test_tool_hooks_stop_after_cleanup(plugin_ctx, probe_tool) -> None:
    """``cleanup_plugin`` 之后工具钩子不再触发（但工具本身照常执行）。"""
    hits: list[str] = []
    plugin_ctx.on_before_tool(lambda tool_name, args, ctx: hits.append("before"))
    plugin_ctx.on_after_tool(lambda tool_name, args, result: hits.append("after"))

    plugctx.cleanup_plugin(plugin_ctx.name)
    assert plugctx._BEFORE_TOOL_HOOKS.get(plugin_ctx.name) is None
    assert plugctx._AFTER_TOOL_HOOKS.get(plugin_ctx.name) is None

    async def tool_body(**kwargs):
        return "照常执行"

    name = probe_tool(tool_body)
    result = await ToolRegistry.execute(name, {})

    assert result.ok is True and result.output == "照常执行"
    assert hits == [], f"卸载后的插件不该再看到工具调用：{hits}"


# --------------------------------------------------------------------------- #
# 3) 注册面本身：TypeError 校验 + hooks 计数
# --------------------------------------------------------------------------- #


def test_lifecycle_registration_validates_and_counts() -> None:
    """三个注册方法都校验 callable 并记进 ``PluginState.hooks``（管理面板可见）。"""
    class _State:
        def __init__(self) -> None:
            self.hooks: dict[str, int] = {}
            self.tasks: list[str] = []
            self.routes: list[str] = []

    state = _State()
    ctx = plugctx.PluginContext(_SANDBOX_PLUGIN, state)
    try:
        ctx.on_after_turn(lambda summary: None)
        ctx.on_before_tool(lambda tool_name, args, c: None)
        ctx.on_after_tool(lambda tool_name, args, result: None)
        assert state.hooks == {"after_turn": 1, "before_tool": 1, "after_tool": 1}, state.hooks

        for method in (ctx.on_after_turn, ctx.on_before_tool, ctx.on_after_tool):
            with pytest.raises(TypeError):
                method(None)
            with pytest.raises(TypeError):
                method("不是可调用对象")
    finally:
        plugctx.cleanup_plugin(_SANDBOX_PLUGIN)


def test_cleanup_all_plugins_clears_lifecycle_registries(monkeypatch) -> None:
    """``cleanup_all_plugins`` 的 registry 元组必须包含三条新注册表。

    做法是「把九张注册表全部换成空的临时字典，只往其中一张塞一个插件名」，
    再确认返回的清理名单里有它——如果那张表没被 ``cleanup_all_plugins`` 遍历到，
    名字就不会出现。这样既不触碰真实注册表（monkeypatch 收尾还原），也不会把
    别的用例加载的插件顺手清掉。
    """
    registries = (
        "_SCHED_TASKS",
        "_SYSTEM_PROMPT_HOOKS",
        "_USER_MSG_HOOKS",
        "_REPLY_HOOKS",
        "_ROUTES",
        "_EVENT_SUBSCRIPTIONS",
        "_CONTEXT_PROVIDERS",
        "_PLUGIN_ROUTERS",
        "_CONFIG_LISTENERS",
        "_AFTER_TURN_HOOKS",
        "_BEFORE_TOOL_HOOKS",
        "_AFTER_TOOL_HOOKS",
    )
    for attribute in ("_AFTER_TURN_HOOKS", "_BEFORE_TOOL_HOOKS", "_AFTER_TOOL_HOOKS"):
        for name in registries:
            monkeypatch.setattr(plugctx, name, {})
        # 只往「待验证的那一张表」里塞，别的表保持空 → 名单里出现即证明它被遍历
        getattr(plugctx, attribute)[_SANDBOX_PLUGIN] = [lambda *a, **kw: None]

        cleaned = plugctx.cleanup_all_plugins()

        assert _SANDBOX_PLUGIN in cleaned, f"{attribute} 没被 cleanup_all_plugins 遍历：{cleaned}"
        assert getattr(plugctx, attribute) == {}, f"{attribute} 应已清空"
        monkeypatch.undo()
    # 收尾只看「本用例塞进去的钩子被清掉了」，不断言 ``has_after_turn_hooks() is False``：
    # 上面 undo() 已把真实注册表还原，而 ``plugins/cocreation_focus/`` 这类常驻插件
    # 会正常注册 after_turn 钩子（那是产品行为，不是本用例的残留）。全局为假只说明
    # 「没装任何插件」，与本用例要验证的遍历语义无关。
    assert all(
        registry.get(_SANDBOX_PLUGIN) is None
        for registry in (plugctx._AFTER_TURN_HOOKS, plugctx._BEFORE_TOOL_HOOKS,
                         plugctx._AFTER_TOOL_HOOKS)
    ), "本用例注册的钩子没被 cleanup_all_plugins 清干净"


if __name__ == "__main__":  # pragma: no cover - 手工单跑入口（pytest 原生收集才是主路径）
    print("请用 pytest 运行：python -m pytest tests/test_plugin_lifecycle_hooks.py -q")
