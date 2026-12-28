# -*- coding: utf-8 -*-
"""L3 轮级编排：一轮对话的定序者。

    TurnPreProcessor → UnifiedContextAssembler → GenerationRunner → PostTurnCommitter

``backend.core.pipeline``（L4 薄入口）只负责加锁和转交，真正的顺序写在这里，
而且**只有这里**：任何「下一步是什么」的判断都别下沉到某个组件里，否则顺序会随
调用方变化（历史上正是一次次在 ``_process_locked`` 中间插分支才堆到 1562 行）。

本类只做四件事：

1. 识别临时语义（在任何可扩展钩子之前，避免插件把本轮内容另行持久化）；
2. 发布 :class:`backend.foundation.events.TurnStarted`（旁路事件，失败不影响回复）；
3. 过插件的用户消息钩子（临时轮不过，隐私边界）；
4. 依次调用四个阶段，并把结果原样返回。

阶段之间的数据只经 :class:`backend.orchestration.turn_preprocessor.TurnContext` 传递，
组件之间不互相回读对方模块属性——这样单独测任何一个阶段都不需要起整条链路。
"""
from __future__ import annotations

from ..core.current_user import current_message_id, ephemeral_turn
from ..core.log import logger
from ..core.privacy import is_ephemeral_request
from ..foundation.events import TurnStarted
from . import hooks
from .context_assembler import UnifiedContextAssembler
from ..core.fact_sources import WithdrawnContext
from .generation_runner import GenerationRunner, check_context
from .post_turn_committer import PostTurnCommitter
from .turn_preprocessor import TurnPreProcessor


class TurnOrchestrator:
    """四个阶段组件的装配者（每个实例无状态，可安全地一轮一个）。"""

    def __init__(self) -> None:
        self.preprocessor = TurnPreProcessor()
        self.assembler = UnifiedContextAssembler()
        self.runner = GenerationRunner()
        self.committer = PostTurnCommitter()

    async def process(
        self,
        user_id: str,
        text: str,
        *,
        mock: bool = False,
        merged_msg: bool = False,
        ephemeral: bool = False,
        stream_cb=None,
        image_cb=None,
        progress_cb=None,
        explain_cb=None,
    ) -> str:
        """处理一条用户消息，返回菟菚的回复（未过滤的异常原样向上抛给调用方）。"""
        # 在任何可扩展钩子之前识别临时语义，避免插件把本轮内容另行持久化。
        ephemeral = is_ephemeral_request(text, explicit=ephemeral)
        token = ephemeral_turn.set(ephemeral)
        try:
            from ..core.session_turns import previous_input

            # A regenerated answer belongs to the initial, already transformed input.
            original = None if ephemeral else previous_input(user_id)
            if original is not None:
                text = original
            elif not ephemeral:
                hooks.publish(
                    TurnStarted(user_id=user_id, turn_id="", started_at=hooks.now().isoformat())
                )

                # 只在首次输入时调用改写插件。
                try:
                    from ..plugins.context import apply_user_message

                    text = apply_user_message(text)
                except Exception:
                    logger.debug("[orchestration] 插件用户消息钩子失败（按原文继续）")

            turn = await self.preprocessor.prepare(
                user_id,
                text,
                mock=mock,
                merged_msg=merged_msg,
                ephemeral=ephemeral,
                stream_cb=stream_cb,
                image_cb=image_cb,
                progress_cb=progress_cb,
                explain_cb=explain_cb,
            )
            if turn.silent:
                # 休息门控沉默轮：用户消息已存档，不生成、不产生任何关系副作用。
                return ""

            await self.assembler.assemble(turn)
            check_context(turn)
            source_token = current_message_id.set(None if turn.ephemeral else turn.turn_id or None)
            try:
                result = await self.runner.run(turn)
            finally:
                current_message_id.reset(source_token)
            check_context(turn)
            return await self.committer.commit(turn, result)
        except WithdrawnContext:
            from ..core.session_turns import regenerating

            if regenerating():
                raise
            return "记忆刚刚发生了变化，请再发一次。"
        finally:
            ephemeral_turn.reset(token)


__all__ = ["TurnOrchestrator"]
