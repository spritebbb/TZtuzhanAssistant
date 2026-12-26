# -*- coding: utf-8 -*-
"""备料与约定跟进：把「先做事再开口」的约定做成行为，而不是一句提醒。

从 core/initiative.py 抽出（刀 4A）。范围两组：
- **备料**：`_prepare_material`（有界工具轮 + 硬超时）与 `maybe_prepare_then_remind`
  （命中准备线索的到期约定 → 先派工具备料 → 带着结果开口；备料为空则降级为普通跟进）；
- **约定跟进**：`_promise_followed_today` / `_mark_promise_followed` /
  `_build_promise_followup_prompt` / `maybe_follow_up_promise` / `_generate_promise_followup`。

## 为什么内部调用写 `ini.xxx`

原实现里这些名字都是**模块全局查找**，所以 `patch.object(initiative, "xxx", ...)` 与
`test_agent_dispatch.py` 直接赋值门面属性的做法能生效。搬迁后若直接调本模块同名符号，
补丁会静默失效（测试会转去跑真实工具轮/真实 LLM）。因此一律写成 `ini.xxx`，读门面**当前**属性。

常量（`_PREPARE_CUE_RE` / `_PREPARE_TIMEOUT` / `_PROMISE_FOLLOWUP_KEY` / `_PROMISE_IDLE_MIN`）
在本模块给出初始定义，门面留同名别名；**运行时一律经 `ini.xxx` 读取**——所以以后 patch 门面常量
仍然生效，而 patch 本模块的常量不会自动同步到门面（与刀 2/3 同一边界）。

`logger` / `asyncio` / `datetime` / `re` 直接本地引用：它们是共享对象/模块，测试打的是
它们自身的属性；整体重绑定门面绑定的做法不会传过来（全仓无此类用法）。

`_facade()` 只在函数调用时执行，模块加载期不触发，避免循环导入。

## 状态所有权

`_prepare_attempted_today`（set）**留在门面**，本模块经 `ini._prepare_attempted_today`
每次现取、原地 `.add()`。测试会直接 `.clear()` 并读成员——若在本模块另建一份，或导入期
缓存引用，测试清空的那份与实现检查的那份就不是同一个，P3-33 的语义静默失效。

## 绝不能顺手改的行为

1. `_prepare_attempted_today` 在**进仲裁之前**就登记（P3-33）：否则 LLM/工具持续故障时，
   每个失败冷却周期都会重跑最长 45 秒的工具轮，一天可达约 90 次；且登记后即使仲裁拒绝或
   生成失败也不撤销。
2. 备料工具轮：`run_tool_round(messages, chat=lambda ms: _chat(ms), chat_native=lambda ms,
   tools: _chat_native(ms, tools), max_loops=2)`，整段被 `asyncio.wait_for(...,
   timeout=ini._PREPARE_TIMEOUT)` 包住；`_chat`/`_chat_native` 是**函数内从 .llm 导入**的源模块
   依赖，**不要改成 `ini.chat`**——那会给工具轮新增一条原本不存在的 patch 通道。
3. 备料结果 `str(result or "").strip()[:600]`；异常一律记 info 日志并返回空串，不外抛。
4. 备料为空 → `await ini._generate_promise_followup(user_id, promise)` 降级。
5. 投递成功回调顺序：`mark_promise_done(promise["id"])` → `ini._mark_promise_followed(user_id)`
   → `ini._prepare_attempted_today.add(key)`。
6. 普通约定跟进只取 `due[0]`（不像备料那样按线索筛选）。
7. `on_delivered` 里是**两个独立的 try**：先 `record_promise_completed`，再
   `on_promise_completed`；各自 `except Exception` + `logger.exception`，互不影响；顺序不得调换、
   不得合并 try。最后才 `ini._mark_promise_followed`。
8. `_generate_promise_followup` 走 `await ini.chat(msgs, max_tokens=100, temperature=0.85,
   thinking=False)`，返回 `text.strip()[:200] or None`。
9. prompt 的 owner 分支（`owner == "assistant"` 走"亲口答应/坦白进展"，其余走"一直记着/
   不像催债"）不能交换；`get_due_promises` / `mark_promise_done` 必须留在函数内从 `.userdb` 导入
   （测试 patch 的是源模块）。
"""
from __future__ import annotations

import asyncio
import datetime
import re

from .deferred import module as _deferred_module
from .log import logger


