# -*- coding: utf-8 -*-
"""目录插件包：任务规划（TODO）（``plugins/todo/``）。

设计取舍
--------
1. **两个工具，不是六个**。旧版是 ``todo_create / todo_list / todo_get /
   todo_update / todo_complete / todo_delete``，模型要先记住 id、再逐条改状态，
   一轮里能说出「任务 3 完成」却改了任务 5。dsh 范式是「每次给我完整清单」：
   ``todo_write(todos=[...])`` 原子替换 + ``todo_read`` 只读查询，清单本身就是
   真相源，不需要 id 往返。
2. **存储真相源不动**：仍然落在 ``ops_repo``（``bot.db`` 的 ``tasks`` 表），
   没有改用 ``ctx.storage``。``turn_effects.py`` 会往同一张表写
   ``[Agent任务]``（``phase="agent"``）行，``test_effect_ledger.py`` 直接读
   ``tasks`` —— 换存储会把这两处一起打断。
3. **配置实时读**：``single_in_progress`` / ``max_items`` / ``default_priority``
   每次调用现读 ``ctx.config``，面板改完立刻生效，不重载插件。
"""
from __future__ import annotations

from backend.core import userdb
from backend.core.current_user import current_user_id
from backend.tools.base import ToolRegistry, tool_failure

#: 注入的插件上下文（配置闸门用；None = 只有 manifest 默认值可用）。
_ctx = None

_DEFAULT_PRIORITY = "P1"
_VALID_PRIORITIES = ("P0", "P1", "P2", "P3")
_MAX_CONTENT_CHARS = 500
_DEFAULT_MAX_ITEMS = 50

#: 状态图标（展示用）。
_STATUS_ICON = {
    "pending": "⏳",
    "in_progress": "🔄",
    "completed": "✅",
    "blocked": "🚫",
}

#: 中英文状态归一映射（旧 bug：``todo_list`` 的映射把中文映射成中文再被当作
#: 非法值丢弃，于是「进行中」筛出全部任务）。写与读必须共用这一份。
_STATUS_ALIASES = {
    "pending": "pending",
    "待处理": "pending",
    "待办": "pending",
    "in_progress": "in_progress",
    "inprogress": "in_progress",
    "进行中": "in_progress",
    "completed": "completed",
    "done": "completed",
    "已完成": "completed",
    "完成": "completed",
    "blocked": "blocked",
    "受阻": "blocked",
    "阻塞": "blocked",
}

#: 对外展示的合法状态清单（报错文案用）。
_STATUS_HINT = "pending / in_progress / completed / blocked"

#: 面板里用的中文状态标签（与工具输出里的图标分开：面板是给人看的列表，
#: 文字标签比图标更省地方，也更容易被读屏软件念对）。
_STATUS_LABEL = {
    "pending": "待处理",
    "in_progress": "进行中",
    "completed": "已完成",
    "blocked": "受阻",
}


# --------------------------------------------------------------------------- #
# 配置读取（每个都「读坏回落默认值」，配置面不可用不许拖垮工具）
# --------------------------------------------------------------------------- #


def _config(key: str, default):
    ctx = _ctx
    if ctx is None:
        return default
    try:
        return ctx.config.get(key, default)
    except Exception:  # noqa: BLE001
        return default


def _default_priority() -> str:
    value = _config("default_priority", _DEFAULT_PRIORITY)
    if isinstance(value, str) and value.strip().upper() in _VALID_PRIORITIES:
        return value.strip().upper()
    return _DEFAULT_PRIORITY


def _max_items() -> int:
    raw = _config("max_items", _DEFAULT_MAX_ITEMS)
    if isinstance(raw, bool):
        return _DEFAULT_MAX_ITEMS
    try:
        value = int(float(raw))
    except (TypeError, ValueError):
        return _DEFAULT_MAX_ITEMS
    # 与 manifest 的 min/max 对齐，防止磁盘上的旧值把上限撑到毫无意义
    return max(10, min(200, value))


def _single_in_progress() -> bool:
    value = _config("single_in_progress", True)
    return value if isinstance(value, bool) else True


# --------------------------------------------------------------------------- #
# 归一 / 渲染
# --------------------------------------------------------------------------- #


def _normalize_status(raw: object) -> str | None:
    """把任意写法（中英/大小写/空格/连字符）归一成四种状态之一；不认识返回 None。"""
    if not isinstance(raw, str):
        return None
    key = raw.strip().lower().replace("-", "_").replace(" ", "_")
    return _STATUS_ALIASES.get(key)


def _uid() -> str:
    return current_user_id.get()


def _short(text: str, limit: int = 60) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


