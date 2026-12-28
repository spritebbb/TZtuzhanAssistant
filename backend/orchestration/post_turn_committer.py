# -*- coding: utf-8 -*-
"""L3 轮后提交：回复落库 + 表情包/可解释性结算 + 后台记忆向量化 + ``TurnCommitted``。

从 ``backend.core.pipeline`` 抽出（Phase 1 Slice 1.5a）。这一段是「回复已经定稿之后」
的全部动作，形状上有两条硬约束：

1. **先交付、后算账**：任何可能慢或会失败的动作（Chroma 向量索引、表情包生成、
   可解释性快照）都不能挡住回复返回。同步部分只做本地毫秒级 SQLite 写入，
   耗时的丢 ``_spawn_memory_task`` 后台执行并持有强引用（可查可弃）。
2. **临时轮零落盘**：``ephemeral`` 轮在可解释性快照之后直接返回，不写任何表。

后台任务登记表 ``_memory_tasks`` 留在本模块（``reset.py`` 通过
``backend.core.pipeline._memory_tasks`` 引用同一份 set），派发器
:func:`_spawn_memory_task` 则经 :meth:`PostTurnCommitter.spawn_memory_task` 解析
——用例用 ``patch("backend.core.pipeline._spawn_memory_task")`` 换掉它来收尾协程，
import 期绑定会让 patch 失效。

局势档案（situation）没有轮后结算动作：它是 ``gather_situation`` 的只读快照、
由 :mod:`backend.orchestration.context_assembler` 注入，增量更新走
``turn_effects`` 的后台调度。真出现「轮后要写局势」的需求时，落在这里。
"""
from __future__ import annotations

import asyncio
from datetime import date
from typing import TYPE_CHECKING, Any

from ..core import affection
from ..core.effect_ledger import EffectLedger
from ..core.log import logger
from ..foundation.events import TurnCommitted
from ..plugins import context as plugin_context
from . import hooks

if TYPE_CHECKING:  # 仅类型用；运行期不存在 committer → preprocessor 的反向依赖
    from .turn_preprocessor import TurnContext

# 长期记忆表每用户上限：超过后删除最旧记录（对长期记忆做容量约束，
# 避免"用户说/菟菚说"双写导致表与向量库无限增长）
_LM_MAX_ROWS = 800

# 记忆向量化等后台任务：强引用句柄集合（可查可弃），避免任务被 GC 静默丢弃
_memory_tasks: set = set()  # asyncio.Task
# 单次记忆向量化/清理的超时（秒）：超时只停止等待，to_thread 线程无法强杀，
# 但绝不阻塞回复返回
_MEMORY_INDEX_TIMEOUT = 90


def _spawn_memory_task(coro) -> None:
    """创建后台记忆任务并持有强引用。"""
    task = asyncio.ensure_future(coro)
    _memory_tasks.add(task)

    def _consume_exc(done):
        _memory_tasks.discard(done)
        # P3-13：不取异常会在 GC 时才以 "never retrieved" 浮现，取消/入账类
        # 副作用静默丢失且无台账
        if not done.cancelled() and done.exception() is not None:
            logger.warning("[orchestration] 后台记忆任务异常：{}", done.exception())

    task.add_done_callback(_consume_exc)


