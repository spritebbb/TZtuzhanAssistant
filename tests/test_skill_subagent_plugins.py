# -*- coding: utf-8 -*-
"""``plugins/skill`` 与 ``plugins/subagent`` 目录包回归（Part 1 收口）：manifest
声明的配置必须**真的作用到工具行为**，且读坏时回退默认。

两类断言：

1. ``skill``：``max_results`` 截断 + 尾部标注总数（命中与「无匹配列出全部」两条
   分支都算），``fallback_list_all=False`` 时无匹配直接回「未找到」——这是**正常
   空结果**，不是 ``tool_failure``（调用方据此判断"该换个词"而不是"工具坏了"）；
2. ``subagent``：``temperature`` / ``max_tokens`` / ``system_prompt`` 真的透传到
   ``llm.chat(...)``（不是只写进 manifest 就完事），空提示词回退内置默认，
   无 ctx 时三项全部回退默认。

不依赖真实 LLM/网络/技能目录：``load_catalog`` 与 ``llm.chat`` 都被替身接管。
独立可跑：``python tests/test_skill_subagent_plugins.py``；也由 pytest 原生收集。
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.core import llm  # noqa: E402
from backend.plugins import loader  # noqa: E402
from backend.tools.base import ToolFailure  # noqa: E402
from plugins.skill import plugin as skill  # noqa: E402
from plugins.subagent import plugin as subagent  # noqa: E402


# ---- 极简 ctx 替身：两个插件都只用到 ctx.config.get(key, default) ----

class _FakeConfig:
    def __init__(self, values: dict | None = None) -> None:
        self._values = dict(values or {})

    def get(self, key: str, default=None):
        return self._values.get(key, default)


class _FakeCtx:
    def __init__(self, values: dict | None = None) -> None:
        self.config = _FakeConfig(values)


@pytest.fixture(autouse=True)
def _reset_ctx():
    """每个用例前后把两个模块的 _ctx 归零，配置不跨用例泄漏。"""
    skill._ctx = subagent._ctx = None
    try:
        yield
    finally:
        skill._ctx = subagent._ctx = None


def _fake_skills(count: int) -> list:
    """造 count 个假技能（名字可被 query 命中/不命中）。"""
    return [SimpleNamespace(name=f"skill_{i:02d}", description=f"第 {i} 个技能",
                            triggers=[f"kw{i}"], content="")
            for i in range(count)]


# ============================ 1) skill ============================


def test_skill_search_truncates_with_max_results(monkeypatch) -> None:
    """max_results=5：只列 5 条，末尾标注「共 12 个，仅显示前 5」。"""
    skills = _fake_skills(12)
    monkeypatch.setattr(skill, "load_catalog", lambda: skills)
    skill._ctx = _FakeCtx({"max_results": 5})

    out = skill._skill_search("")
    entries = [line for line in out.splitlines() if line.startswith("- **")]
    assert len(entries) == 5, out
    assert "…（共 12 个，仅显示前 5）" in out, out
    assert entries[0].startswith("- **skill_00**"), entries[0]

    # 命中的分支同样受 max_results 约束（query 命中全部 12 个）
    out_q = skill._skill_search("技能")
    assert len([line for line in out_q.splitlines() if line.startswith("- **")]) == 5, out_q
    assert "…（共 12 个，仅显示前 5）" in out_q, out_q

    # 条数没超过上限时不加省略行
    skill._ctx = _FakeCtx({"max_results": 20})
    out_all = skill._skill_search("")
    assert len([line for line in out_all.splitlines() if line.startswith("- **")]) == 12
    assert "仅显示前" not in out_all, out_all
    print("[OK] skill_search：max_results 截断 + 尾部标注总数（两条分支）")


def test_skill_search_fallback_list_all_off(monkeypatch) -> None:
    """fallback_list_all=False 且无匹配：回「未找到」，且**不是** tool_failure。"""
    skills = _fake_skills(3)
    monkeypatch.setattr(skill, "load_catalog", lambda: skills)
    skill._ctx = _FakeCtx({"fallback_list_all": False})

    out = skill._skill_search("完全不存在的关键词zzz")
    assert out == "（未找到与查询匹配的技能）", repr(out)
    assert not isinstance(out, ToolFailure), "空结果是正常输出，不该是 tool_failure"

    # 默认 True：同样无匹配时兜底列出全部（避免 LLM 误判"技能库为空"）
    skill._ctx = None
    out_default = skill._skill_search("完全不存在的关键词zzz")
    assert "以下是全部可用技能" in out_default, out_default
    assert "skill_00" in out_default and "skill_02" in out_default
    assert not isinstance(out_default, ToolFailure)
    print("[OK] skill_search：fallback_list_all=False 返回空结果，默认兜底列全部")


def test_skill_search_truncated_fallback_branch(monkeypatch) -> None:
    """兜底分支也吃 max_results（技能库很大时不能整库灌进上下文）。"""
    skills = _fake_skills(12)
    monkeypatch.setattr(skill, "load_catalog", lambda: skills)
    skill._ctx = _FakeCtx({"fallback_list_all": True, "max_results": 5})

    out = skill._skill_search("zzz不存在")
    assert "以下是全部可用技能" in out, out
    assert len([line for line in out.splitlines() if line.startswith("- **")]) == 5, out
    assert "…（共 12 个，仅显示前 5）" in out, out
    print("[OK] skill_search：兜底列出全部分支同样受 max_results 约束")


def test_skill_search_empty_catalog(monkeypatch) -> None:
    """技能库为空时照旧回「暂无可用技能」（与配置无关）。"""
    monkeypatch.setattr(skill, "load_catalog", list)
    skill._ctx = _FakeCtx({"fallback_list_all": False})
    assert skill._skill_search("") == "（暂无可用技能）"
    print("[OK] skill_search：空技能库文案不变")


# ============================ 2) subagent ============================


def _capture_chat(monkeypatch) -> dict:
    """把 llm.chat 换成记录入参的替身，返回捕获字典。"""
    captured: dict = {}
    llm.reset_task_usage(budget=None)

    async def _fake_chat(messages, **kwargs):
        captured["messages"] = messages
        captured.update(kwargs)
        return "子代理结果"

    monkeypatch.setattr(llm, "chat", _fake_chat)
    return captured


def test_subagent_passes_config_to_llm(monkeypatch) -> None:
    """temperature / max_tokens / system_prompt 三项都透传给 llm.chat。"""
    captured = _capture_chat(monkeypatch)
    subagent._ctx = _FakeCtx({"temperature": 0.9, "max_tokens": 512,
                              "system_prompt": "你是严格审查员，只输出问题清单。"})

    out = asyncio.run(subagent._agent_run("审查这段代码"))
    assert out == "子代理结果", out
    assert captured["temperature"] == 0.9, captured
    assert captured["max_tokens"] == 512, captured
    assert captured["messages"][0] == {
        "role": "system", "content": "你是严格审查员，只输出问题清单。"}, captured["messages"][0]
    assert captured["messages"][1] == {"role": "user", "content": "审查这段代码"}

    # background 拼装逻辑不受配置影响
    captured.clear()
    asyncio.run(subagent._agent_run("任务", "背景信息"))
    user_msg = captured["messages"][1]["content"]
    assert "[任务背景信息]" in user_msg and "背景信息" in user_msg and "任务" in user_msg
    print("[OK] subagent：三项配置透传 llm.chat（背景拼装不变）")


def test_subagent_defaults_without_ctx(monkeypatch) -> None:
    """无 ctx：默认 0.3 / 2048 / 内置中性系统提示词。"""
    captured = _capture_chat(monkeypatch)
    subagent._ctx = None

    asyncio.run(subagent._agent_run("随便一个任务"))
    assert captured["temperature"] == pytest.approx(0.3), captured
    assert captured["max_tokens"] == 2048, captured
    assert captured["messages"][0]["content"] == subagent._SUBAGENT_SYSTEM
    print("[OK] subagent：无 ctx 回退 0.3 / 2048 / 内置提示词")


def test_subagent_empty_system_prompt_falls_back(monkeypatch) -> None:
    """system_prompt 写成空串/空白：回退内置默认（空提示词等于放羊）。"""
    captured = _capture_chat(monkeypatch)
    for blank in ("", "   \n\t "):
        subagent._ctx = _FakeCtx({"system_prompt": blank})
        asyncio.run(subagent._agent_run("任务"))
        assert captured["messages"][0]["content"] == subagent._SUBAGENT_SYSTEM, repr(blank)
    print("[OK] subagent：空 system_prompt 回退内置默认")


def test_subagent_bad_config_falls_back(monkeypatch) -> None:
    """类型不对 / 越界：逐项回退默认，不会把坏值透给 LLM。"""
    captured = _capture_chat(monkeypatch)
    subagent._ctx = _FakeCtx({"temperature": "很高", "max_tokens": True,
                              "system_prompt": 123})
    asyncio.run(subagent._agent_run("任务"))
    assert captured["temperature"] == pytest.approx(0.3), captured
    assert captured["max_tokens"] == 2048, captured
    assert captured["messages"][0]["content"] == subagent._SUBAGENT_SYSTEM

    # 越界（temperature>1.5 / max_tokens>8192）同样回退默认
    captured.clear()
    subagent._ctx = _FakeCtx({"temperature": 2.5, "max_tokens": 99999})
    asyncio.run(subagent._agent_run("任务"))
    assert captured["temperature"] == pytest.approx(0.3), captured
    assert captured["max_tokens"] == 2048, captured
    print("[OK] subagent：坏配置/越界逐项回退默认")


def test_manifests_match_code_defaults() -> None:
    """manifest 声明的默认值必须等于代码里的默认值（两边漂移会让面板/行为打架）。"""
    sub_manifest = json.loads(
        (ROOT / "plugins" / "subagent" / "manifest.json").read_text(encoding="utf-8"))
    schema = {item["key"]: item for item in loader.normalize_config_schema(sub_manifest)}
    assert set(schema) == {"temperature", "max_tokens", "system_prompt"}, schema
    assert schema["temperature"]["default"] == pytest.approx(subagent._DEFAULT_TEMPERATURE)
    assert schema["max_tokens"]["default"] == subagent._DEFAULT_MAX_TOKENS
    assert schema["system_prompt"]["default"] == subagent._SUBAGENT_SYSTEM
    assert schema["system_prompt"]["max_length"] == subagent._SYSTEM_PROMPT_MAX_LEN

    skill_manifest = json.loads(
        (ROOT / "plugins" / "skill" / "manifest.json").read_text(encoding="utf-8"))
    s_schema = {item["key"]: item
                for item in loader.normalize_config_schema(skill_manifest)}
    assert set(s_schema) == {"max_results", "fallback_list_all"}, s_schema
    assert s_schema["max_results"]["default"] == skill._DEFAULT_MAX_RESULTS
    assert s_schema["fallback_list_all"]["default"] is skill._DEFAULT_FALLBACK_LIST_ALL
    print("[OK] manifest 默认值与插件代码默认值一致")


def main() -> None:
    """原生入口：只跑不依赖 monkeypatch 的一项（manifest / 代码默认值对齐）。"""
    test_manifests_match_code_defaults()
    print("\n=== plugins/skill + plugins/subagent 目录包: 手工单跑通过 ===")


if __name__ == "__main__":
    main()