def _facade():
    """运行时取门面模块；只在函数调用时执行，不在模块加载时执行。

    Slice 1.5b-1：门面 ``initiative.py`` 在导入期就把本模块拉起来，本模块若反向
    ``from . import initiative`` 就是「门面 ↔ 实现」的 2-环。这里按名惰性取：
    运行时解析、跟着 ``patch.object(initiative, ...)`` 走，静态图里不留这条边。
    """
    return _deferred_module("initiative")


_PREPARE_CUE_RE = re.compile(r"查|准备|整理|调研|资料|方案|清单|对比|汇总|跟进")
_PREPARE_TIMEOUT = 45        # 备料阶段的硬时限（秒），超时降级为普通提醒
_PROMISE_FOLLOWUP_KEY = "initiative:promise_followup"  # kv 去重键（每日最多一次）
_PROMISE_IDLE_MIN = 120  # 距最后一条真实聊天 ≥ 该分钟数才跟进（别打断正聊的人）


async def _prepare_material(user_id: str, promise: dict) -> str:
    """派一个有界的工具轮次先把材料备好（查证/整理），失败返回空串。

    这是「主动 Agent」与「主动说话」的分界：她不是干提醒，而是先把该做的
    功课做掉，再带着结果来找你。所有工具调用仍走确认钩子与审计。
    """
    content = str(promise.get("content") or "")
    prompt = (
        f"[任务] 用户之前说过：「{content}」。今天到了该跟进的日子。\n"
        "请先用工具把这件事需要的材料准备好（能查的查一下、该整理的整理一下），"
        "然后用 2~3 句话给出你准备好的要点；查不到就如实说，不要编。"
    )
    try:
        # 取门面放在 try 内：原主体整段受这个 except 保护，放外面等于新增异常出口
        ini = _facade()
        from ..tools.service import run_tool_round
        from .llm import chat as _chat, chat_native as _chat_native
        from .persona_profiles import persona_name_for_user_id

        messages = [
            {"role": "system", "content": (
                f"你是{persona_name_for_user_id(user_id)}，正在为一次主动跟进做准备。"
                "只输出要点，不要寒暄。"
            )},
            {"role": "user", "content": prompt},
        ]
        result = await asyncio.wait_for(
            run_tool_round(
                messages,
                chat=lambda ms: _chat(ms),
                chat_native=lambda ms, tools: _chat_native(ms, tools),
                max_loops=2,
            ),
            timeout=ini._PREPARE_TIMEOUT,
        )
        return str(result or "").strip()[:600]
    except Exception:
        logger.info("[主动仲裁] 备料失败，降级为普通提醒")
        return ""


async def maybe_prepare_then_remind(user_id: str) -> str | None:
    """到点且「需要准备」的约定：先派工具备料，再带着结果主动开口。

    只有内容命中准备线索（查/整理/调研…）才走这条路，其余交给普通约定跟进；
    每日至多一次，避免把主动额度耗在反复备料上。
    """
    ini = _facade()
    from datetime import date as _date

    today = _date.today().isoformat()
    key = f"{user_id}:{today}"
    if key in ini._prepare_attempted_today or ini._promise_followed_today(user_id):
        return None
    from .userdb import get_due_promises, mark_promise_done

    due = get_due_promises(user_id, _date.today())
    if not due:
        return None
    promise = next((p for p in due if ini._PREPARE_CUE_RE.search(str(p.get("content") or ""))), None)
    if promise is None:
        return None
    # P3-33：进入仲裁前即登记当日 attempt——attempt 键此前只在投递成功时
    # 写入，LLM 持续故障的日子里每个失败冷却周期都会重跑一次 45s 工具轮，
    # 一天最多约 90 次，违背「每日至多一次」的既定意图。
    ini._prepare_attempted_today.add(key)

    async def produce() -> str | None:
        material = await ini._prepare_material(user_id, promise)
        if not material:
            return await ini._generate_promise_followup(user_id, promise)
        return f"你之前说「{str(promise.get('content'))[:40]}」。我先替你把功课做了：\n{material}"

    def on_delivered() -> None:
        mark_promise_done(promise["id"])
        ini._mark_promise_followed(user_id)
        ini._prepare_attempted_today.add(key)

    return await ini._arbited_proactive(
        user_id,
        source="initiative:prepare_remind",
        idle_minutes=ini._PROMISE_IDLE_MIN,
        done_today=lambda: ini._promise_followed_today(user_id),
        produce=produce,
        on_delivered=on_delivered,
    )


