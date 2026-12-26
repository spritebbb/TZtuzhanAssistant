# -*- coding: utf-8 -*-
"""L1 运维/统计仓储：tasks / watches / stickers / usage_log / job_runs /
experience_metrics / persona_evolution_log / voice_profiles / voice_manifests。

职责边界（Phase 1 Slice 1.2）：

- 只做表 ↔ SQL 的翻译；「间隔下限 30 分钟」「冷却 24 小时」「档位阈值」
  这类判断都留在 core（watchers / cost_guard / persona_evolution /
  experience_metrics）。
- 读走 ``gateway.read()``、写走 ``gateway.transaction()``。
- tasks / stickers / job_runs / voice_profiles / voice_manifests 本切片只登记
  ``TableSpec``（重置覆盖面先补齐），读写仍留在各自域模块，留给后续切片迁移；
  本文件只提供本切片消费方（watchers / cost_guard / persona_evolution /
  experience_metrics）需要的 SQL。

层约束（硬性）：只允许标准库、``backend.foundation.*``、``backend.storage.db_gateway``。
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from backend.foundation.reset_registry import (
    SCOPE_GLOBAL,
    SCOPE_GLOBAL_EPHEMERAL,
    SCOPE_PER_USER,
    TableSpec,
    reset_registry,
)
from backend.storage.db_gateway import DatabaseGateway, gateway

__all__ = ["OpsRepo", "ops_repo", "OPS_TABLES"]

_OWNER = "ops"

#: 本仓储负责的表。job_runs 无 user_id 列（按 scope_key 归属，属「全局短生命
#: 周期」），voice_profiles / voice_manifests 是运行资产（按 persona 归属）。
#: 全局表整表清、job_runs 由重置流程按 scope_key 精确清。
OPS_TABLES: tuple[TableSpec, ...] = (
    TableSpec(name="tasks", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="tasks", owner=_OWNER),
    TableSpec(name="watches", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="tasks", owner=_OWNER),
    TableSpec(name="stickers", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="life", owner=_OWNER),
    TableSpec(name="usage_log", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="", owner=_OWNER),
    TableSpec(name="job_runs", scope=SCOPE_GLOBAL_EPHEMERAL, user_id_column="",
              bundle_category="", owner=_OWNER),
    TableSpec(name="experience_metrics", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="", owner=_OWNER),
    TableSpec(name="persona_evolution_log", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="life", owner=_OWNER),
    TableSpec(name="voice_profiles", scope=SCOPE_GLOBAL, user_id_column="",
              bundle_category="", owner=_OWNER),
    TableSpec(name="voice_manifests", scope=SCOPE_GLOBAL, user_id_column="",
              bundle_category="", owner=_OWNER),
)

_WATCH_LIST_COLUMNS = (
    "id, url, label, interval_minutes, last_checked_at, last_changed_at, status"
)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class OpsRepo:
    """运维/统计域的表级读写。"""

    def __init__(self, gw: DatabaseGateway | None = None) -> None:
        self._gateway = gw if gw is not None else gateway

    @property
    def gateway(self) -> DatabaseGateway:
        return self._gateway

    # ================= watches（监控 Agent） =================

    def upsert_watch(self, user_id: str, url: str, label: str, interval_minutes: int,
                     *, now: str | None = None) -> dict | None:
        """同 user+url 幂等：重复添加只更新标签/间隔并恢复 active。"""
        moment = now or _now()
        with self._gateway.transaction() as conn:
            conn.execute(
                "INSERT INTO watches (user_id, url, label, interval_minutes, status,"
                " created_at, updated_at) VALUES (?, ?, ?, ?, 'active', ?, ?) "
                "ON CONFLICT(user_id, url) DO UPDATE SET "
                "label = excluded.label, interval_minutes = excluded.interval_minutes,"
                " status = 'active', updated_at = excluded.updated_at",
                (user_id, url, label, int(interval_minutes), moment, moment),
            )
            row = conn.execute(
                "SELECT * FROM watches WHERE user_id = ? AND url = ?", (user_id, url)
            ).fetchone()
        return dict(row) if row is not None else None

    def get_watch(self, user_id: str, url: str) -> dict | None:
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT * FROM watches WHERE user_id = ? AND url = ?", (user_id, url)
            ).fetchone()
        return dict(row) if row is not None else None

    def list_watches(self, user_id: str) -> list[dict]:
        with self._gateway.read() as conn:
            rows = conn.execute(
                f"SELECT {_WATCH_LIST_COLUMNS} FROM watches WHERE user_id = ? "
                f"ORDER BY id DESC",
                (user_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def delete_watch(self, user_id: str, watch_id: int) -> int:
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM watches WHERE user_id = ? AND id = ?",
                (user_id, int(watch_id)),
            )
        return int(cur.rowcount or 0)

    def acknowledge_watches(self, user_id: str, watch_ids: list[int], *,
                            now: str | None = None) -> int:
        """投递成功后把 notified 哈希推进到当前哈希。"""
        ids = sorted({int(item) for item in watch_ids if int(item) > 0})
        if not ids:
            return 0
        placeholders = ",".join("?" for _ in ids)
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                f"UPDATE watches SET last_notified_hash = last_hash, updated_at = ? "
                f"WHERE user_id = ? AND id IN ({placeholders})",
                (now or _now(), user_id, *ids),
            )
        return max(0, int(cur.rowcount or 0))

    def active_watches(self, user_id: str | None = None) -> list[dict]:
        sql = "SELECT * FROM watches WHERE status = 'active'"
        params: list = []
        if user_id:
            sql += " AND user_id = ?"
            params.append(user_id)
        with self._gateway.read() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def mark_watch_checked(self, watch_id: int, *, checked_at: str,
                           last_hash: str | None = None,
                           last_notified_hash: str | None = None,
                           changed_at: str | None = None) -> int:
        """记录一次检查：更新检查时刻，可选推进哈希/变化时刻（列名固定，无注入面）。"""
        assignments = ["last_checked_at = ?", "updated_at = ?"]
        params: list = [checked_at, checked_at]
        if last_hash is not None:
            assignments.append("last_hash = ?")
            params.append(last_hash)
        if last_notified_hash is not None:
            assignments.append("last_notified_hash = ?")
            params.append(last_notified_hash)
        if changed_at is not None:
            assignments.append("last_changed_at = ?")
            params.append(changed_at)
        params.append(int(watch_id))
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                f"UPDATE watches SET {', '.join(assignments)} WHERE id = ?", params
            )
        return int(cur.rowcount or 0)

    # ================= usage_log（成本口径） =================

    def month_token_totals(self, month_prefix: str) -> tuple[int, int]:
        """某月（``YYYY-MM-`` 前缀）全站 usage_log 的 (prompt, completion) 合计。"""
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(prompt_tokens), 0), COALESCE(SUM(completion_tokens), 0) "
                "FROM usage_log WHERE ts LIKE ?",
                (month_prefix + "%",),
            ).fetchone()
        return (int(row[0] or 0), int(row[1] or 0))

    # ================= experience_metrics（P3-05B） =================

    def record_metric(self, user_id: str, kind: str, value: str, *,
                      count: int = 1, day: str | None = None,
                      now: str | None = None) -> None:
        """同日同键累加计数（不存正文，value 由调用方先截断）。"""
        moment = now or _now()
        with self._gateway.transaction() as conn:
            conn.execute(
                "INSERT INTO experience_metrics "
                "(user_id, kind, value, count, day, updated_at) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(user_id, kind, value, day) DO UPDATE SET "
                "count = count + excluded.count, updated_at = excluded.updated_at",
                (user_id, kind, value, int(count),
                 day or datetime.now().date().isoformat(), moment),
            )

    def metric_summary(self, user_id: str, *, cutoff_day: str, days: int) -> list[dict]:
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT kind, SUM(count) AS total FROM experience_metrics "
                "WHERE user_id = ? AND day >= date(?, ?) GROUP BY kind ORDER BY kind",
                (user_id, cutoff_day, f"-{int(days)} days"),
            ).fetchall()
        return [{"kind": row["kind"], "total": int(row["total"])} for row in rows]

    def clear_metrics(self, user_id: str) -> int:
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM experience_metrics WHERE user_id = ?", (user_id,)
            )
        return int(cur.rowcount or 0)

    # ================= persona_evolution_log（P3-05A） =================

    def evolution_chain(self, user_id: str, parameter: str) -> list[dict]:
        """未撤销演化链（重放得到当前值）；按 id 升序。"""
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT id, source_event_id, old, new FROM persona_evolution_log "
                "WHERE user_id = ? AND parameter = ? AND reverted_at IS NULL ORDER BY id",
                (user_id, parameter),
            ).fetchall()
        return [dict(row) for row in rows]

    def last_evolution_at(self, user_id: str, parameter: str) -> str | None:
        """最近一次真实入账时间（撤销/幂等跳过不算，不进冷却）。"""
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT created_at FROM persona_evolution_log "
                "WHERE user_id = ? AND parameter = ? AND reverted_at IS NULL AND delta != 0 "
                "ORDER BY id DESC LIMIT 1",
                (user_id, parameter),
            ).fetchone()
        return str(row["created_at"]) if row is not None else None

    def find_evolution_by_source(self, user_id: str, parameter: str,
                                source_event_id: int) -> dict | None:
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT id, reverted_at FROM persona_evolution_log WHERE user_id = ? "
                "AND parameter = ? AND source_event_id = ?",
                (user_id, parameter, int(source_event_id)),
            ).fetchone()
        return dict(row) if row is not None else None

    def insert_evolution(self, user_id: str, *, source_event_id: int | None,
                         parameter: str, old: float, new: float, delta: float,
                         rule_version: int, reason: str, created_at: str) -> int:
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO persona_evolution_log "
                "(user_id, source_event_id, parameter, old, new, delta, rule_version, "
                "reason, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (user_id, source_event_id, parameter, float(old), float(new),
                 round(float(delta), 6), int(rule_version), reason, created_at),
            )
        return int(cur.lastrowid)

    def get_evolution(self, log_id: int, user_id: str) -> dict | None:
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT id, parameter, old, new, delta, created_at, reverted_at "
                "FROM persona_evolution_log WHERE id = ? AND user_id = ?",
                (int(log_id), user_id),
            ).fetchone()
        return dict(row) if row is not None else None

    def revert_evolution(self, log_id: int, *, reverted_at: str) -> int:
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "UPDATE persona_evolution_log SET reverted_at = ? "
                "WHERE id = ? AND reverted_at IS NULL",
                (reverted_at, int(log_id)),
            )
        return int(cur.rowcount or 0)

    def has_evolution(self, user_id: str, parameter: str) -> bool:
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT 1 FROM persona_evolution_log WHERE user_id = ? AND parameter = ? "
                "AND reverted_at IS NULL LIMIT 1",
                (user_id, parameter),
            ).fetchone()
        return row is not None

    def evolution_history(self, user_id: str, parameter: str | None = None,
                          limit: int = 30) -> list[dict]:
        sql = ("SELECT id, parameter, old, new, delta, reason, created_at, reverted_at, "
               "source_event_id FROM persona_evolution_log WHERE user_id = ?")
        params: list = [user_id]
        if parameter:
            sql += " AND parameter = ?"
            params.append(parameter)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with self._gateway.read() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    # ================= tasks（任务/目标追踪） =================
    # Phase 1 Slice 1.3a：userdb 的任务读写整块迁入。排序口径保持原样——
    # 带 status 过滤时按优先级，不带时先按状态（进行中→待办→阻塞）再按优先级。

    def create_task(self, user_id: str, content: str, priority: str = "P1",
                    phase: str = "") -> int:
        """创建任务，返回 id（初始状态 pending）。"""
        moment = datetime.now().isoformat()
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO tasks (user_id, content, status, phase, priority, "
                "created_at, updated_at) VALUES (?, ?, 'pending', ?, ?, ?, ?)",
                (user_id, content, phase, priority, moment, moment),
            )
        return int(cur.lastrowid or 0)

    def list_tasks(self, user_id: str, status: str | None = None) -> list[dict]:
        """列出任务；status 可选过滤（pending / in_progress / completed / blocked）。"""
        if status:
            sql = (
                "SELECT * FROM tasks WHERE user_id = ? AND status = ? ORDER BY "
                "CASE priority WHEN 'P0' THEN 0 WHEN 'P1' THEN 1 WHEN 'P2' THEN 2 "
                "ELSE 3 END, created_at DESC"
            )
            params: tuple = (user_id, status)
        else:
            sql = (
                "SELECT * FROM tasks WHERE user_id = ? ORDER BY "
                "CASE status WHEN 'in_progress' THEN 0 WHEN 'pending' THEN 1 "
                "WHEN 'blocked' THEN 2 ELSE 3 END, "
                "CASE priority WHEN 'P0' THEN 0 WHEN 'P1' THEN 1 WHEN 'P2' THEN 2 "
                "ELSE 3 END, created_at DESC"
            )
            params = (user_id,)
        with self._gateway.read() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def get_task(self, user_id: str, task_id: int) -> dict | None:
        with self._gateway.read() as conn:
            row = conn.execute(
                "SELECT * FROM tasks WHERE user_id = ? AND id = ?",
                (user_id, int(task_id)),
            ).fetchone()
        return dict(row) if row is not None else None

    def update_task(self, user_id: str, task_id: int, **kwargs: str) -> bool:
        """按列白名单更新任务；status 切到 completed 时补 completed_at，回退时清空。"""
        allowed = {"content", "status", "phase", "priority", "progress", "blocked_reason"}
        updates = {key: value for key, value in kwargs.items()
                   if key in allowed and value is not None}
        if not updates:
            return False
        moment = datetime.now().isoformat()
        updates["updated_at"] = moment
        if updates.get("status") == "completed":
            updates["completed_at"] = moment
        elif "status" in updates:
            # 从已完成回退到其它状态：清理完成时间，避免残留误导
            updates["completed_at"] = None
        # 列名已由白名单约束，值全部走参数绑定（含 None 也能正确写入 SQL NULL）
        set_clause = ", ".join(f"{name} = ?" for name in updates)
        params = list(updates.values()) + [user_id, int(task_id)]
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                f"UPDATE tasks SET {set_clause} WHERE user_id = ? AND id = ?", params
            )
        # rowcount 才是「真改到了那一行」的证据：不存在的 task_id 走同一条 SQL
        # 不会报错，旧实现无条件 return True 会把「没这个任务」伪装成更新成功。
        return bool(cur.rowcount)

    def replace_tasks(self, user_id: str, items: list[dict], *,
                      preserve_agent: bool = True) -> list[dict]:
        """用 ``items`` 整体替换该用户的任务清单（TODO 面板的全量改写语义）。

        为什么必须原子：``todo_write`` 的语义是「这份清单就是最新的全部待办」。
        分两条语句先删后插时，中途异常会留下「删光了但没插上」的空清单——用户
        的待办直接消失，且没有任何错误信号。整段包进一次事务，要么全换、要么不动。

        ``preserve_agent=True``（默认）时保护 ``phase == "agent"`` 的行：那是
        ``turn_effects`` 为「聊天派活」建的 ``[Agent任务]`` 关联待办，属于 Agent
        面板的产物，不该被一次 TODO 重写顺手抹掉。传入的条目里本身就带
        ``phase="agent"`` 时不适用这条保护（调用方明确要写 agent 行）。

        返回：**提交之后**重新查出来的最新清单（含自增 id）。
        """
        moment = datetime.now().isoformat()
        rows = [self._normalize_task_row(user_id, item, moment)
                for item in (items or []) if isinstance(item, dict)]
        keep_agent = preserve_agent and not any(
            str(item.get("phase") or "") == "agent" for item in (items or [])
            if isinstance(item, dict)
        )
        with self._gateway.transaction() as conn:
            if keep_agent:
                conn.execute(
                    "DELETE FROM tasks WHERE user_id = ? AND COALESCE(phase, '') != 'agent'",
                    (user_id,),
                )
            else:
                conn.execute("DELETE FROM tasks WHERE user_id = ?", (user_id,))
            if rows:
                conn.executemany(
                    "INSERT INTO tasks (user_id, content, status, phase, priority, "
                    "progress, blocked_reason, created_at, updated_at, completed_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    rows,
                )
        return self.list_tasks(user_id)

    @staticmethod
    def _normalize_task_row(user_id: str, item: dict, moment: str) -> tuple:
        """把一条待办 dict 规范成 INSERT 的绑定元组（列顺序与 ``replace_tasks`` 一致）。"""
        status = str(item.get("status") or "pending")
        completed_at = item.get("completed_at")
        if not completed_at and status == "completed":
            completed_at = moment
        return (
            user_id,
            str(item.get("content") or ""),
            status,
            str(item.get("phase") or ""),
            str(item.get("priority") or "P1"),
            str(item.get("progress") or ""),
            str(item.get("blocked_reason") or ""),
            str(item.get("created_at") or moment),
            moment,
            completed_at,
        )

    def delete_task(self, user_id: str, task_id: int) -> bool:
        with self._gateway.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM tasks WHERE user_id = ? AND id = ?", (user_id, int(task_id))
            )
        return bool(cur.rowcount)

    # ================= usage_log（D5 成本面板） =================

    def log_usage(self, user_id: str, channel: str, model: str, prompt_tokens: int,
                  completion_tokens: int, estimated: bool = False) -> None:
        """记录一次 LLM 调用的 token 用量（单条插入，调用方已兜底异常）。"""
        with self._gateway.transaction() as conn:
            conn.execute(
                "INSERT INTO usage_log (user_id, channel, model, prompt_tokens, "
                "completion_tokens, estimated, ts) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (user_id, channel, model, int(prompt_tokens), int(completion_tokens),
                 1 if estimated else 0, _now()),
            )

    def usage_summary(self, user_id: str, days: int = 7) -> dict:
        """聚合用量：今天 / 近 N 天总量 + 近 N 天按 channel 分组。"""
        today = datetime.now().date().isoformat()
        since = (datetime.now().date() - timedelta(days=max(0, int(days) - 1))).isoformat()
        with self._gateway.read() as conn:
            def _sum(where: str, args: tuple) -> dict:
                row = conn.execute(
                    "SELECT COALESCE(SUM(prompt_tokens), 0) p, "
                    "COALESCE(SUM(completion_tokens), 0) c, COUNT(*) n, "
                    "COALESCE(SUM(estimated), 0) e FROM usage_log "
                    f"WHERE user_id = ? AND {where}",
                    (user_id, *args),
                ).fetchone()
                return {"prompt": row["p"], "completion": row["c"],
                        "calls": row["n"], "estimated": row["e"]}

            # 两个 _sum 与分渠道查询都在同一个读上下文里算完：共享连接上的
            # 读与其它线程的未提交事务不再交错。
            today_stat = _sum("ts >= ?", (today,))
            period_stat = _sum("ts >= ?", (since,))
            by_channel_rows = conn.execute(
                "SELECT channel, COALESCE(SUM(prompt_tokens), 0) p, "
                "COALESCE(SUM(completion_tokens), 0) c, COUNT(*) n FROM usage_log "
                "WHERE user_id = ? AND ts >= ? GROUP BY channel ORDER BY p + c DESC",
                (user_id, since),
            ).fetchall()
        return {
            "today": today_stat,
            "period": period_stat,
            "days": int(days),
            "by_channel": [
                {"channel": row["channel"], "prompt": row["p"],
                 "completion": row["c"], "calls": row["n"]}
                for row in by_channel_rows
            ],
        }

    # ================= stickers（表情包收藏） =================
    # 旧实现里 save_sticker 遇到 OperationalError 会重跑一遍建表脚本兜底——那
    # 是「userdb 自己持有建表能力」时代的产物；现在连接一律由网关经迁移建好，
    # 建表兜底已无意义（仓储也不允许 import storage.migrations）。

    def save_sticker(self, user_id: str, file: str, url: str, desc: str,
                     emotion: str = "") -> int:
        """收藏一张表情包；同 URL 已存在则累计 count，返回记录 id。"""
        with self._gateway.transaction() as conn:
            row = conn.execute(
                "SELECT id FROM stickers WHERE user_id = ? AND url = ?", (user_id, url)
            ).fetchone()
            if row is not None:
                conn.execute(
                    "UPDATE stickers SET count = count + 1, "
                    "desc = CASE WHEN desc = '' THEN ? ELSE desc END WHERE id = ?",
                    (desc, int(row["id"])),
                )
                if emotion:
                    self.update_sticker_emotion(int(row["id"]), emotion)
                return int(row["id"])
            cur = conn.execute(
                "INSERT INTO stickers (user_id, file, url, desc, emotion, count, ts) "
                "VALUES (?, ?, ?, ?, ?, 1, ?)",
                (user_id, file, url, desc, emotion, _now()),
            )
        return int(cur.lastrowid)

    def get_stickers(self, user_id: str, limit: int = 50) -> list[dict]:
        """该用户收藏的表情包（按出现次数降序，热门靠前）。"""
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT * FROM stickers WHERE user_id = ? "
                "ORDER BY count DESC, id DESC LIMIT ?",
                (user_id, max(1, int(limit))),
            ).fetchall()
        return [dict(row) for row in rows]

    def mark_sticker_used(self, sticker_id: int) -> None:
        """记录一次复用，让常用收藏自然排到前面。"""
        if not sticker_id:
            return
        with self._gateway.transaction() as conn:
            conn.execute(
                "UPDATE stickers SET count = count + 1 WHERE id = ?", (int(sticker_id),)
            )

    def get_sticker_by_desc(self, user_id: str, keyword: str,
                            limit: int = 30) -> list[dict]:
        """按描述关键词挑表情包（话题匹配回发）：按命中词数 + 热度排序。"""
        terms = [term for term in re.split(r"[\s,，。！、/]+", keyword.strip()) if term]
        if not terms:
            return []
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT * FROM stickers WHERE user_id = ? ORDER BY count DESC LIMIT 300",
                (user_id,),
            ).fetchall()
        scored: list[tuple[int, dict]] = []
        for row in rows:
            hits = sum(1 for term in terms if term in (row["desc"] or ""))
            if hits > 0:
                scored.append((hits, dict(row)))
        scored.sort(key=lambda pair: (pair[0], pair[1].get("count", 0)), reverse=True)
        return [item for _, item in scored[: max(1, int(limit))]]

    def get_sticker_by_emotion(self, user_id: str, emotion: str,
                               limit: int = 10) -> list[dict]:
        """按情绪标签挑表情包（双向子串匹配：'开心' 命中 '很开心' 与 '开心果'）。"""
        target = emotion.strip()
        if not target:
            return []
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT * FROM stickers WHERE user_id = ? ORDER BY count DESC LIMIT 300",
                (user_id,),
            ).fetchall()
        hits: list[dict] = []
        for row in rows:
            labels = [label.strip() for label in (row["emotion"] or "").split(",")
                      if label.strip()]
            if any(target in label or label in target for label in labels):
                hits.append(dict(row))
        hits.sort(key=lambda item: -item.get("count", 0))
        return hits[: max(1, int(limit))]

    def update_sticker_emotion(self, sticker_id: int, emotion: str) -> None:
        """为指定表情包写入/合并情绪标签（去重后按字典序拼回）。"""
        if not sticker_id:
            return
        target = emotion.strip()
        if not target:
            return
        with self._gateway.transaction() as conn:
            row = conn.execute(
                "SELECT emotion FROM stickers WHERE id = ?", (int(sticker_id),)
            ).fetchone()
            if row is None:
                return
            merged = {label.strip() for label in (row["emotion"] or "").split(",")
                      if label.strip()}
            merged.update(label.strip() for label in target.split(",") if label.strip())
            conn.execute(
                "UPDATE stickers SET emotion = ? WHERE id = ?",
                (",".join(sorted(merged)), int(sticker_id)),
            )


# 模块级单例：与 userdb 共享全局网关。
ops_repo = OpsRepo()

reset_registry.register_many(OPS_TABLES)