async def _perceive_and_settle(user_id: str, text: str, *, mock: bool = False) -> None:
    """后台：LLM 语义感知 + 好感度/情绪演化 + 降级时的关键词兜底。

    性能说明：perceive 是一次真实的 LLM 调用（本地感知小模型/独立端点），在部分
    服务商上首 token 可能高达 10s+。它只影响「这句话让菟菚的好感/情绪涨落多少」，
    与回复正文无关，因此整体丢到后台执行，让主流程可以立刻开始组 prompt 去生成
    回复 —— 消除「每条消息首字前死等一次感知 LLM」的瓶颈。
    """
    try:
        from ..core.perception import perceive
        from ..core.persona_profiles import persona_name_for_user_id
        from ..core.state import apply_impulse

        persona_name = persona_name_for_user_id(user_id)

        perc = await perceive(text, mock=mock, persona_name=persona_name)

        # 语义成功 = 拿到结果且未降级
        semantic_ok = perc is not None and not perc.get("degraded", False)

        # 语义感知驱动状态演化（该条消息的情绪/好感影响）
        if perc:
            apply_impulse(
                user_id,
                emotion_delta=perc.get("emotion_delta", 0),
                affection_delta=perc.get("affection_delta", 0),
                affection_reason="语义感知",
                emotional_hit=perc.get("emotional_hit") or None,
                emotional_weight=perc.get("hit_weight", 0.0),
                text=text,
            )
        # else perc 恒非 None（失败内部已降级返回 dict）

        # 降级/失败时才启用关键词兜底（避免「语义 delta + 关键词」双重计分）
        if not semantic_ok:
            affection.apply_abuse_penalty(user_id, text)
            if affection.check_care(text):
                affection.try_daily_bonus(user_id, "care", affection.CARE_BONUS, f"关心{persona_name}")
            if affection.check_apology(text):
                affection.try_daily_bonus(user_id, "apology", affection.APOLOGY_BONUS, "真诚道歉")
                # 哄好玩法：真诚道歉同时修复负面情绪（anger/hurt/anxiety 各 −0.2）。
                # cause_id 用本地日期 → 天然每日一次（apply_repair 同源终身一次）。
                try:
                    from ..core.emotion_state import apply_repair

                    apply_repair(user_id, cause_type="apology", cause_id=date.today().isoformat())
                except Exception:
                    logger.exception("[orchestration] 道歉情绪修复失败（不影响好感加成）")
            if affection.check_sharing(text):
                affection.try_daily_bonus(user_id, "sharing", affection.SHARING_BONUS, "分享心事/秘密")
            if affection.check_compliment(text):
                affection.try_daily_bonus(user_id, "compliment", affection.COMPLIMENT_BONUS, f"夸{persona_name}")
    except Exception:
        logger.exception("[orchestration] 后台拟人状态感知失败（不影响回复）")


async def _vectorize_memory_async(
    user_id: str, text: str, reply: str,
    lm1_id: int, lm2_id: int, removed_ids: list[int],
) -> None:
    """后台：给两条新长期记忆建 Chroma 向量索引，并清理超限旧向量。

    副作用说明（配合超时/失败日志，保证"哪些已完成、哪些未完成"可查）：
    - SQLite（assistant 消息 + 长期记忆）已在此函数调用前同步落库；
    - 本函数只负责 Chroma 侧；超时/失败不会影响已返回的回复与已落库记忆，
      语义检索会退化为 TF-IDF（SQLite 仍在）。
    """
    try:
        from ..core.persona_profiles import persona_name_for_user_id
        from ..core.vector_store import index as vec_index

        persona_name = persona_name_for_user_id(user_id)

        # 两条并行索引（不串行等待）；embedding 走线程池，不阻塞事件循环
        await asyncio.wait_for(
            asyncio.gather(
                asyncio.to_thread(vec_index, user_id, lm1_id, f"用户说：{text}", "lm"),
                asyncio.to_thread(vec_index, user_id, lm2_id, f"{persona_name}说：{reply}", "lm"),
            ),
            timeout=_MEMORY_INDEX_TIMEOUT,
        )
    except asyncio.TimeoutError:
        logger.warning(
            "[orchestration] 记忆向量化超时（{}s）：SQLite 已落库，但 {} 的两条新记忆"
            "未完成 Chroma 索引（后台线程仍在运行，无法强杀）",
            _MEMORY_INDEX_TIMEOUT, user_id,
        )
    except Exception:
        logger.exception(
            "[orchestration] 记忆向量化失败（已落库记忆不受影响，语义检索退化为 TF-IDF）：{}",
            user_id,
        )

    if removed_ids:
        try:
            from ..core.vector_store import delete as vec_delete

            await asyncio.wait_for(
                asyncio.gather(
                    *[
                        asyncio.to_thread(vec_delete, user_id, "lm", rid)
                        for rid in removed_ids
                    ]
                ),
                timeout=_MEMORY_INDEX_TIMEOUT,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "[orchestration] 旧向量清理超时（{}s）：{} 的 {} 条超限记录未完成删除",
                _MEMORY_INDEX_TIMEOUT, user_id, len(removed_ids),
            )
        except Exception:
            logger.exception("[orchestration] 旧向量清理失败：{}", user_id)


