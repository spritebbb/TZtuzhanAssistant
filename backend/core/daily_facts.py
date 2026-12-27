"""每日事实提炼：把值得记住的对话内容写进 facts 表（带去重与冲突处理）。

从 core/daily.py 抽出。两种调用模式：
- day 非空：提炼该日全部对话（每日模式），游标用 max(rows[-1].id, last_id) 防回退；
- day 为空：提炼 last_fact_msg_id 之后的新消息（惰性模式），不足 8 条直接跳过。

提炼与游标约定：
1. JSON 解析失败会被当成"合法空结果"并推进游标（parse 返回 {} → facts 为空 → 仍执行 set_last_fact_msg_id）。
2. 只有每日模式有 max 防回退；增量模式的 done 直接取 rows[-1].id，并发时理论上可能回退。
3. 优先保存有效的用户消息编号；只有无法归因的旧格式才记录输入窗口。
4. 每日模式 done 里的 "if rows else last_id" 是冗余分支（上方已排除空 rows），保留不动。
5. observe_fact 不在内层 try 内，它抛异常会导致游标不提交（已入库但下次重放）；
   向量索引失败被吞掉，不影响游标推进。
6. 特殊日子复盘在游标提交之后执行，失败不回滚已提交的游标。

chat 与 parse 通过参数注入：daily.py 转发时传入自己命名空间下的 chat 与 _parse_json，
保住 patch("backend.core.daily.chat") 与 patch("backend.core.daily._parse_json") 的语义。
"""
import json
from datetime import date, datetime, timedelta

from .llm import chat as _default_chat
from .llm_json import parse_llm_json
from .log import logger
from .userdb import db, list_facts

FACT_PROMPT = """你是记忆提取员。根据下面的对话，提取两样东西，只输出一个 JSON：
每条 facts 还应提供 source_message_ids（直接支持该事实的 user 消息编号数组，禁止引用 assistant 或编造编号）。如果是在再次提到已有事实，提供 existing_fact_id，且 content 必须逐字使用该已有事实的内容；不要为重复提及另建事实。重要性不由模型打分。
1) facts：值得记住的关于用户的事实——喜好、习惯、工作/生活状态、约定承诺、关系进展、重要经历、家人朋友等。**不要**把毫无后续价值的一次性话题记进去（比如"今天吃了饺子"，除非它反映长期习惯）。每条包含：content（以「用户」开头的一句短话）、confidence（0-1）、conflicts_with_fact_id（与已有事实明确矛盾时填其编号，否则为 null）、retention_days（保留天数）。明确长期稳定的身份/偏好/习惯/重要经历填 null；带“最近/当前/临时/这周/正在”等时效的状态填 7-180 的整数，期限越明确越贴近实际。用户明确说出的事实可为 0.9，依据间接或存在推断时不得高于 0.7。最多 5 条。不得自行覆盖或删除冲突事实。
2) style：对「用户说话风格」的简要描述（1-2 句），包括：句子长短、是否爱用语气词/表情、常用口头禅、语气是直接还是委婉、爱不爱开玩笑等。

输出格式（不要任何其他内容）：
{"facts": [{"content":"用户喜欢下雨天","source_message_ids":[2],"confidence":0.9,"conflicts_with_fact_id":null,"retention_days":null}, {"content":"用户最近在准备考试","source_message_ids":[7],"confidence":0.9,"conflicts_with_fact_id":12,"retention_days":30}], "style": "对方说话简短直接，常用'啊'和'哈'，喜欢发短句和表情。"}
没有值得记的事实就输出 {"facts": [], "style": "..."}
"""


