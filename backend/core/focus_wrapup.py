# -*- coding: utf-8 -*-
"""F04 专注收尾：收尾素材生成 + ``wrapup_outbox`` 投递箱（重试 ≤2 次、幂等）。

为什么单独一层（Phase 1 Slice 1.2）：``focus.py`` 原本既管 25/50 分钟计时
状态机，又管内含 LLM 调用的收尾投递，两件事的时间尺度与失败模式完全不同
（计时是纯状态、收尾是异步外向动作）。抽出来后：

- 计时与惰性结算留在 ``focus.py``；
- 收尾资格、素材文案、投递箱状态机与重试预算都在本模块；
- ``wrapup_outbox`` 的 SQL 走 ``conversation_repo``（L1），本模块零裸连接；
- 旧名字（``focus.build_wrapup_material`` / ``focus.maybe_send_wrapup`` 等）
  由 ``focus.py`` re-export，调用方与既有测试无需改动。

事务语义：``enqueue_wrapup_locked`` / ``cancel_wrapup_locked`` **不提交**——
调用方（``focus.complete_focus`` / ``cancel_focus`` / ``current_focus`` 的
惰性结算）要求「活动状态 + 关系事件 + outbox」同一事务落盘，所以仓储只借
连接，提交与回滚交给最外层。
"""
from __future__ import annotations

from datetime import datetime

from ..repositories.conversation_repo import conversation_repo
from ..repositories.user_state_repo import user_state_repo
from ..storage.db_gateway import gateway
from .deferred import module as _deferred
from .log import logger

_WRAPUP_MIN_ELAPSED_SEC = 300  # 实际专注不足 5 分钟不触发复盘（避免秒开秒关也凑一句）
MAX_WRAPUP_ATTEMPTS = 2
_WRAPUP_MATERIAL_MAX = 100


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ---- 计时状态读取（Slice 1.5b-1：从 ``focus.py`` 下沉到这里）----
# 为什么下沉：收尾资格判断要看「这条专注现在长什么样」，而 ``focus.py`` 反过来
# 导入本模块（re-export 旧名字 ``build_wrapup_material`` / ``maybe_send_wrapup`` …），
# 两边互相 import 就是导入环。这几个函数是纯 SQL + 纯函数，放在本模块不会让
# ``focus.py`` 多依赖任何东西；``focus.py`` 反过来把它们当自己的名字继续用
# （``_parse_ts`` / ``_get_row_locked`` / ``_row_to_detail`` / ``get_focus``），
# 调用方与既有测试无需改动。


def _parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value)


def focus_row(user_id: str, activity_id: int):
    """只读一行专注活动（``kind='focus'``）；不存在返回 ``None``。"""
    with gateway.read() as conn:
        return conn.execute(
            "SELECT * FROM activities WHERE user_id = ? AND id = ? AND kind = 'focus'",
            (user_id, int(activity_id)),
        ).fetchone()


def focus_detail(row) -> dict:
    """活动行 → 对外的 detail 结构（剩余/已用秒数按此刻实算）。"""
    planned = int(row["planned_minutes"] or 0)
    status = row["status"]
    ends_at = row["ends_at"]
    if status == "active" and ends_at:
        remaining = max(0, int((_parse_ts(ends_at) - datetime.now()).total_seconds()))
    else:
        remaining = max(0, int(row["remaining_seconds"] or 0))
    return {
        "id": int(row["id"]),
        "kind": "focus",
        "title": row["title"],
        "status": status,
        "planned_minutes": planned,
        "remaining_seconds": remaining,
        "elapsed_seconds": max(0, planned * 60 - remaining),
        "ends_at": ends_at if status == "active" else None,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "completed_at": row["completed_at"],
    }


def get_focus(user_id: str, activity_id: int) -> dict | None:
    """读一段专注的当前详情；不存在返回 ``None``。"""
    with gateway.read():
        row = focus_row(user_id, activity_id)
        return focus_detail(row) if row else None


def wrapup_eligible(detail: dict) -> bool:
    """是否该由她说一句收尾：完成了、且实际专注过一小段（防秒开秒关）。"""
    return (
        detail.get("status") == "completed"
        and int(detail.get("elapsed_seconds") or 0) >= _WRAPUP_MIN_ELAPSED_SEC
    )


def build_wrapup_material(detail: dict, state=None) -> str:
    """收尾素材：只取真实已用时长/是否中断/用户显式目标，≤100 字。

    不评分、不声称用户完成了目标（F04 契约）。
    """
    parts: list[str] = []
    elapsed = int(detail.get("elapsed_seconds") or 0)
    if elapsed:
        parts.append(f"实际专注约 {max(1, round(elapsed / 60))} 分钟")
    if detail.get("status") == "cancelled":
        parts.append("这段是提前结束的")
    goal = str(detail.get("goal") or "").strip()
    if goal:
        parts.append(f"他开始时说要做的是「{goal[:30]}」")
    if state is not None:
        frame_line = str(getattr(state, "mood_line", "") or "").strip()
        if frame_line:
            parts.append(frame_line[:24])
    text = "；".join(parts)
    return text[:_WRAPUP_MATERIAL_MAX]


