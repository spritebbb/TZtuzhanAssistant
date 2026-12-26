# -*- coding: utf-8 -*-
"""L3 编排层：把一轮对话拆成四个单职责组件，由 L4 薄入口 ``core.pipeline`` 装配。

    轮前       上下文        生成          提交
    TurnPreProcessor → UnifiedContextAssembler → GenerationRunner → PostTurnCommitter

分层约定（硬性）：

- 依赖方向只有一条：``backend.orchestration`` → ``backend.core`` / ``backend.foundation``。
  ``backend.repositories``（L1）与 ``backend.core``（L2）**不得**反向 import 本包；
- 组件之间只经 :class:`~backend.orchestration.turn_preprocessor.TurnContext` 传状态，
  不互相回读对方模块属性（唯一例外见 ``post_turn_committer`` 模块 docstring）；
- 事件是旁路：``TurnStarted`` / ``UserMessagePersisted`` / ``TurnCommitted`` 经
  ``backend.foundation.events.event_bus`` 发布，订阅方异常由 :func:`hooks.publish` 兜住；
- 凡是被测试 monkeypatch 的 ``pipeline`` 属性（``chat`` / ``chat_stream`` / ``db`` /
  ``datetime`` / ``_spawn_memory_task`` / ``_needs_tool_loop``）都在调用点经
  :func:`hooks.resolve` 解析，见 :mod:`backend.orchestration.hooks`。
"""
from __future__ import annotations

from .behavior_lines import _awareness_line, _cost_line, _evolution_line, _style_line
from .context_assembler import UnifiedContextAssembler
from .generation_runner import GenerationResult, GenerationRunner
from .post_turn_committer import PostTurnCommitter
from .reply_postprocess import (
    _extract_reply,
    _postprocess_reply,
    _too_similar,
    clean_address,
    strip_actions,
    trim_farewell,
)
from .routing_policy import (
    _mcp_tool_filter,
    _needs_search,
    _needs_strong_model,
    _needs_tool_loop,
    _skills_need_tools,
    _tool_loop_enabled,
)
from .turn_orchestrator import TurnOrchestrator
from .turn_preprocessor import TurnContext, TurnPreProcessor
from .weather_helper import _extract_city, _fetch_weather

__all__ = [
    # 阶段组件
    "TurnPreProcessor",
    "TurnContext",
    "UnifiedContextAssembler",
    "GenerationRunner",
    "GenerationResult",
    "PostTurnCommitter",
    "TurnOrchestrator",
    # 路由
    "_needs_strong_model",
    "_needs_search",
    "_needs_tool_loop",
    "_skills_need_tools",
    "_tool_loop_enabled",
    "_mcp_tool_filter",
    # 回复后处理
    "clean_address",
    "_extract_reply",
    "strip_actions",
    "trim_farewell",
    "_too_similar",
    "_postprocess_reply",
    # 天气
    "_extract_city",
    "_fetch_weather",
    # 行为帧
    "_cost_line",
    "_awareness_line",
    "_evolution_line",
    "_style_line",
]
