# -*- coding: utf-8 -*-
"""其余主动源：节奏追发、归档建议、未完成心事、她的求助。

从 core/initiative.py 抽出（刀 4B）。5 个 proposer + 3 个私有辅助 + 6 个常量：

- 节奏追发：`_maybe_rhythm_followup`（上一轮被打断的「待补一句」，20 分钟后可发、2 小时过期）
- 归档建议：`_archive_suggested_today` / `_mark_archive_suggested` /
  `_build_archive_suggest_prompt` / `_generate_archive_suggest` / `maybe_suggest_archive`
- 心事与求助：`_produce_companion_request` / `maybe_express_pending_thoughts`

⚠️ 次级源 11 项组链**不在这里**：它留在门面 `_arbitrate_secondary`，每次调用时按顺序读取
门面当前属性组元组（刀 3 的决定）。因此本模块只提供函数，不决定顺序。

## 为什么内部调用写 `ini.xxx`

原实现里 `db` / `chat` / `kv_get` / `kv_set` / `build_system_prompt` / `stage_of` /
`_arbited_proactive` 以及本层函数互调，都是**模块全局名字查找**，所以
`patch.object(initiative, "xxx", ...)`、`patch("backend.core.initiative.chat")`、
`initiative.chat = fake` 这些写法在原代码里能生效（`test_m5_thoughts.py:109-114` 就是直接重绑定
门面 `chat`）。搬迁后若直接调本模块同名符号，这些补丁会静默失效、测试转去打真实 LLM。
因此一律写成 `ini.xxx`，读门面**当前**属性。

6 个常量（`_ARCHIVE_THRESHOLD` / `_ARCHIVE_IDLE_MIN` / `_ARCHIVE_SUGGEST_KEY` /
`_PLANNER_KEY` / `_PLANNER_IDLE_MIN` / `_COMPANION_IDLE_MIN`）在本模块给出初始定义，门面留同名
别名；**运行时一律经 `ini.xxx` 读取**。所以：
- 门面**已完成别名赋值后**：`patch.object(initiative, 常量名, 新值)` → 生效（实现读 `ini.`）；
  `patch.object(initiative_proposers, 常量名, 新值)` → 不影响门面当前值（别名在赋值那一刻
  就固定了旧值）。
- 门面**尚未建立别名前**先改本模块常量 → 随后门面赋值时取到的是改后的值；再改回本模块也不会
  自动恢复门面。
- 一句话：别名不是双向同步，要改运行时行为请改门面。

`logger` / `asyncio` / `datetime` 直接本地引用（共享对象/模块，属性补丁能命中；整体重绑定门面
绑定的做法不会传过来，与前三刀同一边界）。

`_facade()` 只在函数调用时执行，模块加载期不触发，避免循环导入。

## 绝不能顺手改的行为

1. kv 去重键字符串与日期拼接格式**不得变**：`initiative:archive_suggest:<YYYY-MM-DD>`、
   `initiative:planner_expressed:<YYYY-MM-DD>`，写入值 `"1"`，判重用 `is not None`。
2. 心事在**查用户与 Planner 之前**先做当日 kv 早退；`today` 只算一次，供前置读、仲裁
   `done_today` 读、成功写三处复用（跨午夜不重算）。
3. `_produce_companion_request` 的三步 `asyncio.to_thread`（pending → 必要时 create →
   再 pending）**不合并**；只在交付成功后 `mark_offered(..., int(candidate["id"]))`。
4. `_maybe_rhythm_followup` 只取 `ready[0]`；只有 `on_delivered` 才 `mark_sent(...)`；
   没发出去（额度/勿扰）保留实例等下个窗口。
5. **四处生成各自的返回形态不一样，不要"统一"**：
   - 节奏追发 produce 直接 `return await ini.chat(...)`，自身**没有截断**（截断由仲裁层
     `(text or "").strip()[:200]` 做）；
   - 归档生成返回 `text.strip()[:200] or None`；
   - 求助、心事的 produce 只做 `.strip()[:200]`，空串交给仲裁层处理。
6. 归档：`store` 导入与 `message_count(CURRENT_SESSION_ID)` 同在 try 内，任一步异常返回 None；
   `count < 40` 返回 None。
7. 仲裁参数不得改：`source` 分别为 `initiative:rhythm_followup` / `initiative:archive_suggest` /
   `initiative:companion_request` / `initiative:pending_thought`，`idle_minutes` 分别 5 / 15 / 120 / 120。
8. LLM 参数：节奏 `max_tokens=60`、求助与心事 `80`、归档 `100`，均 `temperature=0.85,
   thinking=False`。
9. `_produce_companion_request` **只保留一次仲裁**；仲裁层的 `_maybe_companion_request`
   只做纯转发（`await ini._produce_companion_request(uid)`），不要在这里或那里再包一层。
"""
from __future__ import annotations

