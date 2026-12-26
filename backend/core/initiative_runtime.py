# -*- coding: utf-8 -*-
"""主动运行时：主 tick、后台循环、前端拉模式。

从 core/initiative.py 抽出（刀 5，风险最高的一刀）。4 个函数：
- `_tick_once`：一轮主动检查（冷却 → 成本闸 → 桌面感知 → 次级仲裁 → 候选逐个生成与投递）
- `initiative_loop`：后台循环（迁移闸 → tick → sleep），异常吞掉后仍 sleep
- `poll_message_for`：前端轮询入口，返回一条 `ProactiveMessage` 或 None
- `poll_for`：兼容旧调用，只返回文字

## 两个模块级标量必须在门面（本刀最容易静默出错的地方）

`_last_global_run`（冷却时间戳）与 `_soft_focus_active`（本轮软勿扰标志）都留在门面。
测试会**直接赋值**它们（`test_initiative_soft_gate.py:26`、
`test_initiative_tick_contract.py:108-109`）也会 `patch.object` 它们。

因此本模块**只能**这样写：

    ini = _facade()
    ini._soft_focus_active = False          # 每轮开头重置
    now = time.time()
    if now - ini._last_global_run < ini.config.proactive_global_cooldown_sec:
        return 0
    ini._last_global_run = now              # 越过冷却判断后立即推进

⚠️ **不能写 `global _last_global_run, _soft_focus_active`**：在本模块里 global 只绑定本模块的
全局，门面那份不会变，冷却与软勿扰在生产里静默失效。
⚠️ 也**不能 `from .initiative import _last_global_run`**：标量导入即复制，读写分裂。

## 其余名字一律经门面

`_eligible_users` / `_proactive_done_today` / `_last_chat_ts` / `_idle_hours_for_user` /
`generate_proactive_content` / `_deliver` / `enqueue_proactive` / `_persist_proactive` /
`_arbitrate_secondary` / `_tick_once` / `poll_message_for` / `db` / `config` / `stage_of` /
`_STAGE_ORDER` / `_MIN_STAGE` / `_SOFT_FOCUS_*` 都是原模块全局查找，一律 `ini.xxx`——
多个测试从门面整体替换它们。

`time` / `asyncio` / `logger` 本地引用：测试 patch 的是共享模块对象的属性
（`initiative.time.time`、`initiative.asyncio.sleep`），本地 `import` 拿到同一对象能命中；
整体重绑定门面绑定的做法不会传过来（与刀 2/3/4 同一边界）。

`_facade()` 只在函数调用时执行，模块加载期不触发，避免循环导入。

## 绝不能顺手改的行为

1. 每轮**先**重置软勿扰标志，**包括随后因冷却早退的轮次**（源码契约：tick 契约的冷却用例
   用 cooldown=0，没覆盖"预置 True + 冷却早退"这一组合）。
2. 冷却未到返回 0 且**不推进**时间戳；一旦越过判断**立即推进**，即使后面成本闸/fullscreen/
   无候选早退（测试锁定）。
3. 成本闸拒绝返回 0、异常记日志后放行；桌面感知 fullscreen 硬静默、code 且输入密集只置软勿扰、
   异常放行（正常路径测试锁定，异常放行主要是源码契约）。
4. 次级仲裁只在"用户存在且非 focus"时调用，其异常吞掉后**继续**走通用候选。
5. 每用户先 `try_claim_active(uid, "initiative-loop", now=now)`；无 token 跳过且不结算。
6. 生成前取 epoch；空生成或生成后 epoch 失效 → `finish(False)` 并 continue。
7. `_deliver` 抛异常按"未实时投递"回退到 enqueue；enqueue 失败 → `finish(False)`。
8. **实时投递成功但落库失败 → 仍 `finish(True)`、`count += 1`、立即 continue**
   （已实测：这是既有行为，不是 bug）。
9. **"一轮至多 3 人"不是无条件行为**：只有普通成功路径走到末尾才 `if count >= 3: break`；
   第 8 条那条 `continue` 会**绕过**这个检查——5 个候选全部"实时成功+落库失败"时
   `_tick_once` 返回 **5**（2026-11-13 用原实现实测）。生产上另有 `_eligible_users` 的
   `[:3]` 限制人数，不要因此挪动这个 continue。
10. 轮询侧：成本闸异常是**静默 pass 放行**（与 tick 的记日志放行不同）；claim 来源固定
   `"initiative-poll"`；生成后先查 epoch、落库失败返回 None 且 `finish(False)`、落库后再查
   epoch、空消息也 `finish(False)`。
11. 后台循环：启动日志在循环前；每轮 try 内取迁移闸，未闸住则立即执行第一轮 tick；
   **sleep 在 try/except 之外**，间隔每轮现读 config；异常只捕 `Exception`
   （`CancelledError` 必须能传出去，app 关闭时靠它取消任务）。
"""
from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING

