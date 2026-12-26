# -*- coding: utf-8 -*-
"""initiative 生成层 / 次级源顺序 / 备料 契约测试（刀 0 第五批）。

锁定点（迁移前后必须一致）：

生成层
  1. generate_proactive_content 是「先生成图片 → 再用 has_image=bool(image) 构造 prompt」。
     顺序反了会让 LLM 拿到错误的 has_image 提示（无图却说"我做了张图"）。
  2. _build_proactive_prompt 必须经 asyncio.to_thread 执行（内部有同步 Chroma 检索）；
     改成直接 await/调用会阻塞事件循环。
  3. 图片全链失败一律退化为纯文字，不能因图片失败整条不发。
  4. 文案截断 200 字；空文案返回 None。
  5. _PROACTIVE_VARIANT_KEY[user_id] 在 prompt 构造时**总会写入**（无变体写空串）；
     _mark_proactive_variant_used 只有拿到非空变体才登记冷却，且用 pop 清键。

次级源
  6. 11 个 proposer 的顺序是行为契约（谁先命中谁出牌，命中即 return True）。

备料
  7. _prepare_attempted_today 在**进入仲裁之前**就登记（P3-33：否则 LLM 持续故障时
     每个冷却周期都重跑 45s 工具轮，一天可达约 90 次）。
  8. 备料结果为空时降级为普通约定跟进（_generate_promise_followup）。
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("TZTUZHAN_DATA_DIR", tempfile.mkdtemp(prefix="tztuzhan_test_gen_"))
os.environ.setdefault("MEMORY_V2", "0")

from unittest.mock import patch  # noqa: E402

from backend.core import initiative as ini  # noqa: E402
from backend.core.userdb import db  # noqa: E402

ok = True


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


os.environ.setdefault("TZTUZOAN_TODAY", "")


@pytest.fixture(autouse=True)
def _module_state(isolated_data_dir):
    """收集期不留全局 DB 副作用：用例执行时（数据目录已隔离）再初始化。"""
    db.ensure_user("gen-u1")
    db.set_affection("gen-u1", 80) if hasattr(db, "set_affection") else None
    yield


USER_ROW = {"affection": 80, "nickname_pref": "", "lover_confirm": 0}


# ---------------------------------------------------------------- 生成层
async def test_image_generated_before_prompt():
    """图片先生成，prompt 构造拿到的 has_image 必须与图片结果一致。"""
    order = []
    seen_has_image = {}

    async def fake_image(_uid):
        order.append("image")
        return "/api/images/a.png"

    def fake_build(_uid, *, has_image=False):
        order.append("prompt")
        seen_has_image["v"] = has_image
        return [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]

    async def fake_chat(*a, **k):
        return "你好呀"

    with patch.object(ini, "_generate_proactive_image", new=fake_image), \
         patch.object(ini, "_build_proactive_prompt", new=fake_build), \
         patch.object(ini, "chat", new=fake_chat), \
         patch.object(ini, "_mark_proactive_variant_used", new=lambda u: None), \
         patch("backend.core.initiative.asyncio.to_thread",
               new=AsyncMock(side_effect=lambda fn, *a, **k: fn(*a, **k))):
        msg = await ini.generate_proactive_content("gen-u1")
    check("先图后 prompt", order == ["image", "prompt"], str(order))
    check("prompt 收到 has_image=True", seen_has_image.get("v") is True, str(seen_has_image))
    check("返回带图片的消息", msg == {"text": "你好呀", "image": "/api/images/a.png"}, str(msg))


async def test_image_failure_degrades_to_text():
    async def no_image(_uid):
        return None

    def fake_build(_uid, *, has_image=False):
        return [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]

    async def fake_chat(*a, **k):
        return "只有文字"

    with patch.object(ini, "_generate_proactive_image", new=no_image), \
         patch.object(ini, "_build_proactive_prompt", new=fake_build), \
         patch.object(ini, "chat", new=fake_chat), \
         patch.object(ini, "_mark_proactive_variant_used", new=lambda u: None), \
         patch("backend.core.initiative.asyncio.to_thread",
               new=AsyncMock(side_effect=lambda fn, *a, **k: fn(*a, **k))):
        msg = await ini.generate_proactive_content("gen-u1")
    check("图片失败退化为纯文字", msg == {"text": "只有文字", "image": None}, str(msg))


async def test_prompt_built_in_thread():
    """_build_proactive_prompt 必须经 asyncio.to_thread（内部有同步 Chroma 检索）。"""
    calls = []

    def fake_build(_uid, *, has_image=False):
        return [{"role": "user", "content": "u"}]

    async def fake_chat(*a, **k):
        return "hi"

    async def fake_to_thread(fn, *a, **k):
        calls.append(fn.__name__ if hasattr(fn, "__name__") else "fn")
        return fn(*a, **k)

    with patch.object(ini, "_generate_proactive_image", new=AsyncMock(return_value=None)), \
         patch.object(ini, "_build_proactive_prompt", new=fake_build), \
         patch.object(ini, "chat", new=fake_chat), \
         patch.object(ini, "_mark_proactive_variant_used", new=lambda u: None), \
         patch("backend.core.initiative.asyncio.to_thread", new=fake_to_thread):
        await ini.generate_proactive_content("gen-u1")
    check("prompt 构造走线程池", calls == ["fake_build"], str(calls))


async def test_text_truncate_empty_and_chat_error():
    def fake_build(_uid, *, has_image=False):
        return [{"role": "user", "content": "u"}]

    async def to_thread(fn, *a, **k):
        return fn(*a, **k)

    long_text = "字" * 300

    with patch.object(ini, "_generate_proactive_image", new=AsyncMock(return_value=None)), \
         patch.object(ini, "_build_proactive_prompt", new=fake_build), \
         patch.object(ini, "chat", new=AsyncMock(return_value=long_text)), \
         patch.object(ini, "_mark_proactive_variant_used", new=lambda u: None), \
         patch("backend.core.initiative.asyncio.to_thread", new=to_thread):
        msg = await ini.generate_proactive_content("gen-u1")
    check("文案截断 200 字", msg and len(msg["text"]) == 200, str(len(msg["text"]) if msg else None))

    with patch.object(ini, "_generate_proactive_image", new=AsyncMock(return_value=None)), \
         patch.object(ini, "_build_proactive_prompt", new=fake_build), \
         patch.object(ini, "chat", new=AsyncMock(return_value="   ")), \
         patch.object(ini, "_mark_proactive_variant_used", new=lambda u: None), \
         patch("backend.core.initiative.asyncio.to_thread", new=to_thread):
        msg = await ini.generate_proactive_content("gen-u1")
    check("空文案返回 None", msg is None, str(msg))

    with patch.object(ini, "_generate_proactive_image", new=AsyncMock(return_value=None)), \
         patch.object(ini, "_build_proactive_prompt", new=fake_build), \
         patch.object(ini, "chat", new=AsyncMock(side_effect=RuntimeError("llm"))), \
         patch.object(ini, "_mark_proactive_variant_used", new=lambda u: None), \
         patch("backend.core.initiative.asyncio.to_thread", new=to_thread):
        msg = await ini.generate_proactive_content("gen-u1")
    check("LLM 异常返回 None", msg is None, str(msg))


async def test_variant_key_and_mark():
    """prompt 构造总会写 _PROACTIVE_VARIANT_KEY；无变体时 mark 不调下游。"""
    ini._PROACTIVE_VARIANT_KEY.clear()
    with patch.object(db, "get_user", new=lambda uid: USER_ROW), \
         patch.object(ini, "build_system_prompt", new=lambda **k: "sys"), \
         patch.object(ini, "load_state", new=lambda uid: type("S", (), {})()), \
         patch.object(ini, "_last_chat_ts", new=lambda uid: None), \
         patch.object(db, "facts_not_for_proactive", new=lambda uid: []), \
         patch("backend.core.features.flag", new=lambda name: False):
        msgs = ini._build_proactive_prompt("gen-u1")
    check("正常返回 messages", isinstance(msgs, list) and len(msgs) == 2, str(type(msgs)))
    check("无变体时键被写成空串", ini._PROACTIVE_VARIANT_KEY.get("gen-u1") == "",
          str(ini._PROACTIVE_VARIANT_KEY))

    marked = []
    with patch("backend.core.greeting_material.mark_variant_used",
               new=lambda uid, vid: marked.append((uid, vid))):
        ini._mark_proactive_variant_used("gen-u1")  # 空串 → 不登记
    check("无变体不登记冷却", marked == [], str(marked))

    ini._PROACTIVE_VARIANT_KEY["gen-u1"] = "v7"
    with patch("backend.core.greeting_material.mark_variant_used",
               new=lambda uid, vid: marked.append((uid, vid))):
        ini._mark_proactive_variant_used("gen-u1")
    check("有变体才登记冷却", marked == [("gen-u1", "v7")], str(marked))
    check("登记后键被 pop 清掉", "gen-u1" not in ini._PROACTIVE_VARIANT_KEY,
          str(ini._PROACTIVE_VARIANT_KEY))

    with patch("backend.core.greeting_material.mark_variant_used", side_effect=RuntimeError("x")):
        ini._PROACTIVE_VARIANT_KEY["gen-u1"] = "v8"
        ini._mark_proactive_variant_used("gen-u1")  # 不应抛出
    check("登记异常被吞不抛", True)


async def test_build_prompt_without_user():
    with patch.object(db, "get_user", new=lambda uid: None):
        r = ini._build_proactive_prompt("nobody")
    check("用户不存在返回 None", r is None, str(r))


# ---------------------------------------------------------------- 次级源顺序
async def test_secondary_proposer_order():
    """模块级 proposer 的顺序是行为契约。

    注意：后 6 个（outing / watch / companion / interest / invite / surprise）是
    _arbitrate_secondary **内部定义的闭包**，无法从模块外替换，本测试**不覆盖它们**
    的顺序——那部分只能靠迁移时逐行核对源码。这里不假装测到了。
    """
    order = []

    def mk(label):
        async def fn(uid):
            order.append(label)
            return None
        return fn

    patches = [
        patch.object(ini, "_maybe_rhythm_followup", new=mk("rhythm")),
        patch.object(ini, "maybe_prepare_then_remind", new=mk("prepare")),
        patch.object(ini, "maybe_follow_up_promise", new=mk("promise")),
        patch.object(ini, "maybe_express_pending_thoughts", new=mk("thoughts")),
        patch.object(ini, "maybe_suggest_archive", new=mk("archive")),
    ]
    with Ctx(patches):
        r = await ini._arbitrate_secondary("gen-u1")
    check("模块级 proposer 顺序被锁定",
          order == ["rhythm", "prepare", "promise", "thoughts", "archive"], str(order))
    check("全部不出牌返回 False", r is False, str(r))


async def test_secondary_stops_at_first_hit():
    order = []

    def mk(label, ret=None):
        async def fn(uid):
            order.append(label)
            return ret
        return fn

    patches = [
        patch.object(ini, "_maybe_rhythm_followup", new=mk("rhythm")),
        patch.object(ini, "maybe_prepare_then_remind", new=mk("prepare")),
        patch.object(ini, "maybe_follow_up_promise", new=mk("promise", "出牌了")),
        patch.object(ini, "maybe_express_pending_thoughts", new=mk("thoughts")),
        patch.object(ini, "maybe_suggest_archive", new=mk("archive")),
    ]
    with Ctx(patches):
        r = await ini._arbitrate_secondary("gen-u1")
    check("命中即返回 True", r is True, str(r))
    check("命中后不再尝试后续 proposer", order == ["rhythm", "prepare", "promise"], str(order))


# ---------------------------------------------------------------- 备料
async def test_prepare_attempts_registered_before_arbitration():
    """P3-33：进入仲裁之前就登记 attempt，避免失败冷却周期内反复跑 45s 工具轮。"""
    ini._prepare_attempted_today.clear()
    registered_when_arbitrated = {}

    due = [{"id": 1, "content": "帮我查一下那份资料"}]

    async def fake_arbiter(uid, **kw):
        registered_when_arbitrated["has"] = f"{uid}:{__import__('datetime').date.today().isoformat()}" in ini._prepare_attempted_today
        return None

    with patch.object(ini, "_promise_followed_today", new=lambda uid: False), \
         patch("backend.core.userdb.get_due_promises", new=lambda uid, d: due), \
         patch.object(ini, "_arbited_proactive", new=fake_arbiter):
        await ini.maybe_prepare_then_remind("gen-u1")
    check("仲裁进行时 attempt 已登记", registered_when_arbitrated.get("has") is True,
          str(registered_when_arbitrated))


async def test_prepare_falls_back_to_promise_followup():
    ini._prepare_attempted_today.clear()
    called = {}

    async def empty_material(uid, promise):
        return ""

    async def fake_followup(uid, promise):
        called["followup"] = promise["id"]
        return "降级文案"

    captured = {}

    async def fake_arbiter(uid, **kw):
        captured["produce"] = kw["produce"]
        return await kw["produce"]()

    due = [{"id": 9, "content": "整理一下清单"}]
    with patch.object(ini, "_promise_followed_today", new=lambda uid: False), \
         patch("backend.core.userdb.get_due_promises", new=lambda uid, d: due), \
         patch.object(ini, "_prepare_material", new=empty_material), \
         patch.object(ini, "_generate_promise_followup", new=fake_followup), \
         patch.object(ini, "_arbited_proactive", new=fake_arbiter):
        r = await ini.maybe_prepare_then_remind("gen-u1")
    check("备料为空时降级为普通跟进", r == "降级文案", str(r))
    check("降级确实调了 _generate_promise_followup", called.get("followup") == 9, str(called))


async def test_prepare_skips_without_due_or_cue():
    ini._prepare_attempted_today.clear()
    arbs = []

    async def spy(uid, **kw):
        arbs.append(1)
        return None

    with patch.object(ini, "_promise_followed_today", new=lambda uid: False), \
         patch("backend.core.userdb.get_due_promises", new=lambda uid, d: []), \
         patch.object(ini, "_arbited_proactive", new=spy):
        r = await ini.maybe_prepare_then_remind("gen-u1")
    check("无到期约定返回 None 且不进仲裁", r is None and arbs == [], f"{r}/{arbs}")

    # 有不命中准备线索的约定 → 也不走备料
    due = [{"id": 2, "content": "一起吃饭"}]
    with patch.object(ini, "_promise_followed_today", new=lambda uid: False), \
         patch("backend.core.userdb.get_due_promises", new=lambda uid, d: due), \
         patch.object(ini, "_arbited_proactive", new=spy):
        r = await ini.maybe_prepare_then_remind("gen-u1")
    check("内容不命中准备线索时不走备料", r is None and arbs == [], f"{r}/{arbs}")


async def main():
    await test_image_generated_before_prompt()
    await test_image_failure_degrades_to_text()
    await test_prompt_built_in_thread()
    await test_text_truncate_empty_and_chat_error()
    await test_variant_key_and_mark()
    await test_build_prompt_without_user()
    await test_secondary_proposer_order()
    await test_secondary_stops_at_first_hit()
    await test_prepare_attempts_registered_before_arbitration()
    await test_prepare_falls_back_to_promise_followup()
    await test_prepare_skips_without_due_or_cue()
    print("\n=== initiative 生成层/次级源/备料 契约测试：全部通过 ===" if ok else "\n=== 有失败项 ===")
    if not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