async def extract_facts(
    user_id: str, day: date | None = None, *, chat_fn=None, parse_fn=None
) -> None:
    """把值得记住的事实提炼进 facts 表（带去重）。

    day 非空：提炼该日全部对话（每日模式）；
    day 为空：提炼 last_fact_msg_id 之后的新消息（惰性模式，消息太少会跳过）。
    """
    chat = _default_chat if chat_fn is None else chat_fn
    parse = parse_llm_json if parse_fn is None else parse_fn

    from ..storage.db_gateway import gateway
    from .fact_sources import epoch, evidence, needs_evidence

    start = epoch(user_id)
    last_id = db.get_last_fact_msg_id(user_id)

    if day is not None:
        rows = db.messages_between(user_id, day, day)
        if not rows:
            return
        transcript = "\n".join(f"[{r['id']}] {r['role']}: {r['content']}" for r in rows[-60:])
        # 用该日最后一条消息的 id 推进游标，避免吞掉今天的新消息。
        # 注意：不能回退游标——若上次惰性提炼已推进到更大 id，本次取 max。
        done = max(rows[-1]["id"], last_id) if rows else last_id
    else:
        rows = db.messages_after(user_id, last_id, 60)
        if len(rows) < 8:  # 太少不值得提炼，省一次调用
            return
        transcript = "\n".join(f"[{r['id']}] {r['role']}: {r['content']}" for r in rows)
        done = rows[-1]["id"]

    try:
        from .persona_profiles import persona_name_for_user_id

        persona_name = persona_name_for_user_id(user_id)
        existing = list_facts(user_id, 100)
        active_fact_ids = {
            int(fact["id"])
            for fact in existing
            if fact["status"] == "active" and fact["surface_policy"] != "never_surface"
        }
        existing_text = "\n".join(
            f"{fact['id']}. {fact['content']}"
            for fact in existing
            if int(fact["id"]) in active_fact_ids
        ) or "（暂无）"
        resp = await chat(
            [
                {"role": "system", "content": FACT_PROMPT.replace("菟菚", persona_name)},
                {
                    "role": "user",
                    "content": f"已有事实（仅用于判断冲突）：\n{existing_text}\n\n对话记录：\n{transcript}",
                },
            ],
            temperature=0.3,
            max_tokens=400,
            task="extract",
            thinking=False,  # 小预算：思考段会吃光 max_tokens 致正文空
        )
        data = parse(resp)
    except Exception:
        # 失败不推进游标（与 profile 策略一致）：这批消息下次仍会重试，
        # 避免 LLM 临时故障导致事实永久丢失。后台任务按 key 去重，不会打爆。
        logger.warning("[事实提炼] {} 的事实提炼失败，游标保留待重试", user_id)
        return

    if isinstance(data, dict):
        facts = data.get("facts") or []
        style = (data.get("style") or "").strip()
    else:
        facts = data if isinstance(data, list) else []
        style = ""
    if isinstance(facts, list):
        require_source = needs_evidence(user_id, rows[-60:]) if facts else False
        for f in facts:
            evidence_ids = []
            if isinstance(f, dict):
                content = str(f.get("content") or "").strip()[:100]
                evidence_ids = evidence(content, rows[-60:], f.get("source_message_ids"))
                existing_id = f.get("existing_fact_id")
                if type(existing_id) is int and existing_id in active_fact_ids:
                    matching = next((old for old in existing
                                     if int(old["id"]) == existing_id and old["content"] == content), None)
                    if matching is not None:
                        from .memory_salience import observe_fact
                        with gateway.transaction():
                            if epoch(user_id) != start:
                                return
                            observe_fact(user_id, existing_id, evidence_ids)
                        continue
                try:
                    confidence = float(f.get("confidence", 0.7))
                except (TypeError, ValueError):
                    confidence = 0.7
                try:
                    conflict_id = int(f["conflicts_with_fact_id"]) if f.get("conflicts_with_fact_id") is not None else None
                except (TypeError, ValueError):
                    conflict_id = None
                try:
                    retention_days = int(f["retention_days"]) if f.get("retention_days") is not None else None
                except (TypeError, ValueError):
                    retention_days = None
                if retention_days is not None and not 1 <= retention_days <= 365:
                    retention_days = None
                if conflict_id not in active_fact_ids:
                    conflict_id = None
            else:  # 兼容旧模型/旧测试仍返回字符串数组
                content = str(f).strip()[:100]
                evidence_ids = evidence(content, rows[-60:])
                confidence = 0.7
                conflict_id = None
                retention_days = None
            if require_source and not evidence_ids:
                continue
            expires_at = (
                (datetime.now() + timedelta(days=retention_days)).isoformat(timespec="seconds")
                if retention_days is not None else None
            )
            # 旧模型没有精确来源时仅保留可审计的实际输入窗口，不把整窗当作策略证据。
            sources = evidence_ids or [int(r["id"]) for r in rows[-60:]]
            source_ids = json.dumps(sources, separators=(",", ":"))
            with gateway.transaction():
                if epoch(user_id) != start:
                    return
                fid = db.add_fact(
                    user_id,
                    content,
                    source_type="conversation_inference",
                    source_message_ids=source_ids,
                    confidence=confidence,
                    expires_at=expires_at,
                    conflicts_with_fact_id=conflict_id,
                )
            # 给新事实建稠密向量索引（失败静默）
            if fid is not None and conflict_id is None:
                from .memory_salience import observe_fact
                observe_fact(user_id, fid, evidence_ids, new_fact=True)
                try:
                    import asyncio as _asyncio
                    from .vector_store import index as vec_index

                    await _asyncio.to_thread(vec_index, user_id, fid, content, "facts")
                except Exception:
                    pass
    with gateway.transaction():
        if epoch(user_id) != start:
            return
        if style:
            db.set_style(user_id, style[:200])
        db.set_last_fact_msg_id(user_id, done)

    # 复盘识别特殊日子（每天兜底：从这段对话里补录用户明确说过的日子）
    try:
        from .memory.date_memory import extract_from_transcript

        await extract_from_transcript(user_id, transcript, source_rows=rows[-60:], expected_epoch=start)
    except Exception:
        logger.exception("[日子记忆] {} 复盘识别失败", user_id)
