# -*- coding: utf-8 -*-
"""M3.2 专注陪伴：25/50 分钟安静模式的完整状态机。

设计要点（对齐 TECH-PLAN M3.2 与架构原则）：
- 复用 activities 表（kind='focus'，document_id=0 哨兵），不新建生命周期表；
  reset/备份/迁移清单因此自动覆盖，无需新增条目。
- 状态机：active ↔ paused → completed / cancelled；中断取消只留状态，
  不产生事件与复盘；自然到点采用惰性结算（任意读取时发现超时就自动完成），
  不依赖后台定时器，重启后按持久化的 ends_at 继续。
- 专注进行中主动引擎静默：initiative 的三处仲裁点查询 focus_in_progress，
  已暂停/已超时（等同结束）的专注不再静默。
- 结束只做简短复盘、不绩效评判：complete（自然到点或手动结束且实际
  专注满 _WRAPUP_MIN_ELAPSED_SEC）时记录 focus_finished 事件，并由 API 层
  异步触发一句她的收尾；复盘是用户发起的活动闭环消息，不占用每日主动额度。

Phase 1 Slice 1.2：收尾素材与 outbox 投递已抽到 ``focus_wrapup``（那边的
SQL 走 ``conversation_repo``）。本模块只留计时状态机，并把旧名字 re-export
出去（``build_wrapup_material`` / ``maybe_send_wrapup`` / ``wrapup_pending`` …），
调用方与既有测试不用改。
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from ..storage.db_gateway import gateway
from .activities import ActivityError, pause_all_active_locked
from .focus_wrapup import (
    MAX_WRAPUP_ATTEMPTS,
    _WRAPUP_MATERIAL_MAX,
    _WRAPUP_MIN_ELAPSED_SEC,
    _claim_wrapup,
    _enqueue_wrapup_locked,
    _finish_wrapup,
    _parse_ts,
    build_wrapup_material,
    cancel_wrapup_locked,
    focus_detail as _row_to_detail,
    focus_row as _get_row_locked,
    get_focus,
    maybe_send_wrapup,
    wrapup_eligible,
    wrapup_pending,
)

ALLOWED_MINUTES = (25, 50)
_SENTINEL_DOC_ID = 0
_FOCUS_CUE_RE = re.compile(
    r"专注|番茄钟|番茄工作|计时|陪我(?:学习|工作|写|赶|看)|"
    r"安静一会|别打扰我|我要(?:学习|工作|赶稿|写作业)了?"
)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


# Slice 1.5b-1：``_parse_ts`` / ``_get_row_locked`` / ``_row_to_detail`` /
# ``get_focus`` 的定义已下沉到 ``focus_wrapup.py``（收尾层要读计时状态，而本模块
# 反过来导入收尾层——两边互相 import 就是导入环）。这里按老名字导入，本文件的
# 调用点与 ``focus.get_focus`` 的旧路径都不变。


def list_focus(user_id: str, limit: int = 10) -> list[dict]:
    limit = max(1, min(30, int(limit)))
    with gateway.read() as conn:
        rows = conn.execute(
            "SELECT * FROM activities WHERE user_id = ? AND kind = 'focus' "
            "ORDER BY id DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
    return [_row_to_detail(row) for row in rows]


def start_focus(user_id: str, minutes: int) -> dict:
    """开始一段专注；同时只活跃一场，其它进行中的活动（含共读）被暂停。"""
    if int(minutes) not in ALLOWED_MINUTES:
        raise ActivityError(f"专注时长只支持 {' / '.join(map(str, ALLOWED_MINUTES))} 分钟")
    minutes = int(minutes)
    now = _now()
    ends_at = (datetime.now() + timedelta(minutes=minutes)).isoformat(timespec="seconds")
    with gateway.transaction() as conn:
        pause_all_active_locked(user_id, now)
        cur = conn.execute(
            "INSERT INTO activities "
            "(user_id, kind, document_id, title, status, position, "
            "planned_minutes, remaining_seconds, ends_at, created_at, updated_at) "
            "VALUES (?, 'focus', ?, ?, 'active', 0, ?, ?, ?, ?, ?)",
            (
                user_id,
                _SENTINEL_DOC_ID,
                f"专注 {minutes} 分钟",
                minutes,
                minutes * 60,
                ends_at,
                now,
                now,
            ),
        )
        activity_id = int(cur.lastrowid)
        row = _get_row_locked(user_id, activity_id)
    return _row_to_detail(row)


def pause_focus(user_id: str, activity_id: int) -> dict:
    """进行中 → 暂停：结算剩余时间并清空 ends_at。"""
    now = _now()
    with gateway.transaction() as conn:
        row = _get_row_locked(user_id, activity_id)
        if row is None:
            raise ActivityError("这段专注不存在")
        if row["status"] != "active":
            raise ActivityError("只有进行中的专注才能暂停")
        remaining = max(
            0, int((_parse_ts(row["ends_at"]) - datetime.now()).total_seconds())
        )
        conn.execute(
            "UPDATE activities SET status = 'paused', remaining_seconds = ?, "
            "ends_at = NULL, updated_at = ? WHERE id = ?",
            (remaining, now, activity_id),
        )
        row = _get_row_locked(user_id, activity_id)
    return _row_to_detail(row)


def resume_focus(user_id: str, activity_id: int) -> dict:
    """暂停 → 继续：按结算过的剩余时间重算 ends_at；互斥暂停其它活动。"""
    now = _now()
    with gateway.transaction() as conn:
        row = _get_row_locked(user_id, activity_id)
        if row is None:
            raise ActivityError("这段专注不存在")
        if row["status"] != "paused":
            raise ActivityError("只有已暂停的专注才能继续")
        remaining = max(0, int(row["remaining_seconds"] or 0))
        if remaining <= 0:
            raise ActivityError("这段专注时间已到，直接结束就好")
        pause_all_active_locked(user_id, now)
        ends_at = (datetime.now() + timedelta(seconds=remaining)).isoformat(timespec="seconds")
        conn.execute(
            "UPDATE activities SET status = 'active', ends_at = ?, updated_at = ? "
            "WHERE id = ?",
            (ends_at, now, activity_id),
        )
        row = _get_row_locked(user_id, activity_id)
    return _row_to_detail(row)


def _record_focus_finished_locked(user_id: str, activity_id: int, detail: dict, now: str) -> int | None:
    """幂等写入 focus_finished 事件（同一活动只留一条 active 事件）。"""
    from .relationship_events import record

    return record(
        user_id,
        "focus_finished",
        "activity",
        activity_id,
        subject=user_id,
        obj=detail["title"],
        payload={
            "planned_minutes": detail["planned_minutes"],
            "elapsed_seconds": detail["elapsed_seconds"],
        },
        confidence=1.0,
        occurred_at=now,
        commit=False,
    )


def complete_focus(user_id: str, activity_id: int) -> dict:
    """结束（完成）：进行中或暂停都可主动收尾；记录事件，复盘资格由 wrapup_eligible 判定。"""
    now = _now()
    with gateway.transaction() as conn:
        row = _get_row_locked(user_id, activity_id)
        if row is None:
            raise ActivityError("这段专注不存在")
        if row["status"] not in ("active", "paused"):
            raise ActivityError("这段专注已经结束了")
        # 结算剩余时间：进行中的按 ends_at 实算，暂停的用冻结值——
        # 否则 completed 行的 elapsed_seconds 会按开始时的初始剩余错算。
        if row["status"] == "active" and row["ends_at"]:
            remaining = max(
                0, int((_parse_ts(row["ends_at"]) - datetime.now()).total_seconds())
            )
        else:
            remaining = max(0, int(row["remaining_seconds"] or 0))
        conn.execute(
            "UPDATE activities SET status = 'completed', ends_at = NULL, "
            "remaining_seconds = ?, completed_at = ?, updated_at = ? WHERE id = ?",
            (remaining, now, now, activity_id),
        )
        detail = _row_to_detail(_get_row_locked(user_id, activity_id))
        event_id = _record_focus_finished_locked(user_id, activity_id, detail, now)
        # F04：完成事件先写，收尾消息同事务入箱（后台重试，不占主动额度）
        _enqueue_wrapup_locked(user_id, activity_id, detail, now)
    # P1-5：钩子（气质证据/初历）必须在事件真正提交之后登记
    if event_id is not None:
        from .relationship_events import register_event_hooks

        register_event_hooks(user_id, event_id, "focus_finished", occurred_at=now)
    return detail


def cancel_focus(user_id: str, activity_id: int) -> dict:
    """中断（取消）：只留状态，不产生事件与复盘。"""
    now = _now()
    with gateway.transaction() as conn:
        row = _get_row_locked(user_id, activity_id)
        if row is None:
            raise ActivityError("这段专注不存在")
        if row["status"] not in ("active", "paused"):
            raise ActivityError("这段专注已经结束了")
        conn.execute(
            "UPDATE activities SET status = 'cancelled', ends_at = NULL, "
            "completed_at = ?, updated_at = ? WHERE id = ?",
            (now, now, activity_id),
        )
        # F04：取消的活动永不发收尾
        cancel_wrapup_locked(user_id, activity_id, now)
        row = _get_row_locked(user_id, activity_id)
    return _row_to_detail(row)


def export_markdown(user_id: str, activity_id: int) -> str:
    """导出专注记录；只陈述计时事实，不做绩效评价。"""
    detail = get_focus(user_id, activity_id)
    if detail is None:
        raise ActivityError("这段专注不存在")
    status_label = {
        "active": "进行中",
        "paused": "已暂停",
        "completed": "已结束",
        "cancelled": "已中断",
    }.get(detail["status"], str(detail["status"]))
    elapsed_minutes = max(0, round(detail["elapsed_seconds"] / 60))
    lines = [
        f"# {detail['title']}",
        "",
        f"- 状态：{status_label}",
        f"- 计划时长：{detail['planned_minutes']} 分钟",
        f"- 已经过：约 {elapsed_minutes} 分钟",
        f"- 开始：{detail['created_at']}",
    ]
    if detail["completed_at"]:
        lines.append(f"- 结束：{detail['completed_at']}")
    lines.extend(["", "> 这是一段计时记录，不包含完成度、评分或绩效判断。", ""])
    return "\n".join(lines)


def current_focus(user_id: str, *, settle: bool = True) -> tuple[dict | None, bool]:
    """最近一段未结束的专注；超时未结算的在此惰性完成。

    返回 (detail, just_finished)：just_finished=True 表示本次读取触发了
    自然到点结算，调用方（API）可据此安排复盘。
    """
    just_finished = False
    with gateway.read() as conn:
        row = conn.execute(
            "SELECT * FROM activities WHERE user_id = ? AND kind = 'focus' "
            "AND status IN ('active', 'paused') ORDER BY id DESC LIMIT 1",
            (user_id,),
        ).fetchone()
        if row is None:
            return None, False
        timed_out = (
            row["status"] == "active"
            and row["ends_at"]
            and _parse_ts(row["ends_at"]) <= datetime.now()
        )
        if not timed_out:
            return _row_to_detail(row), just_finished
        if not settle:
            # 临时对话等只读调用：展示“已结束”的事实，但不在读取时完成结算、
            # 创建 artifact 或关系事件。下一次普通读取仍会走权威结算路径。
            detail = _row_to_detail(row)
            detail.update({
                "status": "completed",
                "remaining_seconds": 0,
                "elapsed_seconds": int(detail["planned_minutes"]) * 60,
            })
            return detail, False
    # 自然到点：惰性完成（不依赖后台定时器，重启后也能正确结算）。
    # 时间已跑完，剩余结算为 0，elapsed 才等于计划时长。
    now = _now()
    activity_id = int(row["id"])
    with gateway.transaction() as conn:
        conn.execute(
            "UPDATE activities SET status = 'completed', ends_at = NULL, "
            "remaining_seconds = 0, completed_at = ?, updated_at = ? WHERE id = ?",
            (now, now, activity_id),
        )
        detail = _row_to_detail(_get_row_locked(user_id, activity_id))
        event_id = _record_focus_finished_locked(user_id, activity_id, detail, now)
        # P1-6：自然到点是计时器主场景，收尾消息必须与手动结束一样入箱
        # （wrapup_outbox 只认 pending 行，漏入箱 = 收尾语永不发出）
        _enqueue_wrapup_locked(user_id, activity_id, detail, now)
    # P1-5：钩子（气质证据/初历）必须在事件真正提交之后登记
    if event_id is not None:
        from .relationship_events import register_event_hooks

        register_event_hooks(user_id, event_id, "focus_finished", occurred_at=now)
    return detail, True


def focus_in_progress(user_id: str) -> bool:
    """只读判定：此刻是否处于有效专注中（供主动引擎静默）。

    已暂停、已超时（等同结束，待惰性结算）的专注不静默——
    暂停期间用户显然在与她交互，超时则专注已事实结束。
    """
    try:
        with gateway.read() as conn:
            row = conn.execute(
                "SELECT ends_at FROM activities WHERE user_id = ? AND kind = 'focus' "
                "AND status = 'active' ORDER BY id DESC LIMIT 1",
                (user_id,),
            ).fetchone()
    except Exception:
        return False
    if row is None or not row["ends_at"]:
        return False
    return _parse_ts(row["ends_at"]) > datetime.now()


def focus_context(user_id: str, query: str, *, settle: bool = True) -> str:
    """仅在用户明显谈到专注/计时时注入当前专注状态，普通闲聊零注入。"""
    if not query or not _FOCUS_CUE_RE.search(query):
        return ""
    try:
        detail, just_finished = current_focus(user_id, settle=settle)
    except Exception:
        return ""
    if detail is None:
        return ""
    if just_finished or detail["status"] == "completed":
        return (
            f"你们刚结束一段 {detail['planned_minutes']} 分钟的专注陪伴。"
            "对方若提起，自然接一句收尾的话；不要评价他做得好不好、不要打分统计。"
        )
    if detail["status"] == "active":
        minutes_left = max(1, round(detail["remaining_seconds"] / 60))
        return (
            f"你们正在一段 {detail['planned_minutes']} 分钟的专注陪伴里，"
            f"还剩约 {minutes_left} 分钟。你在安静陪他，不主动找话题；"
            "他来找你说话时回复保持简短、安静，别把他聊跑神。"
        )
    return (
        f"你们有一段 {detail['planned_minutes']} 分钟的专注暂停着。"
        "他提到时自然回应，可以提醒他继续或结束。"
    )


# ---- F04 收尾子域已迁到 focus_wrapup.py ----
# 文件顶部 import 的那批名字就是旧 API 的 re-export：
# ``focus.build_wrapup_material`` / ``focus.wrapup_eligible`` / ``focus.wrapup_pending``
# / ``focus._enqueue_wrapup_locked`` / ``focus._claim_wrapup`` / ``focus._finish_wrapup``
# / ``focus.maybe_send_wrapup`` / ``focus.MAX_WRAPUP_ATTEMPTS`` 仍然按老路径可用
# （api/focus.py 与 tests/test_focus_wrapup.py 就是这么调的）。收尾素材文案、
# 投递箱状态机与重试预算全部在 focus_wrapup.py，SQL 走 conversation_repo。

