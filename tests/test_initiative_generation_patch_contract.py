# -*- coding: utf-8 -*-
"""生成层的「门面补丁跟随」回归测试（刀 2 补充）。

背景：生成层从 initiative.py 迁到 initiative_generation.py 之后，实现内部原先
是模块全局查找的名字（`chat` / `build_system_prompt` / `load_state` /
`_last_chat_ts` / `stage_of` / `db` / `config` / `_message` / `_PROACTIVE_VARIANT_KEY`，
以及本层三个互相调用的函数）必须改成经门面读取，否则 `patch.object(initiative, "xxx", ...)`
与 `patch("backend.core.initiative.xxx")` 会静默失效。

为什么必须单独写一份：`test_initiative_generation_contract.py`（刀 0）只用
`generate_proactive_content` 覆盖了「先图后 prompt / 走线程池 / 截断 200 字」，
它把 `_mark_proactive_variant_used`、`_build_proactive_prompt` 等一律换成
`lambda u: None` 这类 **no-op** 替身——no-op 同时抹掉了「有没有被调用」这个信号。
`generate_proactive_message` 与 `_generate_proactive_image` 的**实现体**在刀 0 契约里
从未被执行（`_generate_proactive_image` 每次都被整体替换掉）。

因此本文件的每条都是「打补丁 → 若实现仍读本地符号则断言失败」的形态，
且涉及「有没有被调用」的地方**一律用计次 spy，不用 no-op**。（少数几条测的是
"不得调用/返回什么"，它们不靠 spy 计数，别误读成计次断言。）
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("TZTUZHAN_DATA_DIR", tempfile.mkdtemp(prefix="tztuzhan_test_genpatch_"))
os.environ.setdefault("MEMORY_V2", "0")

from backend.core import initiative as ini  # noqa: E402
from backend.core.userdb import db  # noqa: E402

ok = True
USER_ROW = {"affection": 80, "nickname_pref": "", "lover_confirm": 0}


def check(name, cond, detail=""):
    global ok
    ok &= bool(cond)
    print(("OK   " if cond else "FAIL ") + name + (f"  {detail}" if detail else ""))


class Ctx:
    def __init__(self, parts):
        self.parts = parts
        self.entered = []

    def __enter__(self):
        for p in self.parts:
            p.__enter__()
            self.entered.append(p)
        return self

    def __exit__(self, *exc):
        for p in reversed(self.entered):
            p.__exit__(*exc)
        return False


@pytest.fixture(autouse=True)
def _module_state(isolated_data_dir):
    """收集期不留全局 DB 副作用：用例执行时（数据目录已隔离）再初始化。"""
    db.ensure_user("gp-u1")
    yield


# ------------------------------------------------- generate_proactive_message
async def test_message_prompt_and_chat_followed():
    """generate_proactive_message 的三个外部依赖必须经门面取。

    该函数的实现体在刀 0 契约里**从未被执行**（刀 0 只测 generate_proactive_content）。
    """
    seen = {"build": [], "chat": [], "mark": [], "to_thread": []}

    def fake_build(uid, *, has_image=False):
        seen["build"].append((uid, has_image))
        return [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]

    async def fake_chat(msgs, **kw):
        seen["chat"].append((msgs, kw))
        return "  归来文本  "

    def fake_mark(uid):
        seen["mark"].append(uid)

    async def fake_to_thread(fn, *a, **k):
        seen["to_thread"].append(getattr(fn, "__name__", "fn"))
        return fn(*a, **k)

    with Ctx([
        patch.object(ini, "_build_proactive_prompt", new=fake_build),
        patch.object(ini, "chat", new=fake_chat),
        patch.object(ini, "_mark_proactive_variant_used", new=fake_mark),
        patch("backend.core.initiative.asyncio.to_thread", new=fake_to_thread),
    ]):
        text = await ini.generate_proactive_message("gp-u1")

    check("message 经门面 _build_proactive_prompt", seen["build"] == [("gp-u1", False)], str(seen["build"]))
    check("message 的 prompt 构造走线程池（经门面 asyncio.to_thread）",
          seen["to_thread"] == ["fake_build"], str(seen["to_thread"]))
    check("message 经门面 chat", len(seen["chat"]) == 1, str(len(seen["chat"])))
    kw = seen["chat"][0][1] if seen["chat"] else {}
    check("chat 参数 max_tokens=100/temperature=0.85/thinking=False",
          (kw.get("max_tokens"), kw.get("temperature"), kw.get("thinking")) == (100, 0.85, False), str(kw))
    check("返回文案已 strip", text == "归来文本", repr(text))
    check("成功路径经门面 _mark_proactive_variant_used 记一次",
          seen["mark"] == ["gp-u1"], str(seen["mark"]))


async def test_message_mark_not_called_on_blank_or_error():
    """`text.strip()[:200] or None` 的语义：纯空白与异常都不得登记变体冷却。"""
    marks = []

    def fake_build(uid, *, has_image=False):
        return [{"role": "user", "content": "u"}]

    async def blank_chat(*a, **k):
        return "   "

    with Ctx([
        patch.object(ini, "_build_proactive_prompt", new=fake_build),
        patch.object(ini, "chat", new=blank_chat),
        patch.object(ini, "_mark_proactive_variant_used", new=lambda u: marks.append(u)),
    ]):
        r1 = await ini.generate_proactive_message("gp-u1")

    async def boom_chat(*a, **k):
        raise RuntimeError("llm 挂了")

    with Ctx([
        patch.object(ini, "_build_proactive_prompt", new=fake_build),
        patch.object(ini, "chat", new=boom_chat),
        patch.object(ini, "_mark_proactive_variant_used", new=lambda u: marks.append(u)),
    ]):
        r2 = await ini.generate_proactive_message("gp-u1")

    check("纯空白返回 None", r1 is None, repr(r1))
    check("chat 异常返回 None", r2 is None, repr(r2))
    check("失败路径不登记变体冷却", marks == [], str(marks))


async def test_message_prompt_none_short_circuits():
    """prompt 构造返回 None 时不得调 LLM。"""
    chatted = []

    async def fake_chat(*a, **k):
        chatted.append(1)
        return "不该出现"

    with Ctx([
        patch.object(ini, "_build_proactive_prompt", new=lambda uid, **k: None),
        patch.object(ini, "chat", new=fake_chat),
    ]):
        r = await ini.generate_proactive_message("gp-u1")
    check("prompt 为 None 时直接返回 None 且不调 LLM", r is None and chatted == [], f"{r}/{chatted}")


# ------------------------------------------------- _generate_proactive_image
async def test_image_state_and_last_chat_followed():
    """`_generate_proactive_image` 的实现体在刀 0 契约里从未执行。

    load_state / _last_chat_ts 必须经门面取：分别用「门面替身返回的特征值」验证——
    若实现改用本地 import，拿到的是真实状态与真实最后聊天时间，特征值对不上。
    """
    seen = {}

    class FakeState:
        stage = "STAGE-FROM-FACADE"
        emotion = "EMOTION-FROM-FACADE"
        energy = 63

    def fake_load_state(uid):
        seen["load_state"] = uid
        return FakeState()

    def fake_last_chat(uid):
        seen["last_chat"] = uid
        return time.time() - 6 * 3600  # 6 小时前

    def fake_decide(**kw):
        seen["decide"] = kw
        return type("Decision", (), {"create": False})()

    with Ctx([
        patch.object(ini, "load_state", new=fake_load_state),
        patch.object(ini, "_last_chat_ts", new=fake_last_chat),
        patch("backend.core.imagegen.enabled", new=lambda: True),
        patch("backend.core.proactive_media.decide_proactive_image", new=fake_decide),
    ]):
        r = await ini._generate_proactive_image("gp-u1")

    check("图片层经门面 load_state", seen.get("load_state") == "gp-u1", str(seen.get("load_state")))
    check("图片层经门面 _last_chat_ts", seen.get("last_chat") == "gp-u1", str(seen.get("last_chat")))
    kw = seen.get("decide") or {}
    check("decide 收到门面 state 的 stage/emotion/energy",
          (kw.get("stage"), kw.get("emotion"), kw.get("energy")) == ("STAGE-FROM-FACADE", "EMOTION-FROM-FACADE", 63),
          str({k: kw.get(k) for k in ("stage", "emotion", "energy")}))
    check("gap_hours 由门面 _last_chat_ts 算出（≈6）",
          isinstance(kw.get("gap_hours"), float) and 5.9 <= kw["gap_hours"] <= 6.1, str(kw.get("gap_hours")))
    check("imagegen.enabled() 的返回值进了 enabled/image_service_enabled",
          kw.get("enabled") == ini.config.proactive_image_enabled and kw.get("image_service_enabled") is True,
          str({k: kw.get(k) for k in ("enabled", "image_service_enabled")}))
    check("chance_percent / min_mood 取 config 现值",
          kw.get("chance_percent") == ini.config.proactive_image_chance_percent
          and kw.get("min_mood") == ini.config.proactive_image_min_mood,
          str({k: kw.get(k) for k in ("chance_percent", "min_mood")}))
    roll_calls = []

    def fake_randrange(n):
        roll_calls.append(n)
        return 42

    with Ctx([
        patch.object(ini, "load_state", new=lambda uid: type("S", (), {"stage": "s", "emotion": "e", "energy": 1})()),
        patch.object(ini, "_last_chat_ts", new=lambda uid: None),
        patch("backend.core.imagegen.enabled", new=lambda: True),
        patch("backend.core.proactive_media.decide_proactive_image", new=fake_decide),
        patch("random.randrange", new=fake_randrange),
    ]):
        await ini._generate_proactive_image("gp-u1")
    check("roll 来自 random.randrange(100) 的返回值",
          roll_calls == [100] and (seen.get("decide") or {}).get("roll") == 42,
          f"{roll_calls}/{(seen.get('decide') or {}).get('roll')}")
    check("决策不建图时返回 None", r is None, str(r))


async def test_image_success_path_builds_url():
    """成功路径必须返回 /api/images/<文件名>，且文件名取自生成结果。"""
    def fake_decide(**kw):
        return type("Decision", (), {"create": True, "mode": "selfie"})()

    asked = {}

    def fake_prompt(mode):
        asked["mode"] = mode
        return "提示词"

    async def fake_generate(prompt):
        asked["prompt"] = prompt
        return r"D:\somewhere\dir\abc123.png"

    with Ctx([
        patch.object(ini, "load_state", new=lambda uid: type("S", (), {"stage": "熟悉", "emotion": "平静", "energy": 50})()),
        patch.object(ini, "_last_chat_ts", new=lambda uid: None),
        patch("backend.core.imagegen.enabled", new=lambda: True),
        patch("backend.core.imagegen.generate", new=fake_generate),
        patch("backend.core.proactive_media.decide_proactive_image", new=fake_decide),
        patch("backend.core.proactive_media.proactive_image_prompt", new=fake_prompt),
    ]):
        r = await ini._generate_proactive_image("gp-u1")

    check("建图成功返回 /api/images 路径", r == "/api/images/abc123.png", str(r))
    check("提示词按 decision.mode 生成", asked.get("mode") == "selfie" and asked.get("prompt") == "提示词", str(asked))


# ------------------------------------------------- generate_proactive_content
async def test_content_message_followed():
    """patch 门面的 _message，返回对象必须用替身（否则补丁静默失效）。

    同时覆盖 content 成功路径的变体冷却登记：刀 0 契约在本路径上把
    `_mark_proactive_variant_used` 换成 no-op，删掉实现里的调用也不会红。
    """
    sentinel = {"text": "PATCHED-BY-FACADE", "image": "/api/images/x.png"}
    marks = []
    got_args = {}

    def fake_message(text, image=None):
        got_args["args"] = (text, image)
        return dict(sentinel)

    with Ctx([
        patch.object(ini, "_generate_proactive_image", new=_async_none),
        patch.object(ini, "_build_proactive_prompt", new=lambda uid, **k: [{"role": "user", "content": "u"}]),
        patch.object(ini, "chat", new=_async_text("正文")),
        patch.object(ini, "_mark_proactive_variant_used", new=lambda u: marks.append(u)),
        patch.object(ini, "_message", new=fake_message),
    ]):
        msg = await ini.generate_proactive_content("gp-u1")
    check("content 返回经门面 _message 构造", msg == sentinel, str(msg))
    check("_message 收到 (正文, None)：替身不是空壳",
          got_args.get("args") == ("正文", None), str(got_args.get("args")))
    check("content 成功路径经门面 _mark 记一次", marks == ["gp-u1"], str(marks))


async def _async_none(*a, **k):
    return None


def _async_text(text):
    async def fn(*a, **k):
        return text
    return fn


# ------------------------------------------------- 门面整体替换（ini.db / ini.config）
async def test_db_and_config_rebinding_followed():
    """整体替换门面的 `db` / `config` 绑定，实现必须跟随。

    为什么单靠 `patch.object(db, "get_user")` 不够：那是改**共享实例的属性**，
    新模块就算本地 `from .userdb import db` 也能命中——区分不出「走门面」与「本地导入」。
    只有整体换掉门面绑定，才能证明实现读的是门面当前属性（GPT 审查建议补的类型）。
    """
    seen = {}

    class FakeDb:
        @staticmethod
        def get_user(uid):
            seen["get_user"] = uid
            return USER_ROW

        @staticmethod
        def facts_not_for_proactive(uid):
            seen["facts"] = uid
            return ["禁提-A", "禁提-B"]

    class FakeConfig:
        # 三个值都与真实 config 默认值不同（真实为 True / 20 / 50），
        # 这样任何一个字段退回本地 config 都会让下面的三元组对不上。
        proactive_image_enabled = False
        proactive_image_chance_percent = 7
        proactive_image_min_mood = 8

    with Ctx([
        patch.object(ini, "db", new=FakeDb()),
        patch.object(ini, "_PROACTIVE_VARIANT_KEY", {}),
        patch.object(ini, "build_system_prompt", new=lambda **k: "SYS"),
        patch.object(ini, "load_state", new=lambda uid: type("S", (), {})()),
        patch.object(ini, "_last_chat_ts", new=lambda uid: None),
        patch("backend.core.features.flag", new=lambda name: False),
    ]):
        msgs = ini._build_proactive_prompt("gp-u5")

    text = msgs[1]["content"] if msgs else ""
    check("prompt 经门面 db.get_user", seen.get("get_user") == "gp-u5", str(seen.get("get_user")))
    check("prompt 经门面 db.facts_not_for_proactive", seen.get("facts") == "gp-u5", str(seen.get("facts")))
    check("禁提事实来自门面替身并进入 prompt", "禁提-A" in text and "禁提-B" in text, text[-60:])

    decide_kw = {}

    def fake_decide(**kw):
        decide_kw.update(kw)
        return type("Decision", (), {"create": False})()

    with Ctx([
        patch.object(ini, "config", new=FakeConfig()),
        patch.object(ini, "load_state", new=lambda uid: type("S", (), {"stage": "s", "emotion": "e", "energy": 1})()),
        patch.object(ini, "_last_chat_ts", new=lambda uid: None),
        patch("backend.core.imagegen.enabled", new=lambda: True),
        patch("backend.core.proactive_media.decide_proactive_image", new=fake_decide),
    ]):
        await ini._generate_proactive_image("gp-u5")

    check("图片层经门面 config 三个字段（哨兵值与真实默认值全不同）",
          (decide_kw.get("enabled"), decide_kw.get("chance_percent"), decide_kw.get("min_mood")) == (False, 7, 8),
          str({k: decide_kw.get(k) for k in ("enabled", "chance_percent", "min_mood")}))


# ------------------------------------------------- 变体键所有权
async def test_prompt_stage_and_system_prompt_followed():
    """`stage_of` / `build_system_prompt` 必须经门面取。

    全仓原本**没有任何测试 patch 过 `ini.stage_of`**，它是最典型的「同模块裸名」面：
    实现若改成 `from .state import stage_of` 直接调，行为看起来一样，补丁却静默失效。
    """
    seen = {}

    def fake_stage(affection):
        seen["stage_of"] = affection
        return "STAGE-FROM-FACADE"

    def fake_sys(**kw):
        seen["sys"] = kw
        return "SYS-FROM-FACADE"

    with Ctx([
        patch.object(db, "get_user", new=lambda uid: USER_ROW),
        patch.object(ini, "stage_of", new=fake_stage),
        patch.object(ini, "build_system_prompt", new=fake_sys),
        patch.object(ini, "load_state", new=lambda uid: type("S", (), {})()),
        patch.object(ini, "_last_chat_ts", new=lambda uid: None),
        patch.object(db, "facts_not_for_proactive", new=lambda uid: []),
        patch.object(ini, "_PROACTIVE_VARIANT_KEY", {}),
        patch("backend.core.features.flag", new=lambda name: False),
    ]):
        msgs = ini._build_proactive_prompt("gp-u3")

    check("stage_of 经门面且收到好感度 80", seen.get("stage_of") == 80, str(seen.get("stage_of")))
    check("build_system_prompt 经门面且 stage 来自门面替身",
          (seen.get("sys") or {}).get("stage") == "STAGE-FROM-FACADE",
          str((seen.get("sys") or {}).get("stage")))
    check("system prompt 正文用门面返回的字符串",
          bool(msgs) and msgs[0]["content"].startswith("SYS-FROM-FACADE"), str(msgs)[:200])


async def test_variant_key_rebinding_followed():
    """实现必须每次现取 `ini._PROACTIVE_VARIANT_KEY`，不能在模块内缓存一份。

    若实现把门面字典在导入时缓存成模块级变量，或自建一份，则门面重新绑定后
    写入会落到旧字典，本条变红。
    """
    fresh: dict[str, str] = {}
    original = ini._PROACTIVE_VARIANT_KEY  # 门面当前那份（patch 结束后会还原成它）
    original.pop("gp-u2", None)
    with Ctx([
        patch.object(ini, "_PROACTIVE_VARIANT_KEY", fresh),
        patch.object(db, "get_user", new=lambda uid: USER_ROW),
        patch.object(ini, "build_system_prompt", new=lambda **k: "sys"),
        patch.object(ini, "load_state", new=lambda uid: type("S", (), {})()),
        patch.object(ini, "_last_chat_ts", new=lambda uid: None),
        patch.object(db, "facts_not_for_proactive", new=lambda uid: []),
        patch("backend.core.features.flag", new=lambda name: False),
    ]):
        msgs = ini._build_proactive_prompt("gp-u2")
    check("prompt 正常构造", isinstance(msgs, list) and len(msgs) == 2, str(type(msgs)))
    check("重新绑定后的门面字典收到写入", fresh.get("gp-u2") == "", str(fresh))
    check("原字典没被写入（实现没缓存旧引用）", "gp-u2" not in original, str(original))

    # 反向：预置变体到**重新绑定后的**字典，真实 mark 必须从这份里 pop 出来并登记下游
    fresh["gp-u2"] = "v-rebound"
    marked = []
    with Ctx([
        patch.object(ini, "_PROACTIVE_VARIANT_KEY", fresh),
        patch("backend.core.greeting_material.mark_variant_used",
              new=lambda uid, vid: marked.append((uid, vid))),
    ]):
        ini._mark_proactive_variant_used("gp-u2")
    check("mark 从重新绑定后的字典取到变体并登记", marked == [("gp-u2", "v-rebound")], str(marked))
    check("mark 之后该字典键被 pop", "gp-u2" not in fresh, str(fresh))


async def main():
    await test_message_prompt_and_chat_followed()
    await test_message_mark_not_called_on_blank_or_error()
    await test_message_prompt_none_short_circuits()
    await test_image_state_and_last_chat_followed()
    await test_image_success_path_builds_url()
    await test_content_message_followed()
    await test_db_and_config_rebinding_followed()
    await test_prompt_stage_and_system_prompt_followed()
    await test_variant_key_rebinding_followed()
    print("\n=== 生成层门面补丁跟随测试：全部通过 ===" if ok else "\n=== 有失败项 ===")
    if not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