import asyncio
import datetime

from .deferred import module as _deferred_module
from .log import logger


def _facade():
    """运行时取门面模块；只在函数调用时执行，不在模块加载时执行。

    Slice 1.5b-1：门面 ``initiative.py`` 在导入期就把本模块拉起来，本模块若反向
    ``from . import initiative`` 就是「门面 ↔ 实现」的 2-环。这里按名惰性取：
    运行时解析、跟着 ``patch.object(initiative, ...)`` 走，静态图里不留这条边。
    """
    return _deferred_module("initiative")


_ARCHIVE_THRESHOLD = 40      # 当前会话消息数达到该值时提醒归档
_ARCHIVE_IDLE_MIN = 15       # 距最后一条真实聊天 ≥ 该分钟数才提醒归档（避免正聊天时插话）
_ARCHIVE_SUGGEST_KEY = "initiative:archive_suggest"  # kv 去重键
_PLANNER_KEY = "initiative:planner_expressed"  # kv 去重键（每日最多一条）
_PLANNER_IDLE_MIN = 120
_COMPANION_IDLE_MIN = 120


async def _maybe_rhythm_followup(user_id: str) -> str | None:
    """P2-05A 有期限追发：上一轮被打断的「待补一句」，20 分钟后可发、2 小时过期。

    复用 _arbited_proactive 的空闲/额度/勿扰仲裁；无追发时零开销返回。
    """
    ini = _facade()
    from .conversation_rhythm import mark_sent, ready_followups

    ready = ready_followups(user_id)
    if not ready:
        return None
    item = ready[0]
    hint = item.get("hint", "")

    async def produce() -> str | None:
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
        return await ini.chat(
            [
                {"role": "system", "content": sys_prompt},
                {
                    "role": "user",
                    "content": (
                        f"刚才聊到一半有句话没说完：{hint}。"
                        "现在自然地把这半句补上——像想起什么随口接着说，"
                        "一句就够，别解释「我刚才想说什么」，别加括号动作。"
                    ),
                },
            ],
            max_tokens=60,
            temperature=0.85,
            thinking=False,  # 小预算：思考会吃光预算
        )

    text = await ini._arbited_proactive(
        user_id,
        source="initiative:rhythm_followup",
        idle_minutes=5,
        done_today=lambda: False,
        produce=produce,
        on_delivered=lambda: mark_sent(user_id, item["origin_turn_id"]),
    )
    if text is None:
        # 没发出去（额度/勿扰）：保留实例等下个窗口，过期自然作废
        return None
    return text


def _archive_suggested_today(user_id: str) -> bool:
    ini = _facade()
    today = datetime.date.today().isoformat()
    return ini.kv_get(user_id, f"{ini._ARCHIVE_SUGGEST_KEY}:{today}") is not None


def _mark_archive_suggested(user_id: str) -> None:
    ini = _facade()
    today = datetime.date.today().isoformat()
    ini.kv_set(user_id, f"{ini._ARCHIVE_SUGGEST_KEY}:{today}", "1")


def _build_archive_suggest_prompt(user_id: str) -> list[dict] | None:
    """拼一条「建议归档」的菟菚风格消息。"""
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
    return [
        {"role": "system", "content": sys_prompt},
        {
            "role": "user",
            "content": (
                "你们已经聊了很长一段了，这段对话攒了不少内容。"
                "你发现再聊下去前面的话会越来越难翻找，想提醒对方："
                "可以把这段对话归档存档，然后开一段新的。"
                "自然地说一句，别命令式、别啰嗦，一句到两句就够，"
                "符合当前人格卡的性格与说话方式，别加括号动作。"
            ),
        },
    ]


async def _generate_archive_suggest(user_id: str) -> str | None:
    ini = _facade()
    msgs = ini._build_archive_suggest_prompt(user_id)
    if not msgs:
        return None
    try:
        text = await ini.chat(msgs, max_tokens=100, temperature=0.85,
                          thinking=False)  # 小预算：思考会吃光预算
        return text.strip()[:200] or None
    except Exception as e:
        logger.warning("[主动性] 归档建议生成失败: {}", e)
        return None