def _record_ledger(ledger: EffectLedger) -> None:
    """把本轮台账写进进程级统计（只记名称与错误类型，不记用户内容）。"""
    if not ledger.failed:
        return
    logger.debug("[orchestration] 本轮旁路失败 {} 项：{}", len(ledger.failures), ledger.applied)


class PostTurnCommitter:
    """回复定稿之后的全部结算动作（同步落库 + 后台派发 + 事件发布）。"""

    # ---- 后台任务派发（尊重 pipeline 上的打桩） ----
    def spawn_memory_task(self, coro) -> None:
        """后台派发入口：优先用 ``backend.core.pipeline._spawn_memory_task``。"""
        hooks.resolve("_spawn_memory_task", _spawn_memory_task)(coro)

    async def commit(self, turn: "TurnContext", result: Any) -> str:
        """提交一轮：表情包 → 可解释性 → 落库 → 后台记忆 → ``TurnCommitted``。

        ``result`` 是 :class:`backend.orchestration.generation_runner.GenerationResult`；
        只有定稿正文（``turn.reply``）会进入持久化，被拒的候选一律不落库、不出日志。
        """
        db = hooks.db()
        user_id = turn.user_id
        text = turn.text
        reply = turn.reply
        ephemeral = turn.ephemeral
        mock = turn.mock

        # 5.10) 自制表情包：只在明显情绪场景下低频触发，优先复用收藏。
        # 用户明确要求画图时已有 drawn_image_path，不再叠第二张图片。
        if (
            not ephemeral
            and not mock
            and turn.image_cb is not None
            and turn.drawn_image_path is None
        ):
            try:
                from ..core.stickers import maybe_attach_sticker

                mood_value, _ = db.get_mood(user_id)
                turn.sticker_path = await maybe_attach_sticker(
                    user_id,
                    text,
                    reply,
                    stage=turn.stage,
                    mood=mood_value,
                    image_cb=turn.image_cb,
                )
            except Exception:
                logger.exception("[orchestration] 表情包附带失败（不影响回复）")

        # 5.10.1) C4 解锁落账：回复已定稿，把「她说出口的话」摘要存进收集页
        if not ephemeral and turn.pending_unlock is not None:
            try:
                from ..core import unlock as _unlock_mod

                _unlock_mod.mark_delivered(user_id, turn.pending_unlock["key"], reply[:300])
            except Exception:
                logger.exception("[orchestration] 解锁落账失败（不影响回复）")

        # 5.11) 可解释性快照：只公开可验证的状态/行为/记忆来源，不公开隐藏思考。
        if turn.explain_cb is not None and turn.reply_state is not None and turn.reply_frame is not None:
            await self._settle_explainability(turn)

        # 6) 临时对话只把回复交给当前客户端，任何会话/记忆/关系状态都不落盘。
        if ephemeral:
            return reply

        return await self._persist_and_settle(turn)

    # ---- 可解释性快照 ----
    async def _settle_explainability(self, turn: "TurnContext") -> None:
        """组装并推送本轮「凭什么这么回」的快照（失败不影响回复）。"""
        user_id = turn.user_id
        gathered = turn.gathered
        remembered = gathered["remembered"]
        facts = gathered["facts"]
        fact_id_map = gathered["fact_id_map"]
        kb_hits = gathered["kb_hits"]
        event_recall_result = gathered["event_recall_result"]
        search_hits = gathered["search_hits"]
        context_selection = gathered["context_selection"]
        try:
            from ..core.explainability import build_reply_explanation

            memory_rows: list[tuple] = []
            memory_rows.extend(("相关对话", value) for value in remembered[:2])
            fact_ids_used: list[int] = []
            for value in facts[:2]:
                fact_id = fact_id_map.get(str(value).strip())
                memory_rows.append(("长期事实", value, fact_id))
                if fact_id:
                    fact_ids_used.append(fact_id)
            memory_rows.extend(
                ("知识库", f"《{h['filename']}》相关段落" if h.get("filename") else "相关段落")
                for h in kb_hits[:2]
            )
            if turn.pending_unlock is not None:
                memory_rows.append(("解锁时刻", f"她说出了心里话：{turn.pending_unlock['title']}"))
            memory_rows.extend(
                ("事件来源", source) for source in event_recall_result.get("sources", [])[:2]
            )
            if turn.reply_season:
                memory_rows.append(
                    ("关系季节", f"{turn.reply_season['label']}（{turn.reply_season['reason']}）")
                )
            snapshot = build_reply_explanation(
                turn.reply_state,
                turn.reply_frame,
                memory_rows=memory_rows,
                search_used=bool(search_hits),
                media=(
                    "generated_image"
                    if turn.drawn_image_path
                    else "sticker" if turn.sticker_path else "none"
                ),
                contexts=(
                    context_selection.explain() if context_selection is not None else ()
                ),
                fact_ids=fact_ids_used,
                user_id=user_id,
            )
            await turn.explain_cb(snapshot)
        except Exception:
            logger.exception("[orchestration] 回复解释快照失败（不影响回复）")

    # ---- 落库 + 后台记忆 + 事件 ----
    async def _persist_and_settle(self, turn: "TurnContext") -> str:
        """普通对话的持久化段（user 消息已在轮前落库，这里只补助手侧）。"""
        db = hooks.db()
        user_id = turn.user_id
        text = turn.text
        reply = turn.reply
        mock = turn.mock
        gathered = turn.gathered
        context_selection = gathered["context_selection"]
        ledger = turn.ledger

        from ..core import fact_sources
        from ..storage.db_gateway import gateway

        with gateway.transaction() as conn:
            stamp = fact_sources.epoch(user_id)
            if getattr(turn, "memory_epoch", None) is not None and turn.memory_epoch != stamp:
                raise fact_sources.WithdrawnContext
            first_acceptance = True
            retired = set()
            if getattr(turn, "session_key", None):
                from ..core.session_turns import accept, replace_answer, replacing

                if replacing() and not reply.strip():
                    raise fact_sources.WithdrawnContext
                retired = replace_answer(conn, user_id, turn.turn_id)
                first_acceptance = accept(conn, user_id, turn.session_key, turn.turn_id)
                stamp = fact_sources.epoch(user_id)
            answer_id = db.add_message(user_id, "assistant", reply)
            lm1_id = db.add_long_memory(user_id, f"用户说：{text}")
            lm2_id = db.add_long_memory(user_id, f"{turn.persona_name}说：{reply}")
            mid = turn.turn_id if type(turn.turn_id) is int and turn.turn_id > 0 else None
            fact_sources.link(conn, user_id, "turn", mid, [answer_id, lm1_id, lm2_id])
        if retired:
            fact_sources.purge_vectors(user_id, retired)
        if not first_acceptance:
            if not mock:
                self.spawn_memory_task(
                    _vectorize_memory_async(user_id, text, reply, lm1_id, lm2_id, [])
                )
            return reply
        # P1-02 语境生命周期：回复成功提交后才刷新 sticky/cooldown（幂等，同一轮
        # 不多扣；只续本轮话题真正命中的条目）。注册表关闭时 selection 为 None。
        if context_selection is not None and context_selection.fresh_entry_keys:
            try:
                from ..core.context_registry import commit_context_turn

                commit_context_turn(user_id, turn.turn_id, context_selection.fresh_entry_keys)
            except Exception:
                logger.exception("[orchestration] 语境生命周期提交失败（不影响回复）")
        db.set_first_chat_done(user_id)

        # 6.1) 容量上限：超过 _LM_MAX_ROWS 时清理最旧 SQLite 记录（本地毫秒级）。
        # 对应 Chroma 旧向量的删除放到 6.1.1 的后台任务里，不阻塞回复。
        removed_lm: list[int] = []
        try:
            removed_lm = db.prune_long_memory(user_id, keep=_LM_MAX_ROWS)
        except Exception:
            logger.exception("[orchestration] 长期记忆容量清理失败（忽略）")

        # 6.1.1) Chroma 向量索引 + 旧向量删除 → 后台 fire-and-forget：
        # 回复先返回，embedding 下载/编码不再阻塞 done 帧与下一轮；任务带独立
        # 超时与失败日志，句柄存于 _memory_tasks（P1/P4/P7：首轮不卡 300s、
        # 每轮不叠加不可预测延迟、副作用发生情况可查）
        if not mock:
            try:
                self.spawn_memory_task(
                    _vectorize_memory_async(user_id, text, reply, lm1_id, lm2_id, removed_lm)
                )
            except Exception:
                logger.exception("[orchestration] 记忆后台任务启动失败")

            # 6.1.2) 单轮实时事实写入（Slice M-2）：用户这轮说出的称呼/喜好/禁忌等
            # 当场落库并顶掉矛盾的旧事实。确定性门控在函数内（纯闲聊一轮 LLM 都不发），
            # 与向量化并列 fire-and-forget，同样受 _memory_tasks 生命周期管理。
            try:
                from ..core.memory.realtime_facts import capture_realtime_facts

                self.spawn_memory_task(capture_realtime_facts(
                    user_id, text, mock=mock, message_id=mid, expected_epoch=stamp
                ))
            except Exception:
                logger.exception("[orchestration] 实时事实后台任务启动失败")

        # 6.2) 记忆引擎钩子已在 Slice M-1 删除：它自 Phase 0 Slice 0.3 起就是空
        # 实现（Mem0 通道已删），唯一的真实记忆写入是上面 6.1/6.1.1 的 SQLite
        # 落库 + Chroma 向量索引，不再保留这条「谁在写记忆」的假入口。

        # 本轮吞掉的旁路错误计数（进程级，供 /api/meta 观测）；不暴露用户内容。
        ledger.run("本轮台账记账", _record_ledger, ledger)
        # P3：把 turn_effects 台账的失败项并入本轮 ledger——复用 fail() 的
        # 进程级计数与日志节流，轮级 summary 覆盖全部旁路副作用。
        effects_ledger = turn.effects_ledger
        if effects_ledger is not None:
            try:
                for _f in getattr(effects_ledger, "failures", []) or []:
                    ledger.fail(f"turn_effects:{_f.name}", RuntimeError(_f.message))
            except Exception:
                pass

        # 本轮成功提交：事件是旁路，订阅方异常不影响已返回的回复。
        committed_at = hooks.now().isoformat()
        hooks.publish(
            TurnCommitted(user_id=user_id, turn_id=str(turn.turn_id or ""), committed_at=committed_at)
        )

        # 6.3) 插件 after_turn 插槽（v4）：一轮真的落库之后才派发，且**没有插件关心时
        # 一次都不派发**——多派一个空任务会让「每轮派发了几个后台任务」这件事失真，
        # 也让既有用例的调用计数断言无谓地变红。
        #
        # 走 spawn_memory_task 而不是 await：钩子属于「场面话已经说完」之后的旁路动作，
        # 慢钩子（本地小模型/落盘/推送）不该挡住回复返回。临时轮在 commit() 里已经
        # 提前 return，走不到这里，因此不会给插件发一条「不存在的对话」。
        if plugin_context.has_after_turn_hooks():
            try:
                summary = plugin_context.TurnSummary(
                    user_id=user_id,
                    turn_id=str(turn.turn_id or ""),
                    text=text,
                    reply=reply,
                    persona_name=turn.persona_name,
                    committed_at=committed_at,
                    mock=bool(mock),
                )
                self.spawn_memory_task(plugin_context.run_after_turn_hooks(summary))
            except Exception:
                logger.exception("[orchestration] after_turn 后台任务启动失败")
        return reply


__all__ = [
    "PostTurnCommitter",
    "_LM_MAX_ROWS",
    "_MEMORY_INDEX_TIMEOUT",
    "_memory_tasks",
    "_spawn_memory_task",
    "_perceive_and_settle",
    "_vectorize_memory_async",
    "_record_ledger",
]