def enqueue_wrapup_locked(user_id: str, activity_id: int, detail: dict,
                          now: str) -> None:
    """完成专注时入箱（幂等：同 user/activity 只一条）。**不提交**，随调用方事务。"""
    from .features import flag

    if not flag("focus_wrapup_enabled") or not wrapup_eligible(detail):
        return
    conversation_repo.enqueue_wrapup_locked(
        user_id, int(activity_id), build_wrapup_material(detail),
        f"wrapup:{user_id}:{int(activity_id)}", now,
    )


def cancel_wrapup_locked(user_id: str, activity_id: int, now: str) -> int:
    """取消的活动永不发收尾。**不提交**，随调用方事务。"""
    return conversation_repo.cancel_wrapup_locked(user_id, int(activity_id), now)


def claim_wrapup(user_id: str, activity_id: int, *, now: str | None = None) -> dict | None:
    """认领一条待投递收尾；重试上限 ``MAX_WRAPUP_ATTEMPTS`` 次。"""
    return conversation_repo.claim_wrapup(
        user_id, int(activity_id), MAX_WRAPUP_ATTEMPTS, now=now or _now(),
    )


def finish_wrapup(user_id: str, activity_id: int, ok: bool, *,
                  now: str | None = None) -> None:
    """把收尾标记为终态（sent / failed）。"""
    conversation_repo.finish_wrapup(
        user_id, int(activity_id), "sent" if ok else "failed", now=now or _now(),
    )


def wrapup_pending(user_id: str, activity_id: int) -> dict | None:
    """投递箱里这条活动的当前行（含 status/attempt），不存在返回 None。"""
    return conversation_repo.get_wrapup(user_id, int(activity_id))


# 旧名字兼容（Slice 1.2 搬迁前它们在 core/focus.py 里是私有函数：
# ``focus._enqueue_wrapup_locked`` / ``focus._claim_wrapup`` / ``focus._finish_wrapup``）。
# 调用点（focus.complete_focus / current_focus / cancel_focus）与 tests/test_focus_wrapup.py
# 都按老名字调用，这里保留同名别名，而不是逼调用方改名。
_enqueue_wrapup_locked = enqueue_wrapup_locked
_claim_wrapup = claim_wrapup
_finish_wrapup = finish_wrapup


async def maybe_send_wrapup(user_id: str, activity_id: int) -> bool:
    """结束复盘：由她说一句简短收尾（不绩效评判）。

    经 enqueue_proactive 走既有投递队列（SSE + 落库），失败静默；
    这是用户发起的活动闭环消息，不消耗每日主动额度（语义保留）。
    F04：投递走 wrapup_outbox（唯一 user/activity、重试 ≤2 次、delivery_id 去重）；
    API 超时不回滚已完成的专注——完成事件与入箱都已先提交。
    """
    from .config import config

    if not config.focus_enabled:
        return False
    try:
        detail = get_focus(user_id, activity_id)
        if detail is None or not wrapup_eligible(detail):
            return False
        claim = claim_wrapup(user_id, activity_id, now=_now())
        if claim is None:
            return False  # 已投递 / 已取消 / 重试用尽
        user = user_state_repo.get_user(user_id)
        if not user:
            finish_wrapup(user_id, activity_id, False, now=_now())
            return False
        from .affection import stage_of
        from .llm import chat
        from .persona import build_system_prompt

        affection_val = user["affection"] or 0
        sys_prompt = build_system_prompt(
            stage=stage_of(affection_val),
            address=user["nickname_pref"] or "",
            lover_confirm=bool(user["lover_confirm"]),
            first_chat=False,
            affection=affection_val,
            user_id=user_id,
        )
        material = build_wrapup_material(detail)
        minutes = detail["planned_minutes"]
        msgs = [
            {"role": "system", "content": sys_prompt},
            {
                "role": "user",
                "content": (
                    f"对方刚结束一段 {minutes} 分钟的专注，这段时间你一直安静陪着。"
                    + (f"（可参考的真实情况：{material}）" if material else "")
                    + "现在时间到了，你说一句简短的收尾：告诉他时间到了，"
                    "让他起来活动一下或喝口水。一两句就够。"
                    "不要评价他做得好不好，不要统计、不要打分、不要问成果；"
                    "符合你的人格和说话方式，别加括号动作。"
                ),
            },
        ]
        text = ""
        try:
            text = (await chat(msgs, max_tokens=80, temperature=0.8,
                               thinking=False)).strip()[:160]  # 小预算：思考会吃光预算
        except Exception as e:
            logger.warning("[专注] 复盘文案生成失败，按重试预算处理: {}", e)
        if not text:
            if int(claim["attempt"]) + 1 >= MAX_WRAPUP_ATTEMPTS:
                text = "时间到了，起来动一动，喝口水。"  # 确定性短回顾兜底
            else:
                return False  # 保持 pending，留给下一次重试
        # 主动队列的门面在 initiative.py，它（经 initiative_runtime/arbiter）
        # 反过来导入 focus.py，而 focus.py 导入本模块——静态 import 就是导入环
        # （Slice 1.5b-1）。这里运行时按名取门面，patch 语义与原来一致。
        ok = await _deferred("initiative").enqueue_proactive(user_id, text)
        finish_wrapup(user_id, activity_id, ok, now=_now())
        return ok
    except Exception as e:
        logger.warning("[专注] 复盘消息生成失败（不影响完成流程）: {}", e)
        return False