def _counts(tasks: list[dict]) -> dict[str, int]:
    counts = {"pending": 0, "in_progress": 0, "completed": 0, "blocked": 0}
    for task in tasks:
        status = str(task.get("status") or "pending")
        if status in counts:
            counts[status] += 1
    return counts


def _format_tasks(tasks: list[dict]) -> str:
    """统一清单格式（``todo_write`` 与 ``todo_read`` 共用，避免两边不一致）。"""
    if not tasks:
        return "📋 暂无任务"
    counts = _counts(tasks)
    header = (
        f"📋 共 {len(tasks)} 项（进行中 {counts['in_progress']} / 待办 {counts['pending']} / "
        f"受阻 {counts['blocked']} / 已完成 {counts['completed']}）"
    )
    lines = []
    for task in tasks:
        status = str(task.get("status") or "pending")
        icon = _STATUS_ICON.get(status, "📌")
        phase = str(task.get("phase") or "")
        suffix = f" ⟨{phase}⟩" if phase else ""
        line = (f"  {icon} #{task.get('id')} [{task.get('priority') or _DEFAULT_PRIORITY}] "
                f"{_short(str(task.get('content') or ''))}{suffix}")
        reason = str(task.get("blocked_reason") or "")
        if status == "blocked" and reason:
            line += f" —— 受阻：{_short(reason, 40)}"
        lines.append(line)
    return header + "\n" + "\n".join(lines)


# --------------------------------------------------------------------------- #
# todo_write
# --------------------------------------------------------------------------- #


def _normalize_items(todos: list) -> tuple[list[dict] | None, str]:
    """校验并归一每条待办；返回 ``(items, "")`` 或 ``(None, 失败原因)``。"""
    default_priority = _default_priority()
    normalized: list[dict] = []
    for index, item in enumerate(todos, 1):
        if not isinstance(item, dict):
            return None, f"（第 {index} 项不是对象，应为 {{'content': …, 'status': …}}）"
        content = item.get("content")
        if not isinstance(content, str) or not content.strip():
            return None, f"（第 {index} 项缺少非空 content）"
        content = content.strip()
        if len(content) > _MAX_CONTENT_CHARS:
            return None, (f"（第 {index} 项 content 过长（{len(content)} 字），"
                          f"上限 {_MAX_CONTENT_CHARS} 字）")

        blocked_reason = item.get("blocked_reason")
        blocked_reason = blocked_reason.strip() if isinstance(blocked_reason, str) else ""
        raw_status = item.get("status")
        if raw_status is None or (isinstance(raw_status, str) and not raw_status.strip()):
            # 未显式给状态：有受阻原因就自动 blocked，否则 pending
            status = "blocked" if blocked_reason else "pending"
        else:
            status = _normalize_status(raw_status)
            if status is None:
                return None, (f"（第 {index} 项状态不支持: {raw_status}，"
                              f"可选 {_STATUS_HINT}，也接受「待处理/进行中/已完成/受阻」）")

        raw_priority = item.get("priority")
        priority = raw_priority.strip().upper() if isinstance(raw_priority, str) else ""
        if priority not in _VALID_PRIORITIES:
            priority = default_priority

        phase = item.get("phase")
        progress = item.get("progress")
        normalized.append({
            "content": content,
            "status": status,
            "priority": priority,
            "phase": phase.strip() if isinstance(phase, str) else "",
            "progress": progress.strip() if isinstance(progress, str) else "",
            "blocked_reason": blocked_reason,
        })
    return normalized, ""


async def todo_write(todos: list[dict] | None = None) -> str:
    """整体写入待办清单（原子替换本次清单；同一次调用内最多 1 项进行中）。"""
    if not isinstance(todos, list):
        return tool_failure("（todos 必须是数组，每项形如 {'content': …, 'status': …}）")
    limit = _max_items()
    if len(todos) > limit:
        return tool_failure(f"（待办条数 {len(todos)} 超过上限 {limit}，请先拆分或收束）")

    items, err = _normalize_items(todos)
    if items is None:
        return tool_failure(err)

    running = [item for item in items if item["status"] == "in_progress"]
    if _single_in_progress() and len(running) > 1:
        return tool_failure("（同一时刻最多只能有 1 项 in_progress 任务，请先收束其余进行中项）")

    # 真相源是 ops_repo（bot.db 的 tasks 表）；preserve_agent=True 保护
    # turn_effects 建的 [Agent任务]（phase="agent"）行。
    latest = userdb.db.replace_tasks(_uid(), items, preserve_agent=True)
    action = "已清空待办清单" if not items else f"已写入 {len(items)} 项待办"
    return f"✅ {action}\n{_format_tasks(latest)}"


