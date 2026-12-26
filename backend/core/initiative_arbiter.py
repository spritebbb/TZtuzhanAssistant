# -*- coding: utf-8 -*-
"""统一仲裁层：所有主动源共用的一次原子占位、每日额度、失败冷却，以及次级源出牌链。

从 core/initiative.py 抽出（刀 3）。范围：
- `_arbited_proactive`：统一闸门（reset → necessity → 成本闸 → 意愿 roll → idle → focus
  → done_today → 原子占位 → produce → 入队 → 结算）；
- `_arbitrate_secondary`：次级源跑链，逐个 await，命中即停；
- 原 `_arbitrate_secondary` 内部的 6 个闭包 proposer，提升为本模块的模块级函数
  （`_maybe_interest_share` / `_maybe_activity_invite` / `_maybe_surprise` /
  `_maybe_outing_note` / `_maybe_companion_request` / `_maybe_watch_change`），
  这样它们才可能被单独替换与审查，不再是每次调用重建的闭包。

## 为什么内部调用写 `ini.xxx`

原实现里 `_arbited_proactive` 引用的 `_soft_focus_bump` / `_last_chat_ts` /
`enqueue_proactive`，以及各 proposer 引用的 `_arbited_proactive` /
`_produce_companion_request`，都是**模块全局名字查找**，所以
`patch.object(initiative, "xxx", ...)` 在原代码里能生效。搬迁后若直接调本模块同名符号，
这些补丁会静默失效。因此一律写成 `ini.xxx`，读取门面**当前**属性。

`_facade()` 只在函数调用时执行，模块加载期不触发，避免循环导入。

`logger` / `time` / `asyncio` 直接本地引用（它们是共享对象/模块），测试打的 `time.time`、
`asyncio.sleep` 这类**属性**补丁能命中；但**整体重绑定** `patch.object(initiative, "time")`
这类做法不会传到本模块——与刀 2 接受同一边界，当前全仓无此类用法（GPT 审查已记录）。

## 四条直接调仲裁 / 两条纯转发（GPT 审查指出的易错点，别改）

- 直接调 `ini._arbited_proactive`：interest_share、activity_invite、outing_note、watch_change；
- `_maybe_companion_request` 只转发 `ini._produce_companion_request(uid)`（它在门面里，
  内部自己调仲裁），**不要在这里再包一层仲裁**；
- `_maybe_surprise` 只转发 `surprise.maybe_orchestrate_surprise(uid)`（它运行时从门面导入
  仲裁），同样**不要再包一层**。
- 给这两条多包一层仲裁 = 变成两次占位/两次额度消耗，行为直接改变。

## 状态所有权

`_soft_focus_active`（门面标量，`_tick_once` 每轮重置/置位）与 `_soft_focus_bump()`
**都留在门面**。本模块只调用 `ini._soft_focus_bump()`，不复制标量、不缓存 bump 值，
这样仲裁读到的是本轮 tick 的状态。

## 绝不能顺手改的行为（迁移前实测评测锁定，改任一条都会变行为）

1. 闸门顺序：`reset_in_progress` → necessity 评分/阈值 → 成本闸 → 意愿 roll → idle
   → focus → done_today → 原子占位。每一道早退都**不结算**额度。
2. 意愿未中：**先打日志、再 `note_willingness_outcome`、最后返回 None**（这一步在 idle
   检查之前，所以"最近刚聊过"也照样记录想念补偿）。
3. 失败路径 `on_failed` → `finish(False)`；成功路径 `finish(True)` →
   `note_source_delivered` → `on_delivered`。**两条路径顺序相反**。
4. 文案严格 `(text or "").strip()[:200]`；空文本、生成异常、入队失败都走 `_fail()`。
5. `enqueue_proactive(user_id, text)` **只传两个位置参数**，不要补 image/epoch。
6. necessity 阈值叠加顺序 `NECESSITY_THRESHOLD + necessity_bump() + ini._soft_focus_bump()`。
7. 出牌判断是 `if text:`（不是 `is not None`）；空串视为未命中、继续下一个 proposer。
8. 各 proposer 的函数内 import 位置（尤其 activity 的 `chat` 在 produce 内部、
   `import time as _time` 在函数开头、`PULL_INTERVAL_HOURS` 虽未用也不删）一律不动。
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Iterable

from . import watchers as _watchers
from .deferred import module as _deferred_module
from .interest_feed import PULL_INTERVAL_HOURS  # noqa: F401（契约引用）
from .log import logger
from .surprise import maybe_orchestrate_surprise
from .userdb import db, kv_get, kv_set


def _facade():
    """运行时取门面模块；只在函数调用时执行，不在模块加载时执行。

    Slice 1.5b-1：门面 ``initiative.py`` 在导入期就把本模块拉起来，本模块若反向
    ``from . import initiative`` 就是「门面 ↔ 实现」的 2-环。这里按名惰性取：
    运行时解析、跟着 ``patch.object(initiative, ...)`` 走，静态图里不留这条边。
    """
    return _deferred_module("initiative")


async def _arbited_proactive(
    user_id: str,
    *,
    source: str,
    idle_minutes: int,
    done_today: Callable[[], bool],
    produce: Callable[[], Awaitable[str | None]],
    on_delivered: Callable[[], None] | None = None,
    on_failed: Callable[[], None] | None = None,
    necessity: dict | None = None,
) -> str | None:
    """统一闸门：所有主动源共用一次原子占位、一份每日额度、一处失败冷却。

    produce() 只做文案生成（due 条件检查由调用方在闸门前完成，条件成立但
    生成失败/为空/投递失败都会留下失败冷却）。返回投递的文本或 None。

    §17.1：调用方可附 necessity 评分（expression_policy.score_necessity）；
    未附时按来源与真实状态自动算分（necessity_for_source），未达 0.6 的
    候选在本闸门前静默淘汰（用户消息永不门控，只作用于主动源）。
    """
    ini = _facade()
    from .reset import reset_in_progress

    if reset_in_progress():
        return None
    if necessity is None:
        try:
            from .expression_policy import necessity_for_source

            necessity = necessity_for_source(
                user_id, source, idle_minutes=idle_minutes
            )
        except Exception:
            logger.exception("[主动仲裁] necessity 默认评分异常，按放行处理")
            necessity = None
    if necessity is not None:
        try:
            from .cost_guard import necessity_bump
            from .expression_policy import (
                NECESSITY_THRESHOLD,
                gate_proactive_candidate,
            )

            # D10：soft 档非紧急主动更挑剔（阈值 +0.15）；hard/extreme 在下方成本闸整体暂停。
            # 38项#31 软勿扰：本轮 tick 桌面感知到 IDE+输入密集时同型抬升（少打扰≠不打扰）。
            threshold = NECESSITY_THRESHOLD + necessity_bump() + ini._soft_focus_bump()
            if not gate_proactive_candidate(necessity, threshold=threshold):
                logger.info("[主动仲裁] {} necessity {:.2f} 未达 {:.2f}，淘汰",
                            source, float(necessity["necessity"]), threshold)
                return None
        except Exception:
            logger.exception("[主动仲裁] necessity 评分异常，按放行处理")
    # D10 成本闸：hard/extreme 档自主主动整体暂停（叙事面走行为帧，不在此弹话）；
    # 用户直接对话不经本闸门。
    try:
        from .cost_guard import check as _cost_ok

        if not _cost_ok("initiative"):
            return None
    except Exception:
        logger.exception("[主动仲裁] 成本闸异常，按放行处理")
    # D12 意愿 roll：值得说（necessity）之后，再问一次「她此刻想不想说」。
    # 硬规则源（约定到点）不掷骰；掷骰结果可复现并落想念补偿计数。
    try:
        from .expression_policy import (
            note_willingness_outcome,
            willingness_decision,
        )

        speak, decision = willingness_decision(user_id, source=source)
        if not speak:
            logger.info("[主动仲裁] {} 意愿未中（p={:.2f} roll={:.2f} 压抑={:.2f}），这轮她没想说",
                        source, float(decision.get("p", 0)), float(decision.get("roll", 0)),
                        float(decision.get("suppression", 0)))
            note_willingness_outcome(user_id, decision)
            return None
    except Exception:
        logger.exception("[主动仲裁] 意愿 roll 异常，按放行处理")
    last = ini._last_chat_ts(user_id)
    if last is not None and time.time() - last < idle_minutes * 60:
        return None
    try:
        from .focus import focus_in_progress

        if focus_in_progress(user_id):
            return None
    except Exception:
        pass
    if done_today():
        return None
    from .proactive_policy import finish_active_claim, try_claim_active

    token = try_claim_active(user_id, source)
    if not token:
        return None

    def _fail() -> None:
        if on_failed:
            try:
                on_failed()
            except Exception:
                logger.exception("[主动仲裁] {} 失败回调异常", source)
        finish_active_claim(user_id, token, success=False, source=source)

    try:
        text = await produce()
    except Exception as e:
        logger.warning("[主动仲裁] {} 生成失败: {}", source, e)
        _fail()
        return None
    text = (text or "").strip()[:200]
    if not text:
        _fail()
        return None
    if not await ini.enqueue_proactive(user_id, text):
        _fail()
        return None
    finish_active_claim(user_id, token, success=True, source=source)
    try:
        from .expression_policy import note_source_delivered

        note_source_delivered(user_id, source)
    except Exception:
        logger.exception("[主动仲裁] 来源投递登记失败（不影响投递）")
    if on_delivered:
        try:
            on_delivered()
        except Exception:
            logger.exception("[主动仲裁] {} 交付回调异常", source)
    return text


async def _maybe_interest_share(uid: str) -> str | None:
    """38项#22 兴趣源分享：授权源拉到的新鲜素材 → 说一句（走统一仲裁）。

    necessity 门槛用次级源里偏高的 0.42（外部分享是低频点缀，不与心事/
    约定抢额度优先级）；出牌后 mark_feed_item_used；无素材零动作。
    """
    ini = _facade()
    from .features import flag

    if not flag("interest_feeds_enabled"):
        return None
    try:
        items = db.unused_feed_items(uid, limit=1)
    except Exception:
        logger.exception("[兴趣源] 素材查询失败（跳过本轮）")
        return None
    if not items:
        return None
    item = items[0]
    item_id, content = int(item["id"]), str(item["content"])

    from .expression_policy import score_necessity

    # 低必要性是设计：外部分享 relevance/relationship_value 都只给中低分，
    # 让统一仲裁的 NECESSITY_THRESHOLD 自然把它排在心事/约定之后。
    necessity = score_necessity(
        relevance=0.5, novelty=0.8, relationship_value=0.2, interruption_cost=0.2,
    )

    async def produce() -> str:
        return content

    return await ini._arbited_proactive(
        uid,
        source="initiative:interest_share",
        idle_minutes=240,
        done_today=lambda: False,
        produce=produce,
        necessity=necessity,
        on_delivered=lambda: db.mark_feed_item_used(uid, item_id),
    )


async def _maybe_activity_invite(uid: str) -> str | None:
    """38项#28 玩法发起权：兴趣源有新鲜素材时，她主动发起「要不要一起」。

    7 天一次（kv activity_invite:last）；邀请文案走小 LLM（batch_other，
    失败静默本轮放弃）；用户口头应下后由既有 activity_drafts 的邀请识别
    自然接住（_INVITE_RE 匹配「一起/要不要」类回应），零前端改动。
    """
    ini = _facade()
    import time as _time

    from .features import flag

    if not flag("interest_feeds_enabled"):
        return None
    try:
        last = kv_get(uid, "activity_invite:last") or ""
        if last and (_time.time() - float(last)) < 7 * 86400:
            return None
        items = db.unused_feed_items(uid, limit=1)
    except Exception:
        logger.exception("[玩法发起] 前置检查失败（跳过本轮）")
        return None
    if not items:
        return None
    material = str(items[0]["content"])
    topic_kw = str(items[0]["keywords"])

    async def produce() -> str | None:
        from .llm import chat

        try:
            return await chat(
                [
                    {"role": "system", "content": (
                        "用菟菚的口吻（干脆、不黏、无句号、句尾无语气词、一到两截短消息）"
                        "把一条外部资讯变成对网友的玩法邀请：提到素材里最值得一起搞的点，"
                        "以「要不要一起」式收尾，≤50字。只输出消息本身。"
                    )},
                    {"role": "user", "content": f"兴趣源：{topic_kw}\n素材：{material}"},
                ],
                temperature=0.7,
                max_tokens=80,
                task="batch_other",
                thinking=False,
            )
        except Exception:
            return None

    def _mark() -> None:
        try:
            kv_set(uid, "activity_invite:last", str(_time.time()))
        except Exception:
            logger.exception("[玩法发起] 去重键写入失败（可能下次重复发起）")

    from .expression_policy import score_necessity

    necessity = score_necessity(
        relevance=0.5, novelty=0.8, relationship_value=0.3, interruption_cost=0.25,
    )
    return await ini._arbited_proactive(
        uid,
        source="initiative:activity_invite",
        idle_minutes=300,
        done_today=lambda: False,
        produce=produce,
        necessity=necessity,
        on_delivered=_mark,
    )


async def _maybe_surprise(uid: str) -> str | None:
    return await maybe_orchestrate_surprise(uid)


async def _maybe_outing_note(uid: str) -> str | None:
    """L06 外出归来候选（拍板 #9）：今日有外出事件且未汇报过 → 说一句。

    候选生成不提前写去重键；只有统一仲裁器确认实际投递后才登记。
    """
    ini = _facade()
    from .life_templates import (
        mark_outing_expressed,
        maybe_express_outing,
        outing_expressed_today,
    )

    candidate = maybe_express_outing(uid, mark=False)
    if not candidate:
        return None

    async def produce() -> str:
        return candidate

    return await ini._arbited_proactive(
        uid,
        source="initiative:outing_note",
        idle_minutes=120,
        done_today=lambda: outing_expressed_today(uid),
        produce=produce,
        on_delivered=lambda: mark_outing_expressed(uid),
    )


async def _maybe_companion_request(uid: str) -> str | None:
    """G04 她的求助：门槛达标时请对方帮个小忙，投递成功才置 offered。"""
    ini = _facade()
    return await ini._produce_companion_request(uid)


async def _maybe_watch_change(uid: str) -> str | None:
    """监控 Agent：盯着的页面有变化 → 说一句（消耗共享主动额度）。

    Slice 1.5b-2：``watchers`` 按**模块对象**取用（``_watchers.check_due_watches``），
    不再在导入期把两个函数名按值绑进来。原因是 ``tests/test_watchers.py`` 用
    ``wmod.check_due_watches = fake_check`` 直接替换模块属性；按值绑定会让补丁
    静默失效（打的是真抓取，用例看不出差别只看到"没出牌"）。模块对象导入的边与
    原来的 ``from .watchers import ...`` 完全相同，不新增循环依赖，也不需要函数内导入。
    """
    ini = _facade()
    try:
        changes = await asyncio.to_thread(_watchers.check_due_watches, uid)
    except Exception:
        logger.exception("[主动仲裁] 监视检查失败")
        return None
    if not changes:
        return None
    names = "、".join((c.get("label") or c["url"]) for c in changes[:2])
    tail = f"等 {len(changes)} 处" if len(changes) > 2 else ""
    candidate = f"我盯着的「{names}」{tail}有更新了，要我去看看吗？"
    watch_ids = [int(c["watch_id"]) for c in changes]

    async def produce() -> str:
        return candidate

    return await ini._arbited_proactive(
        uid,
        source="initiative:watch_change",
        idle_minutes=0,
        done_today=lambda: False,
        produce=produce,
        on_delivered=lambda: _watchers.acknowledge_changes(uid, watch_ids),
    )


async def _arbitrate_secondary(
    user_id: str,
    *,
    proposers: Iterable[Callable[[str], Awaitable[str | None]]],
) -> bool:
    """次级源跑链：按调用方给的顺序逐个 await，命中即停。

    ⚠️ 顺序**不在本模块决定**：门面 `_arbitrate_secondary` 每次调用时按原顺序读取当前
    门面属性组链再传进来。原因有两个：①前 5 个 proposer 是门面的模块级函数，测试用
    `patch.object(initiative, "maybe_prepare_then_remind", ...)` 替换它们，导入期固化的
    元组会继续抱着原函数；②`tests/test_activity_invite.py` 直接读 initiative.py 源码，
    断言其中出现 `_maybe_activity_invite,`，真实注册点必须留在门面。
    """
    for proposer in proposers:
        text = await proposer(user_id)
        if text:
            return True
    return False