from ..storage.runtime import DatabaseLockedError
from .deferred import module as _deferred_module
from .log import logger

if TYPE_CHECKING:  # 仅注解；from __future__ import annotations 使运行期不求值
    from .initiative_delivery import ProactiveMessage


def _facade():
    """运行时取门面模块；只在函数调用时执行，不在模块加载时执行。

    Slice 1.5b-1：门面 ``initiative.py`` 在导入期就把本模块拉起来，本模块若反向
    ``from . import initiative`` 就是「门面 ↔ 实现」的 2-环。这里按名惰性取：
    运行时解析、跟着 ``patch.object(initiative, ...)`` 走，静态图里不留这条边。
    """
    return _deferred_module("initiative")


async def _tick_once() -> int:
    """执行一轮主动检查，返回实际主动的消息条数。"""
    ini = _facade()
    ini._soft_focus_active = False  # 38项#31：软勿扰标志随每轮 tick 刷新，不跨 tick 残留
    now = time.time()
    if now - ini._last_global_run < ini.config.proactive_global_cooldown_sec:
        return 0
    ini._last_global_run = now

    # D10 成本闸：hard/extreme 档自主主动整体暂停（次级源在 _arbited_proactive
    # 另有一道；此处拦主循环与通用主动，叙事面走行为帧 cost_line）
    try:
        from .cost_guard import check as _cost_ok

        if not _cost_ok("initiative"):
            return 0
    except DatabaseLockedError:
        logger.debug("[主动性] 加密锁定态：跳过本轮成本闸检查")
        return 0
    except Exception:
        logger.exception("[主动性] 成本闸异常，按放行处理")

    # NP-14 桌面感知：用户前台全屏（游戏/视频/演示）时本轮主动整体静默——
    # 分寸感是人格的一部分；开关默认关闭，关闭时不探测（隐私默认）。
    # 38项#31 软勿扰：前台是 IDE 且输入密集（< 60s）时不硬静默，改软降级——
    # 置 ini._soft_focus_active，_arbited_proactive 的 necessity 阈值 +0.15；
    # 开着 IDE 但没动（idle 高）/ browse / other 不降级。
    try:
        if ini.config.desktop_awareness:
            from .desktop_probe import probe_foreground

            probe = probe_foreground()
            if probe.get("category") == "fullscreen":
                return 0
            if (probe.get("category") == "code"
                    and float(probe.get("idle_seconds") or 0.0) < ini._SOFT_FOCUS_IDLE_SEC):
                ini._soft_focus_active = True
                logger.info("[主动性] 检测到写代码且输入密集，本轮软勿扰：次级源阈值抬升 {:.2f}",
                            ini._SOFT_FOCUS_BUMP)
    except Exception:
        logger.exception("[主动性] 桌面感知门异常，按放行处理")

    # 归档建议、约定跟进与心事：统一仲裁点出牌，一轮至多一条；
    # 与通用主动共享每日额度（额度用尽时下方 _eligible_users 自然全跳过）。
    try:
        from .persona_profiles import active_user_id

        uid = active_user_id()
        if ini.db.get_user(uid):
            await ini._arbitrate_secondary(uid)
    except DatabaseLockedError:
        logger.debug("[主动性] 加密锁定态：中止本轮主动执行")
        return 0
    except Exception as e:
        logger.warning("[主动性] 次级主动源仲裁失败: {}", e)

    users = ini._eligible_users()
    if not users:
        return 0

    count = 0
    for u in users:
        uid = u["user_id"]
        from .proactive_policy import finish_active_claim, try_claim_active

        claim_token = try_claim_active(uid, "initiative-loop", now=now)
        if not claim_token:
            continue
        from .reset import reset_epoch
        epoch = reset_epoch()
        message = await ini.generate_proactive_content(uid)
        if not message:
            finish_active_claim(uid, claim_token, success=False, source="initiative-loop")
            continue
        text, image = message["text"], message["image"]
        from .reset import epoch_is_current
        if not epoch_is_current(epoch):
            finish_active_claim(uid, claim_token, success=False, source="initiative-loop")
            continue
        # 投递：优先走 delivery hook（若注册，实时推给前端）；否则入队，
        # 等前端轮询 /api/initiative 时取走（离线也不丢失）。
        delivered = False
        try:
            delivered = await ini._deliver(uid, message)
        except Exception as e:
            logger.warning("[主动性] 投递失败: {}", e)
        if not delivered:
            if not await ini.enqueue_proactive(uid, text, image=image, epoch=epoch):
                finish_active_claim(uid, claim_token, success=False, source="initiative-loop")
                continue
        else:
            # 实时投递成功（不经 enqueue），仍需落库，避免刷新后丢失
            if not await ini._persist_proactive(uid, text, image=image, epoch=epoch):
                # 已实时送到用户，虽然落库失败也必须消耗额度，避免下一轮再发一遍。
                finish_active_claim(uid, claim_token, success=True, source="initiative-loop")
                count += 1
                continue
        if not epoch_is_current(epoch):
            finish_active_claim(uid, claim_token, success=False, source="initiative-loop")
            continue
        finish_active_claim(uid, claim_token, success=True, source="initiative-loop")
        logger.info("[主动性] 已主动联系 {}（{}）: {}", uid, "实时投递" if delivered else "入队待取", text[:40])
        count += 1
        if count >= 3:
            break
    return count