# --------------------------------------------------------------------------- #
# todo_read
# --------------------------------------------------------------------------- #


async def todo_read(status: str = "", phase: str = "") -> str:
    """只读查询待办清单（可按状态与阶段过滤；不传=全部）。"""
    actual: str | None = None
    if isinstance(status, str) and status.strip():
        actual = _normalize_status(status)
        # 模型常把整句自然语言塞进 status（如「帮我看看待办」）——那种输入按
        # 「不过滤」处理，比拿一个非法值去 SQL 里查成空清单更有用。
    tasks = userdb.db.list_tasks(_uid(), actual)
    phase_filter = phase.strip() if isinstance(phase, str) else ""
    if phase_filter:
        tasks = [task for task in tasks if str(task.get("phase") or "") == phase_filter]
    body = _format_tasks(tasks)
    if not tasks and (actual or phase_filter):
        filters = []
        if actual:
            filters.append(f"状态: {actual}")
        if phase_filter:
            filters.append(f"阶段: {phase_filter}")
        return body + "（" + "，".join(filters) + "）"
    return body


# --------------------------------------------------------------------------- #
# Part 2B：管理面板的「当前待办」快照（只读）
# --------------------------------------------------------------------------- #


def _panel_current_todos() -> list[dict]:
    """面板数据源：当前用户的待办清单快照（走 ``todo_read`` 的同一条查询）。

    刻意**复用** ``userdb.db.list_tasks(_uid(), None)`` 而不是另写一条 SQL：清单的
    真相源只有一处，面板与工具读同一份数据才能保证「面板上看到的」和「模型查到的」
    永远一致。映射成通用 ``list`` 面板的形状：title=任务内容、subtitle=中文状态、
    meta=优先级。
    """
    tasks = userdb.db.list_tasks(_uid(), None)
    return [
        {
            "title": str(task.get("content") or ""),
            "subtitle": _STATUS_LABEL.get(str(task.get("status") or "pending"), ""),
            "meta": str(task.get("priority") or _DEFAULT_PRIORITY),
        }
        for task in tasks
    ]


def register(ctx=None) -> None:
    """注册 TODO 插件的 2 个工具（``owner="todo"``）+ 一块只读面板。"""
    global _ctx
    _ctx = ctx

    ToolRegistry.register_func(
        name="todo_write",
        description=(
            "写入/更新待办清单：传完整 todos 数组（每项 content 必填，status 可选 "
            "pending/in_progress/completed/blocked，priority 可选 P0-P3）。"
            "本次数组即为最新全部待办（原子替换），返回落库后的完整清单与状态计数。"
            "同一时刻最多 1 项 in_progress"
        ),
        func=todo_write,
        owner="todo",
        input_schema={
            "type": "object",
            "properties": {
                "todos": {
                    "type": "array",
                    "description": "完整待办清单（本次即全部）",
                    "items": {
                        "type": "object",
                        "properties": {
                            "content": {"type": "string", "description": "任务描述（≤500 字）"},
                            "status": {"type": "string",
                                       "description": "pending / in_progress / completed / blocked"},
                            "priority": {"type": "string", "description": "P0 / P1 / P2 / P3"},
                            "phase": {"type": "string", "description": "阶段/分组标签"},
                            "blocked_reason": {"type": "string",
                                               "description": "受阻原因（未给 status 时自动置 blocked）"},
                            "progress": {"type": "string", "description": "进度说明"},
                        },
                        "required": ["content"],
                    },
                },
            },
            "required": ["todos"],
        },
        category="write",
        needs_confirm=True,
    )

    ToolRegistry.register_func(
        name="todo_read",
        description=(
            "只读查询待办清单（可按状态 pending/in_progress/completed/blocked "
            "与阶段 phase 过滤；留空=全部）"
        ),
        func=todo_read,
        owner="todo",
        input_schema={
            "type": "object",
            "properties": {
                "status": {"type": "string", "description": "状态过滤（留空=全部）"},
                "phase": {"type": "string", "description": "阶段过滤（留空=全部）"},
            },
        },
        category="read",
        needs_confirm=False,
    )

    # ---- Part 2B：管理面板里的「当前待办」卡片（只读快照） ----
    #
    # 只在真的拿到 ctx 时登记：``register()`` 无参调用（v1 兼容 / 单文件脚本）
    # 也可以正常注册工具，不该因为缺上下文就整个插件加载失败。
    # 面板只读：查看清单不需要确认，写入仍然只有 todo_write 一个入口（needs_confirm）。
    if ctx is not None:
        ctx.register_panel(
            "current", "当前待办", _panel_current_todos, kind="list",
            description="当前用户的待办清单快照", order=10,
        )
