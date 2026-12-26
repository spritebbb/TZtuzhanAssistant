# -*- coding: utf-8 -*-
"""对话流水线：L4 薄入口，只做「同用户串行锁 + 转交编排层」。

Phase 1 Slice 1.5a 之前，本文件是 1562 行的单体 ``_process_locked``。现在一轮对话
拆进 :mod:`backend.orchestration` 的四个单职责组件：

- :class:`~backend.orchestration.turn_preprocessor.TurnPreProcessor` —— 休息门控、
  用户消息落库、称呼解析、本轮确定性副作用（``turn_effects``）；
- :class:`~backend.orchestration.context_assembler.UnifiedContextAssembler` ——
  只读上下文采集（``turn_context_gather``）+ system 注入（``turn_prompt``）+ 插件语境；
- :class:`~backend.orchestration.generation_runner.GenerationRunner` —— 模型调用、
  工具循环、输出卫生与**唯一一次**重写预算；
- :class:`~backend.orchestration.post_turn_committer.PostTurnCommitter` —— 回复落库、
  表情包/可解释性结算、后台记忆向量化、发布 ``TurnCommitted``。

本模块只剩三件事，**别再加功能进来**：

1. 同用户串行锁（``_user_locks`` / ``_user_lock`` / ``get_user_lock``）—— 接口层
   （``backend/api/sessions.py``）与截断用例直接依赖这把锁，所以它留在最薄的一层；
2. ``process`` / ``_process_locked`` 两个入口（签名与语义 100% 向后兼容）；
3. 向后兼容再导出（见下方「再导出区」）——现有用例大量
   ``patch("backend.core.pipeline.xxx")``，这些名字必须仍然是本模块的属性，
   打桩点清单与解析方式见 :mod:`backend.orchestration.hooks`。

新增能力的落点：先问「它属于哪个阶段」，再进对应组件；这里只允许出现锁与转交。
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime  # noqa: F401 —— 用例打桩点：patch("backend.core.pipeline.datetime")

from .llm import chat, chat_stream, extract_address  # noqa: F401 —— 用例打桩点
from .privacy import is_ephemeral_request
from .userdb import db  # noqa: F401 —— 用例打桩点：patch("backend.core.pipeline.db")

# ==== 再导出区（向后兼容） =====================================================
# 这些名字历史上都住在本模块，外部脚本、``backend/core/*`` 与 tests/ 里的用例按
# ``pipeline.xxx`` 引用或打桩。搬迁实现可以，名字不能在 L4 里消失。
from ..orchestration.behavior_lines import (  # noqa: F401
    _awareness_line,
    _cost_line,
    _evolution_line,
    _style_line,
)
from ..orchestration.context_assembler import _IMAGE_START_MARK  # noqa: F401
from ..orchestration.generation_runner import (  # noqa: F401
    _RESET_MARK,
    _apply_reply_plugins,
)
from ..orchestration.post_turn_committer import (  # noqa: F401
    _LM_MAX_ROWS,
    _MEMORY_INDEX_TIMEOUT,
    _extract_triples_lazy,
    _memory_tasks,
    _perceive_and_settle,
    _record_ledger,
    _spawn_memory_task,
    _vectorize_memory_async,
)
from ..orchestration.reply_postprocess import (  # noqa: F401
    _ADDRESS_BLACKLIST,
    _DUP_MIN_LEN,
    _DUP_RATIO,
    _DUP_RECENT_N,
    _STREAM_CHUNK,
    ADDRESS_RE,
    _emit_final_reply,
    _extract_reply,
    _postprocess_reply,
    _requested_internal_explanation,
    _too_similar,
    clean_address,
    strip_actions,
    trim_farewell,
)
from ..orchestration.routing_policy import (  # noqa: F401
    _mcp_tool_filter,
    _needs_search,
    _needs_strong_model,
    _needs_tool_loop,
    _skills_need_tools,
    _tool_loop_enabled,
)
from ..orchestration.turn_orchestrator import TurnOrchestrator
from ..orchestration.turn_preprocessor import (  # noqa: F401
    _IDLE_MIN_NEW,
    _IDLE_SESSION_MINUTES,
    _asked_address,
    _extract_profile,
    _extract_topic_lazy,
    _long_gap,
    _veto_life_templates,
)
from ..orchestration.weather_helper import _extract_city, _fetch_weather  # noqa: F401

# ==== 同用户串行锁 ============================================================
# pipeline 会写好感度/记忆/消息表，若两条消息并发处理会竞态（好感度计数错乱、
# 消息顺序颠倒）。按 user_id 加锁，天然串行。
_user_locks: dict[str, "asyncio.Lock"] = {}
# 锁上次使用时间：空闲超时后清理，避免长跑积累无界内存
_LOCK_IDLE_TIMEOUT = 3600.0
_lock_last_used: dict[str, float] = {}


def _user_lock(user_id: str) -> "asyncio.Lock":
    """按 user_id 取（必要时创建）串行锁，并惰性清扫长期不用的锁。"""
    now = time.monotonic()
    # 顺带清理长期不用的锁（每次取锁时惰性清扫，避免额外定时任务）
    if len(_user_locks) > 64:
        for uid in [u for u, t in _lock_last_used.items() if now - t > _LOCK_IDLE_TIMEOUT]:
            _user_locks.pop(uid, None)
            _lock_last_used.pop(uid, None)
    lock = _user_locks.get(user_id)
    if lock is None:
        lock = asyncio.Lock()
        _user_locks[user_id] = lock
    _lock_last_used[user_id] = now
    return lock


# 公开别名：``get_user_lock`` 与 ``_user_lock`` 是同一个实现。
# 注意 ``asyncio`` 必须在模块顶层导入——``get_type_hints(get_user_lock)`` 会真的
# 解析返回注解 ``"asyncio.Lock"``（tests/test_edge_regressions.py 锁住这一条）。
get_user_lock = _user_lock


# ==== 入口 ===================================================================
async def process(user_id: str, text: str, *, mock: bool = False, merged_msg: bool = False, ephemeral: bool = False, stream_cb=None, image_cb=None, progress_cb=None, explain_cb=None, draft_cb=None) -> str:
    """处理一条用户消息，返回菟菚的回复。

    merged_msg=True 表示 text 是用户连续发送的多条消息合并成的一段话，提示模型把
    这段当成对方一次性的完整表达，用一句精简的话回应整体，不逐条复读。

    stream_cb：可选的异步回调 async (chunk: str) -> None，收到 LLM 流式片段时调用
    （打字机效果）。传入时优先走流式生成；工具循环等复杂场景自动回退整句。

    image_cb：可选的异步回调 async (local_path: str) -> None，生图成功时把本地
    图片路径交给调用方（Web 端用它拼 URL 渲染）。

    progress_cb：可选的异步回调 async (event: dict) -> None，工具循环阶段进展
    （thinking/tool/tool_done）实时推送。

    ephemeral=True 表示这一轮只在当前界面暂时展示，不写会话、记忆、画像、关系
    状态或主动回访素材；仍可读取既有背景，以正常完成陪伴回复。

    explain_cb：可选的异步回调 async (snapshot: dict) -> None，返回这一轮实际
    注入的状态、行为帧、记忆与工具快照；不包含 system prompt 或模型思考链。
    """
    # 在任何可扩展钩子之前识别临时语义，避免插件把本轮内容另行持久化。
    ephemeral = is_ephemeral_request(text, explicit=ephemeral)
    async with _user_lock(user_id):
        return await _process_locked(
            user_id, text, mock=mock, merged_msg=merged_msg, ephemeral=ephemeral,
            stream_cb=stream_cb, image_cb=image_cb, progress_cb=progress_cb,
            explain_cb=explain_cb,
            draft_cb=draft_cb,
        )


async def _process_locked(user_id: str, text: str, *, mock: bool = False, merged_msg: bool = False, ephemeral: bool = False, stream_cb=None, image_cb=None, progress_cb=None, explain_cb=None, draft_cb=None) -> str:
    """持锁执行一轮：定序、注入与落库全部交给 :class:`TurnOrchestrator`。

    每个实例无状态（阶段组件也不持有跨轮状态），所以按轮构造是安全且廉价的；
    这样 ``patch("backend.core.pipeline.xxx")`` 的打桩值总在调用点被重新解析。
    """
    return await TurnOrchestrator().process(
        user_id, text, mock=mock, merged_msg=merged_msg, ephemeral=ephemeral,
        stream_cb=stream_cb, image_cb=image_cb, progress_cb=progress_cb,
        explain_cb=explain_cb, draft_cb=draft_cb,
    )
