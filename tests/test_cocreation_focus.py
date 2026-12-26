# -*- coding: utf-8 -*-
"""状态机重塑 Slice C 回归：共创专注态插件 + 插件语境 provider 接线 + 默契演化。

四组验收点，每组都对应实现清单里的一条（不是顺手加的断言）：

1. **L3 真的会调用插件 provider**：``UnifiedContextAssembler`` 从
   ``ctx.register_context_provider`` 登记的 provider 取语境，拼成一条 system 注入；
   ``ephemeral=True`` 一律跳过；provider 抛异常/纯探针 ``object()`` 都不许阻断主回复；
2. **目录包能装能配**：``plugins/cocreation_focus/`` 以 ``kind == "package"`` 加载，
   ``/api/plugins/cocreation_focus/config`` 读写走 schema 校验；
3. **状态机**：默认 ``companion``（provider 返回 ``None``，零额外 token）→ 连续
   共创信号 2 轮切入 ``cocreate``（provider 返回含主题的提示）→ 显式退出词立刻回落
   → TTL 过期自动回落；
4. **默契演化**：单日共创推进 3 轮幂等写一条 ``cocreation_milestone``（同日第 4 轮
   不重复），跨 3 个自然日后 ``relationship_style`` 形成 ``growth``；
5. **卸载即摘干净**：``unload_plugin`` 之后钩子与 provider 全部消失。

时钟是唯一的自由度：插件把「现在」收敛在 ``plugin_cocreation_focus._now``，用例
替换它即可确定性跨越 TTL 与自然日；关系事件的写入时间同理钉到
``relationship_events._now``，两条时钟对齐之后「知识库里的事件发生在哪一天」
才和插件以为的一致。

不依赖真实 LLM / 网络 / 向量库。
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.core import relationship_events as rel_events  # noqa: E402
from backend.core import relationship_style as rel_style  # noqa: E402
from backend.core.userdb import db  # noqa: E402
from backend.orchestration.context_assembler import UnifiedContextAssembler  # noqa: E402
from backend.plugins import context as plugctx  # noqa: E402
from backend.plugins import loader  # noqa: E402

PLUGIN_NAME = "cocreation_focus"
PLUGIN_DIR = ROOT / "plugins" / PLUGIN_NAME
MODULE_NAME = f"plugin_{PLUGIN_NAME}"
UID = "u_cocreation"

#: 固定基准时刻：状态机的 TTL / 自然日断言都相对它算，避免跑在凌晨时抖动。
BASE_TIME = datetime(2026, 3, 10, 10, 0, 0)


# --------------------------------------------------------------------------- #
# 夹具
# --------------------------------------------------------------------------- #


@pytest.fixture()
def focus_plugin(monkeypatch):
    """加载真实目录包 ``plugins/cocreation_focus/``，并把它的时钟换成可控假时钟。

    用例结束（无论成败）都卸载：常驻插件的 after_turn 钩子会进全局注册表，留着
    会让同 worker 的后续用例凭空多派发一条钩子。
    """
    loader._disabled_cache = None
    assert loader.load_plugin(PLUGIN_DIR) == PLUGIN_NAME, \
        f"目录包应能加载: {loader.plugin_states().get(PLUGIN_NAME)}"
    module = sys.modules[MODULE_NAME]

    clock = SimpleNamespace(now=BASE_TIME)
    monkeypatch.setattr(module, "_now", lambda: clock.now)
    # 关系事件的「现在」跟着同一只假时钟走：否则事件总是落在真实今天，
    # 「跨 3 个自然日形成 growth」这条断言就永远不成立。
    monkeypatch.setattr(rel_events, "_now",
                        lambda: clock.now.isoformat(timespec="seconds"))

    db.ensure_user(UID)
    hooks = list(plugctx._AFTER_TURN_HOOKS.get(PLUGIN_NAME, []))
    providers = plugctx.plugin_context_providers(PLUGIN_NAME)
    assert len(hooks) == 1, f"应登记 1 个 after_turn 钩子: {hooks}"
    assert len(providers) == 1, f"应登记 1 个语境 provider: {providers}"
    try:
        yield SimpleNamespace(module=module, ctx=module._CTX, clock=clock,
                              hooks=hooks, provider=providers[0])
    finally:
        loader.unload_plugin(PLUGIN_NAME)
        loader._PLUGIN_STATE.pop(PLUGIN_NAME, None)


def _turn(focus_plugin, text: str, *, user_id: str = UID) -> None:
    """跑一轮 after_turn 钩子（等价于「这一轮真的提交完了」）。"""
    summary = plugctx.TurnSummary(
        user_id=user_id,
        turn_id="t_slice_c",
        text=text,
        reply="（回复）",
        persona_name="菟菚",
        committed_at=BASE_TIME.isoformat(),
    )
    for hook in focus_plugin.hooks:
        hook(summary)


def _state(focus_plugin, user_id: str = UID) -> dict:
    """插件落地状态（直接读插件私有 kv，验证的是磁盘形态而不是内存副本）。"""
    return dict(focus_plugin.ctx.storage.get(user_id, "mode_state", {}) or {})


def _client() -> TestClient:
    """最小 app（只挂插件管理路由），不触发主应用 startup。"""
    from backend.api import plugins as plugins_api

    app = FastAPI()
    app.include_router(plugins_api.router)
    return TestClient(app)


# --------------------------------------------------------------------------- #
# 1) L3 激活 turn.plugin_providers
# --------------------------------------------------------------------------- #


def test_assembler_injects_registered_provider_context() -> None:
    """登记的 provider 会被真实调用并拼成一条 system 注入；异常/探针安全跳过。"""
    sandbox = "v3c_provider_probe"
    calls: list[tuple[str, str]] = []

    class _Provider:
        def provide(self, user_id: str, text: str = "") -> str:
            calls.append((user_id, text))
            return "共创专注态：正围绕「重构」推进。"

    class _Boom:
        def provide(self, user_id: str, text: str = "") -> str:
            raise RuntimeError("provider 炸了（不许阻断主回复）")

    class _KeywordOnly:
        """只接受位置参数的「老签名」provider：关键字调用抛 TypeError 后要退化重试。"""

        def provide(self, user_id, text):
            return f"位置调用：{user_id}/{text}"

    def _two_args(user_id, text):
        return "可调用对象：两参"

    def _no_args():
        return "可调用对象：无参"

    assembler = UnifiedContextAssembler()
    ctx = plugctx.PluginContext(sandbox, None)
    try:
        ctx.register_context_provider(_Provider())
        ctx.register_context_provider(_Boom())
        ctx.register_context_provider(object())          # 纯探针：静默跳过
        ctx.register_context_provider({"id": "no-hooks"})  # dict 也是纯探针
        ctx.register_context_provider(_KeywordOnly())
        ctx.register_context_provider(_two_args)
        ctx.register_context_provider(_no_args)

        # 1.1) 快照接口：非临时轮能看到登记项，临时轮一律为空
        assert any(isinstance(p, _Provider) for p in assembler._plugin_context_providers(ephemeral=False))
        assert assembler._plugin_context_providers(ephemeral=True) == []

        providers = plugctx.plugin_context_providers(sandbox)
        turn = SimpleNamespace(user_id="u_ctx", text="帮我重构这段代码",
                               ephemeral=False, plugin_providers=providers, messages=[])
        assembler._inject_plugin_provider_context(turn)

        expected = "\n\n".join([
            "共创专注态：正围绕「重构」推进。",
            "位置调用：u_ctx/帮我重构这段代码",
            "可调用对象：两参",
            "可调用对象：无参",
        ])
        assert turn.messages == [{"role": "system", "content": expected}], turn.messages
        assert calls == [("u_ctx", "帮我重构这段代码")], "provider 应拿到本轮 user_id/text"

        # 1.2) 临时轮：什么都不注入（临时对话按契约不接插件上下文）
        ephemeral_turn = SimpleNamespace(user_id="u_ctx", text="随便聊聊", ephemeral=True,
                                         plugin_providers=providers, messages=[])
        assembler._inject_plugin_provider_context(ephemeral_turn)
        assert ephemeral_turn.messages == []

        # 1.3) 没有 provider：零注入、零异常
        empty_turn = SimpleNamespace(user_id="u_ctx", text="x", ephemeral=False,
                                     plugin_providers=[], messages=[])
        assembler._inject_plugin_provider_context(empty_turn)
        assert empty_turn.messages == []

        # 1.4) 全是空产出：不追加空 system 消息
        blank = SimpleNamespace(user_id="u_ctx", text="x", ephemeral=False,
                                plugin_providers=[type("Blank", (), {
                                    "provide": lambda self, user_id, text="": "   "})()],
                                messages=[])
        assembler._inject_plugin_provider_context(blank)
        assert blank.messages == []
    finally:
        plugctx.cleanup_plugin(sandbox)
    assert plugctx.plugin_context_providers(sandbox) == [], "卸载后 provider 不该残留"


# --------------------------------------------------------------------------- #
# 2) 目录包加载 + 配置 API
# --------------------------------------------------------------------------- #


def test_package_loads_as_package_and_config_api(focus_plugin) -> None:
    """``kind == "package"``；配置读写走 schema，非法值 400。"""
    st = loader.plugin_states()[PLUGIN_NAME]
    assert st["kind"] == "package", st
    assert st["loaded"] and not st["error"], st
    assert st["display_name"] == "共创专注态", st
    assert st["hooks"].get("after_turn") == 1 and st["hooks"].get("context_provider") == 1, st

    client = _client()
    url = f"/api/plugins/{PLUGIN_NAME}/config"
    r = client.get(url)
    assert r.status_code == 200, r.text
    body = r.json()
    assert [item["key"] for item in body["config_schema"]] == [
        "enabled", "focus_ttl_minutes", "enter_streak", "tone_style"], body["config_schema"]
    assert body["values"] == {
        "enabled": True, "focus_ttl_minutes": 45, "enter_streak": 2,
        "tone_style": "balanced"}, body["values"]
    assert body["defaults"] == body["values"]

    r = client.put(url, json={"values": {"tone_style": "concise", "enter_streak": 1}})
    assert r.status_code == 200, r.text
    assert r.json()["values"]["tone_style"] == "concise"
    # 不重载即可读到新值（config 实时读盘）
    assert focus_plugin.ctx.config.get("tone_style") == "concise"
    assert focus_plugin.ctx.config.get("enter_streak") == 1

    # 非法值被 schema 拦下，且不写半份配置
    for bad in ({"tone_style": "loud"}, {"enter_streak": 9}, {"enabled": "yes"},
                {"focus_ttl_minutes": 1}):
        r = client.put(url, json={"values": bad})
        assert r.status_code == 400, f"{bad} 应被拒绝：{r.status_code} {r.text}"
    assert focus_plugin.ctx.config.get("tone_style") == "concise", "被拒绝的写入不该生效"


# --------------------------------------------------------------------------- #
# 3) 状态转移
# --------------------------------------------------------------------------- #


def test_mode_transitions_companion_cocreate_exit_and_ttl(focus_plugin) -> None:
    """companion（零注入）→ 2 轮共创切入 → 显式退出回落 → TTL 过期回落。"""
    provider = focus_plugin.provider

    # 3.1) 默认态：日常陪伴，provider 返回 None（零额外 token）
    assert _state(focus_plugin) == {}, "初始不该有任何落地状态"
    assert provider.provide(UID, "在吗？") is None

    # 3.2) 第 1 轮共创信号：streak=1，尚未进入专注态
    _turn(focus_plugin, "一起写个接口吧")
    st = _state(focus_plugin)
    assert st["mode"] == "companion" and st["streak"] == 1, st
    assert provider.provide(UID, "继续") is None

    # 3.3) 第 2 轮：达到 enter_streak → 切入专注态，provider 带出主题
    _turn(focus_plugin, "帮我排查这个 bug")
    st = _state(focus_plugin)
    assert st["mode"] == "cocreate", st
    assert st["topic"] == "帮我排查这个 bug", st
    assert datetime.fromisoformat(st["expires_at"]) == BASE_TIME + timedelta(minutes=45)
    assert st["total_cocreate_turns"] == 1 and st["day_turns"] == 1, st

    hint = provider.provide(UID, "继续")
    assert isinstance(hint, str) and st["topic"] in hint, hint
    assert "cocreate" not in hint and "streak" not in hint, "提示里不许出现内部字段名/分数"

    # 3.4) 显式退出信号：立即回落，expires_at 清空
    _turn(focus_plugin, "先歇会儿，聊点别的")
    st = _state(focus_plugin)
    assert st["mode"] == "companion" and st["streak"] == 0 and st["expires_at"] == "", st
    assert provider.provide(UID, "继续") is None

    # 3.5) 显式切入词：一轮就够（不需要连续两轮）
    _turn(focus_plugin, "进入专注")
    assert _state(focus_plugin)["mode"] == "cocreate"
    assert provider.provide(UID, "继续") is not None

    # 3.6) TTL 过期：读时即回落（provider 立刻不再注入），钩子把回落写回磁盘
    focus_plugin.clock.now = BASE_TIME + timedelta(minutes=50)
    assert provider.provide(UID, "继续") is None, "过期后 provider 必须自动回落（零额外 token）"
    _turn(focus_plugin, "嗯嗯")
    st = _state(focus_plugin)
    assert st["mode"] == "companion" and st["streak"] == 0 and st["expires_at"] == "", st


def test_disabled_plugin_keeps_companion_and_stays_silent(focus_plugin) -> None:
    """关掉 enabled：不进入专注态、provider 永远 None（用户显式选择的静默）。"""
    client = _client()
    r = client.put(f"/api/plugins/{PLUGIN_NAME}/config", json={"values": {"enabled": False}})
    assert r.status_code == 200, r.text
    assert focus_plugin.ctx.config.get("enabled") is False

    _turn(focus_plugin, "进入专注")
    assert _state(focus_plugin) == {}, "禁用后不该写任何状态"
    assert focus_plugin.provider.provide(UID, "继续") is None


# --------------------------------------------------------------------------- #
# 4) 默契演化
# --------------------------------------------------------------------------- #


def _cocreate_day(focus_plugin, day_offset: int, *, extra_turns: int = 0) -> None:
    """在「基准日 + day_offset」这一天制造连续共创推进（4 轮足够触发里程碑）。"""
    focus_plugin.clock.now = BASE_TIME + timedelta(days=day_offset)
    for text in ("一起写个接口", "重构这段代码", "排查这个问题", "写个单测"):
        _turn(focus_plugin, text)
    for _ in range(extra_turns):
        _turn(focus_plugin, "继续改代码")


def test_milestone_is_idempotent_per_day_and_forms_growth(focus_plugin) -> None:
    """单日 3 轮共创幂等一条事件；跨 3 天形成 growth 长期气质。"""
    # 4.1) 第 1 天：第 2 轮进入专注态，随后累计到 3 轮共创 → 一条里程碑
    _cocreate_day(focus_plugin, 0)
    st = _state(focus_plugin)
    assert st["mode"] == "cocreate" and st["day_turns"] == 3, st
    assert st["last_milestone_day"] == BASE_TIME.date().isoformat(), st

    events = rel_events.active_events(UID, event_type="cocreation_milestone", limit=20)
    assert len(events) == 1, events
    assert events[0]["source_type"] == "plugin_cocreation"
    assert events[0]["payload"].get("topic"), events[0]
    assert events[0]["occurred_at"].startswith(BASE_TIME.date().isoformat()), events[0]

    # 4.2) 同日第 4 轮：不重复写
    _turn(focus_plugin, "继续改代码")
    assert _state(focus_plugin)["day_turns"] == 4
    assert len(rel_events.active_events(UID, event_type="cocreation_milestone", limit=20)) == 1, \
        "同一天最多一条里程碑"

    # 4.3) 单个日期不形成气质（relationship_style 要求 ≥3 个不同日期）
    assert rel_style.derive_style(UID, now=focus_plugin.clock.now)["forming"] is True

    # 4.4) 再补两个自然日 → 3 个不同日期 → growth
    _cocreate_day(focus_plugin, 1)
    _cocreate_day(focus_plugin, 2)
    events = rel_events.active_events(UID, event_type="cocreation_milestone", limit=20)
    assert len(events) == 3, [e["occurred_at"] for e in events]

    style = rel_style.derive_style(UID, now=focus_plugin.clock.now)
    assert style["forming"] is False, style
    assert style["style_ids"] == ["growth"], style
    assert "score" not in str(style) and "weight" not in str(style), "不得向 UI 泄漏分数"

    # 4.5) behavior 提示跟得上（growth 的措辞兼顾共同目标与协作默契）
    from backend.orchestration.behavior_lines import _STYLE_HINT_TEXT

    assert "默契" in _STYLE_HINT_TEXT["growth"], _STYLE_HINT_TEXT["growth"]


# --------------------------------------------------------------------------- #
# 5) 卸载清理
# --------------------------------------------------------------------------- #


def test_unload_removes_hooks_and_provider() -> None:
    """``unload_plugin`` 之后：after_turn 钩子、语境 provider、模块缓存全部摘掉。"""
    loader._disabled_cache = None
    assert loader.load_plugin(PLUGIN_DIR) == PLUGIN_NAME, loader.plugin_states().get(PLUGIN_NAME)
    provider = plugctx.plugin_context_providers(PLUGIN_NAME)[0]
    assert plugctx._AFTER_TURN_HOOKS.get(PLUGIN_NAME), "加载后应有 after_turn 钩子"
    assert plugctx.has_after_turn_hooks() is True

    loader.unload_plugin(PLUGIN_NAME)

    assert plugctx._AFTER_TURN_HOOKS.get(PLUGIN_NAME) is None
    assert plugctx._BEFORE_TOOL_HOOKS.get(PLUGIN_NAME) is None
    assert plugctx._AFTER_TOOL_HOOKS.get(PLUGIN_NAME) is None
    assert plugctx.plugin_context_providers(PLUGIN_NAME) == []
    assert all(p is not provider for p in plugctx.plugin_context_providers()), "总览里不该残留"
    assert MODULE_NAME not in sys.modules, "卸载要清掉插件模块缓存"
    assert PLUGIN_NAME not in loader.plugin_states(), "卸载后不该有插件状态"


if __name__ == "__main__":  # pragma: no cover - 手工单跑入口
    print("请用 pytest 运行：python -m pytest tests/test_cocreation_focus.py -q")