async def maybe_suggest_archive(user_id: str) -> str | None:
    """判断当前会话是否过长需要提醒归档，是则生成并投递一条建议消息。

    返回投递的消息文本（None = 无需提醒或投递失败）。采用「建议式」而非
    自动归档：擅自清空当前对话可能让用户丢失上下文，提醒更稳妥。

    「别打扰正在聊的人」：即使会话已 ≥ 阈值，若用户最近还在聊天
    （距最后一条真实消息 < _ARCHIVE_IDLE_MIN 分钟），也不提醒——
    归档建议是「你歇下来时」的轻提醒，不该在对方正聊得热络时硬插。
    空闲、源内去重、原子占位与每日额度统一由 _arbited_proactive 仲裁。
    """
    ini = _facade()
    try:
        from ..session import store as _store

        count = await _store.message_count(_store.CURRENT_SESSION_ID)
    except Exception:
        return None
    if count < ini._ARCHIVE_THRESHOLD:
        return None

    async def produce() -> str | None:
        return await ini._generate_archive_suggest(user_id)

    return await ini._arbited_proactive(
        user_id,
        source="initiative:archive_suggest",
        idle_minutes=ini._ARCHIVE_IDLE_MIN,
        done_today=lambda: ini._archive_suggested_today(user_id),
        produce=produce,
        on_delivered=lambda: ini._mark_archive_suggested(user_id),
    )


async def _produce_companion_request(user_id: str) -> str | None:
    """G04：她的求助经统一仲裁投递，投递成功才置 offered（24h 倒计时）。

    候选不绕过 initiative——额度、勿扰、冷却、失败退避全部复用仲裁闸门；
    门槛不达标或没有生活源时零开销返回。
    """
    ini = _facade()
    from .companion_requests import mark_offered, maybe_create_candidate, offer_prompt, pending_candidate

    candidate = await asyncio.to_thread(pending_candidate, user_id)
    if candidate is None:
        created = await asyncio.to_thread(maybe_create_candidate, user_id)
        if not created:
            return None
        candidate = await asyncio.to_thread(pending_candidate, user_id)
    if candidate is None:
        return None

    user = ini.db.get_user(user_id)
    if not user:
        return None

    async def produce() -> str | None:
        sys_prompt = ini.build_system_prompt(
            stage=ini.stage_of(user["affection"] or 0),
            address=user["nickname_pref"] or "",
            lover_confirm=bool(user["lover_confirm"]),
            first_chat=False,
            affection=user["affection"] or 0,
            user_id=user_id,
        )
        msgs = [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": offer_prompt(user_id, candidate)},
        ]
        return (await ini.chat(msgs, max_tokens=80, temperature=0.85,
                           thinking=False)).strip()[:200]  # 小预算：思考会吃光预算

    text = await ini._arbited_proactive(
        user_id,
        source="initiative:companion_request",
        idle_minutes=ini._COMPANION_IDLE_MIN,
        done_today=lambda: False,  # 同一候选投递成功即转 offered，不会重复出牌
        produce=produce,
        on_delivered=lambda: mark_offered(user_id, int(candidate["id"])),
    )
    if text:
        logger.info("[求助] 已发出请求 #{}", candidate["id"])
    return text


async def maybe_express_pending_thoughts(user_id: str) -> str | None:
    """把到点的未完成心事用她自己的话主动提一句（每日最多一条，只在空闲时）。

    复用统一仲裁闸门（原子占位/共享每日额度/失败冷却）与既有投递队列；
    不新增任何绕过仲裁的发送路径。
    """
    ini = _facade()
    today = datetime.date.today().isoformat()
    if ini.kv_get(user_id, f"{ini._PLANNER_KEY}:{today}") is not None:
        return None
    from .narrative_planner import build_express_prompt, plan_next
    from .pending_thoughts import mark_expressed, record_attempt

    user = ini.db.get_user(user_id)
    if not user:
        return None
    thought = await asyncio.to_thread(plan_next, user_id, ini.stage_of(user["affection"] or 0))
    if thought is None:
        return None

    async def produce() -> str | None:
        sys_prompt = ini.build_system_prompt(
            stage=ini.stage_of(user["affection"] or 0),
            address=user["nickname_pref"] or "",
            lover_confirm=bool(user["lover_confirm"]),
            first_chat=False,
            affection=user["affection"] or 0,
            user_id=user_id,
        )
        msgs = [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": build_express_prompt(thought)},
        ]
        return (await ini.chat(msgs, max_tokens=80, temperature=0.85,
                           thinking=False)).strip()[:200]  # 小预算：思考会吃光预算

    text = await ini._arbited_proactive(
        user_id,
        source="initiative:pending_thought",
        idle_minutes=ini._PLANNER_IDLE_MIN,
        done_today=lambda: ini.kv_get(user_id, f"{ini._PLANNER_KEY}:{today}") is not None,
        produce=produce,
        on_delivered=lambda: mark_expressed(thought["id"]),
        on_failed=lambda: record_attempt(thought["id"]),
    )
    if text:
        ini.kv_set(user_id, f"{ini._PLANNER_KEY}:{today}", "1")
        logger.info("[心事] 已表达未完成心事 #{}：{}", thought["id"], text[:40])
    return text