async def initiative_loop() -> None:
    """后台主动性循环：每 _CHECK_INTERVAL_SEC 检查一轮。

    异常全捕获，绝不因主动引擎故障拖垮服务。
    """
    ini = _facade()
    logger.info("[主动性] 引擎启动，轮询间隔 {}s", ini.config.proactive_check_interval_sec)
    while True:
        try:
            from ..storage import runtime as _rt

            if not _rt.migration_gate_engaged() and not (_rt.encrypted_mode() and _rt.locked()):
                n = await ini._tick_once()
                if n:
                    logger.info("[主动性] 本轮主动联系 {} 人", n)
        except DatabaseLockedError:
            logger.debug("[主动性] 加密锁定态：跳过本轮主动检查")
        except Exception as e:
            logger.warning("[主动性] 循环异常: {}", e)
        await asyncio.sleep(ini.config.proactive_check_interval_sec)


async def poll_message_for(user_id: str) -> ProactiveMessage | None:
    """供前端轮询：检查该用户是否「值得被主动联系」，是则生成并返回一条消息。

    与后台 loop 的区别：这是「拉」模式，由前端在打开窗口/定时轮询时调用，
    适合 Electron 桌面端这种有明确前台窗口的场景。返回消息文本或 None。
    """
    ini = _facade()
    from .reset import reset_epoch, reset_in_progress
    if reset_in_progress():
        return None
    # D10 成本闸：拉模式主动同样受熔断（用户聊天不经过本函数）
    try:
        from .cost_guard import check as _cost_ok

        if not _cost_ok("initiative"):
            return None
    except DatabaseLockedError:
        return None
    except Exception:
        pass
    try:
        epoch = reset_epoch()
        user = ini.db.get_user(user_id)
    except DatabaseLockedError:
        return None
    if not user:
        return None
    # 关系够近才主动
    if ini._STAGE_ORDER.get(ini.stage_of(user["affection"] or 0), 0) < ini._STAGE_ORDER[ini._MIN_STAGE]:
        return None
    # 今天已主动过
    if ini._proactive_done_today(user_id):
        return None
    # 最近在聊则不打扰。P3-37：与 push 通道同口径使用 _idle_hours_for_user——
    # 拉模式此前恒用 config 默认 6h，新用户前 3 天的 2h 档在桌面端主路径不生效
    last = ini._last_chat_ts(user_id)
    if last is not None and time.time() - last < ini._idle_hours_for_user(user_id) * 3600:
        return None
    from .proactive_policy import finish_active_claim, try_claim_active

    claim_token = try_claim_active(user_id, "initiative-poll")
    if not claim_token:
        return None
    message = await ini.generate_proactive_content(user_id)
    from .reset import epoch_is_current
    if not epoch_is_current(epoch):
        finish_active_claim(user_id, claim_token, success=False, source="initiative-poll")
        return None
    if message:
        if not await ini._persist_proactive(
            user_id, message["text"], image=message["image"], epoch=epoch
        ):
            finish_active_claim(user_id, claim_token, success=False, source="initiative-poll")
            return None
        if not epoch_is_current(epoch):
            finish_active_claim(user_id, claim_token, success=False, source="initiative-poll")
            return None
        finish_active_claim(user_id, claim_token, success=True, source="initiative-poll")
    else:
        finish_active_claim(user_id, claim_token, success=False, source="initiative-poll")
    return message


async def poll_for(user_id: str) -> str | None:
    """兼容旧调用：执行轮询主动，但只返回文字。"""
    ini = _facade()
    message = await ini.poll_message_for(user_id)
    return message["text"] if message else None