def _promise_followed_today(user_id: str) -> bool:
    ini = _facade()
    today = datetime.date.today().isoformat()
    return ini.kv_get(user_id, f"{ini._PROMISE_FOLLOWUP_KEY}:{today}") is not None


def _mark_promise_followed(user_id: str) -> None:
    ini = _facade()
    today = datetime.date.today().isoformat()
    ini.kv_set(user_id, f"{ini._PROMISE_FOLLOWUP_KEY}:{today}", "1")


def _build_promise_followup_prompt(user_id: str, promise: dict) -> list[dict] | None:
    """拼一条「跟进约定」的菟菚风格消息。"""
    ini = _facade()
    user = ini.db.get_user(user_id)
    if not user:
        return None
    affection_val = user["affection"] or 0
    sys_prompt = ini.build_system_prompt(
        stage=ini.stage_of(affection_val),
        address=user["nickname_pref"] or "",
        lover_confirm=bool(user["lover_confirm"]),
        first_chat=False,
        affection=affection_val,
        user_id=user_id,
    )
    if promise.get("owner") == "assistant":
        # P2-03 对称约定：她自己许下的事到点了——坦白进展或已完成，
        # 不找借口不装没事人；用户不需要为此做任何事，也不许扣用户分。
        ask = (
            f"你之前亲口答应过一件事：{promise['content']}。"
            "现在到了你说好的时候。主动向对方交代这件事——做完了就自然地说结果，"
            "没做完就坦白进度和下一步补救，别找借口、别装作忘了、更别反过来催对方；"
            "一句到两句就够，符合当前人格卡的性格与说话方式，别加括号动作。"
        )
    else:
        ask = (
            f"你一直记着一件事：{promise['content']}。"
            "现在到了该问问的时候了。主动开口自然地提起这件事——"
            "像朋友随口问起，不像催债、不像提醒事项、别一板一眼；"
            "一句到两句就够，符合当前人格卡的性格与说话方式，别加括号动作。"
        )
    return [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": ask},
    ]


async def maybe_follow_up_promise(user_id: str) -> str | None:
    """到点的约定，菟菚主动问起（每日最多一次，只在用户空闲时）。

    返回投递的消息文本（None = 无需跟进或投递失败）。
    「在乎」从话术变成行为：她记得你说过的事，并且真的会来问。
    空闲、原子占位、共享每日额度与失败冷却统一由 _arbited_proactive 仲裁。
    """
    ini = _facade()
    if ini._promise_followed_today(user_id):
        return None
    from .userdb import get_due_promises, mark_promise_done

    due = get_due_promises(user_id, datetime.date.today())
    if not due:
        return None
    promise = due[0]

    async def produce() -> str | None:
        return await ini._generate_promise_followup(user_id, promise)

    def on_delivered() -> None:
        mark_promise_done(promise["id"])
        try:
            from .relationship_events import record_promise_completed

            record_promise_completed(user_id, promise)
        except Exception:
            logger.exception("[主动性] 约定完成事件记录失败（不影响跟进）")
        try:
            # P2-04 链式反应：约定跟进完成 → 建「正向回望」链实例（一次，幂等）
            from .event_chains import on_promise_completed

            on_promise_completed(user_id, promise["id"])
        except Exception:
            logger.exception("[主动性] 链式回望建链失败（不影响跟进）")
        ini._mark_promise_followed(user_id)

    text = await ini._arbited_proactive(
        user_id,
        source="initiative:promise_followup",
        idle_minutes=ini._PROMISE_IDLE_MIN,
        done_today=lambda: ini._promise_followed_today(user_id),
        produce=produce,
        on_delivered=on_delivered,
    )
    if text:
        logger.info("[主动性] 已跟进约定：{}", promise["content"][:40])
    return text


async def _generate_promise_followup(user_id: str, promise: dict) -> str | None:
    ini = _facade()
    msgs = ini._build_promise_followup_prompt(user_id, promise)
    if not msgs:
        return None
    try:
        text = await ini.chat(msgs, max_tokens=100, temperature=0.85,
                          thinking=False)  # 小预算：思考会吃光预算
        return text.strip()[:200] or None
    except Exception as e:
        logger.warning("[主动性] 约定跟进生成失败: {}", e)
        return None
