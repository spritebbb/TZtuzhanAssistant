"""每日总结任务 + 长期事实提炼。

- 好感度每日判定（聊爱好/尊重/轻视 + 称呼提取）
- 长期记忆的事实提炼（facts 表，带去重）
由 affection.on_message 跨天回滚或 pipeline 惰性触发。
"""
import asyncio
from datetime import date

from . import affection
from .diary import maybe_write_research_report as _maybe_write_research_report_impl
from .diary import write_daily_diary as _write_daily_diary_impl
from .daily_extract import extract_promises as _extract_promises_impl
from .daily_extract import extract_style_map as _extract_style_map_impl
from .daily_extract import extract_terms as _extract_terms_impl
from .daily_facts import extract_facts as _extract_facts_impl
from .llm import chat
from .llm_json import parse_llm_json
from .llm_json import repair_truncated_json as _repair_truncated_json
from .log import logger
from .pipeline import clean_address
from .userdb import db

JUDGE_PROMPT = """你是「菟菚」的好感度管理员。根据以下某用户与菟菚昨天的对话记录，判断并只输出 JSON：
1) hobby：用户是否聊了自己的爱好？（是→1，否→0）
2) respect：用户是否尊重菟菚的喜好（如避开火、回应植物意象、不强迫）？（是→1，否→0）
3) dismiss：用户是否有轻视、不重视菟菚的态度？（是→1，否→0）
4) address：如果用户明确表达了想被怎么称呼，给出该称呼；否则留空字符串。
5) care：用户是否有关心菟菚的言行（如问她累不累、注意休息、担心她等）？（是→1，否→0）
6) deep_chat：昨天是否有深度/走心的对话（如倾诉心事、分享感受、坦诚交流）？（是→1，否→0）

输出格式（不要任何其他内容）：
{"hobby": 0, "respect": 0, "dismiss": 0, "address": "", "care": 0, "deep_chat": 0}
"""

def _parse_json(resp: str) -> dict:
    """兼容入口：显式传入本模块命名空间下的 _repair_truncated_json，
    保证 patch("backend.core.daily._repair_truncated_json") 仍然生效。"""
    return parse_llm_json(resp, repair=_repair_truncated_json)


async def run_daily_batch(user_id: str, day: date) -> None:
    """昨日好感度判定 + 事实提炼。执行完成才推进 last_batch_date（失败可重试）。"""
    from .fact_decay import decay_expired_facts_async
    from .userdb import kv_get as _kv_get, kv_set as _kv_set
    from .persona_profiles import persona_name_for_user_id

    persona_name = persona_name_for_user_id(user_id)

    # 必须位于 done_key 与空日早退之前：批次重复触发或当天无消息时，已到期且
    # 未固定的事实仍应收敛；清理本身幂等，失败不阻塞其余每日总结。
    try:
        await decay_expired_facts_async(user_id)
    except Exception:
        logger.exception("[每日总结] {} 的过期事实清理失败", user_id)

    # G03：到点的开放问题做一次有限度复查（JOB-1 认领，最多 2 次、间隔 24h）；
    # 无新证据不发假进展，有新证据只挂候选，表达仍走主动仲裁与共享额度。
    try:
        from .open_questions import research_due_questions

        await asyncio.to_thread(research_due_questions, user_id)
    except Exception:
        logger.exception("[每日总结] {} 的开放问题复查失败", user_id)

    # §17.2 学习候选到期收敛：30 天未确认的候选自动过期（沉默不是同意）。
    try:
        from .learning_pipeline import expire_stale

        expired = await asyncio.to_thread(expire_stale, user_id)
        if expired:
            logger.info("[每日总结] {} 的学习候选过期 {} 条", user_id, expired)
    except Exception:
        logger.exception("[每日总结] {} 的学习候选过期扫描失败", user_id)

    # 幂等防重跑：同一天只执行一次（schedule 按 key 去重，这里再兜一道）
    done_key = f"daily_batch:{day.isoformat()}"
    if _kv_get(user_id, done_key):
        db.set_batch_date(user_id, day.isoformat())
        return
    rows = db.messages_between(user_id, day, day)
    if not rows:
        db.set_batch_date(user_id, day.isoformat())
        return
    # P2-01/P2-02：对话语义关系事件的夜间提取（确定性词表、带源 message id
    # 幂等入账，ledger 唯一键防重复计分）。只记高置信的自愿披露；冒犯类
    # 不在此处扣分——必须经对话内明确确认才入账。
    try:
        from . import affection as _aff

        for row in rows:
            if row["role"] == "user" and _aff.check_sharing(str(row["content"] or "")):
                _aff.apply_relationship_event(user_id, int(row["id"]), "user_self_disclosure")
                break  # 每日批处理最多记一条披露
    except Exception:
        logger.exception("[每日总结] 语义关系事件提取失败（不影响批次）")
    transcript = "\n".join(f"{r['role']}: {r['content']}" for r in rows[-60:])
    # D10 成本闸：hard/extreme 档暂停批处理 LLM（journal 记原因，不产半成品）。
    # 不推进 last_batch_date——下月额度恢复后这些日子仍可被补跑。
    try:
        from .cost_guard import check as _cost_ok, note_batch_skipped

        if not _cost_ok("daily"):
            note_batch_skipped(user_id, day)
            return
    except Exception:
        logger.exception("[每日总结] 成本闸异常，按放行处理")
    data = {}
    llm_ok = False
    try:
        resp = await chat(
            [
                {"role": "system", "content": JUDGE_PROMPT.replace("菟菚", persona_name)},
                {"role": "user", "content": f"昨天的对话：\n{transcript}"},
            ],
            task="batch_other",
        )
        data = _parse_json(resp)
        llm_ok = True
    except Exception:
        logger.exception("[每日总结] {} 的好感度判定失败", user_id)

    if data.get("hobby"):
        db.update_affection(user_id, affection.HOBBY_BONUS, "用户聊自己的爱好")
    if data.get("respect"):
        db.update_affection(user_id, affection.RESPECT_BONUS, f"尊重{persona_name}的喜好")
    if data.get("dismiss"):
        db.update_affection(user_id, affection.DISMISS_PENALTY, "轻视/不重视")
    if data.get("care"):
        db.update_affection(user_id, affection.CARE_BONUS, f"关心{persona_name}")
    if data.get("deep_chat"):
        db.update_affection(user_id, affection.DEEP_CHAT_BONUS, "深度/走心对话")

    addr = (data.get("address") or "").strip()
    u = db.get_user(user_id)
    if u is None:
        return
    if addr and not u["nickname_pref"] and not affection.check_bad_address(addr):
        db.set_nickname(user_id, clean_address(addr)[:12])

    await extract_facts(user_id, day)
    await extract_promises(user_id, day, transcript)
    await extract_terms(user_id, day, transcript)
    await extract_style_map(user_id, day, transcript)
    # 岗位三·她的自述：从当天她的消息提取第一人称自述 + 矛盾检测（fail-soft）
    try:
        from .her_statements import extract_her_statements

        n = await extract_her_statements(user_id, day, rows)
        if n:
            logger.info("[自述] {} 新增 {} 条她的自述", user_id, n)
    except Exception:  # noqa: BLE001
        logger.exception("[自述] 提取失败（不影响批次）")
    # 38项#26 平淡时刻：低权记录平淡但有记头的当日事项（不进情绪档案）
    try:
        from .plain_moments import extract_plain_moments

        n = await extract_plain_moments(user_id, day, rows)
        if n:
            logger.info("[平淡时刻] {} 新增 {} 条当日事项", user_id, n)
    except Exception:  # noqa: BLE001
        logger.exception("[平淡时刻] 提取失败（不影响批次）")
    await write_daily_diary(user_id, day, transcript)
    try:
        from .reunion import close_after_daily

        close_after_daily(user_id, day)
    except Exception:
        logger.exception("[每日总结] 重逢日记收束失败（不影响批次）")
    await maybe_write_research_report(user_id)
    # D9 局势档案：确定性全量重编译（零 LLM 不过成本闸；压缩段由 turn 增量路径再生）
    try:
        from .situation import recompile

        recompile(user_id)
    except Exception:
        logger.exception("[每日总结] {} 的局势档案重编译失败（不影响批次）", user_id)
    # 仅 LLM 判定成功才标记当日已完成；失败保留 done_key 空缺，下次可重试补判
    if llm_ok:
        _kv_set(user_id, done_key, "1")
        db.set_batch_date(user_id, day.isoformat())


async def write_daily_diary(user_id: str, day: date, transcript: str) -> dict:
    """生成并幂等保存一篇日记。实现见 diary。"""
    return await _write_daily_diary_impl(
        user_id, day, transcript, chat_fn=chat, parse_fn=_parse_json
    )


async def maybe_write_research_report(user_id: str) -> dict | None:
    """每累计七篇新日记产出一份阶段研究记录。实现见 diary。"""
    return await _maybe_write_research_report_impl(
        user_id, chat_fn=chat, parse_fn=_parse_json
    )




async def extract_promises(user_id: str, day: date, transcript: str) -> int:
    """从当天对话提炼「约定」进 promises 表。实现见 daily_extract。"""
    return await _extract_promises_impl(
        user_id, day, transcript, chat_fn=chat, parse_fn=_parse_json
    )


async def extract_terms(user_id: str, day: date, transcript: str) -> int:
    """从当天对话提炼「共同语言」进 user_terms。实现见 daily_extract。

    chat 与 parse 都从本模块命名空间取并显式传入——10 处测试补丁打在
    patch("backend.core.daily.chat") 上，透传才能让它们继续生效；
    parse 传本模块的 _parse_json，才能保住 patch daily._repair_truncated_json 的链路。
    """
    return await _extract_terms_impl(
        user_id, day, transcript, chat_fn=chat, parse_fn=_parse_json
    )


async def extract_style_map(user_id: str, day: date, transcript: str) -> int:
    """从当天对话提炼「场景化表达方式」进 user_style_map。实现见 daily_extract。"""
    return await _extract_style_map_impl(
        user_id, day, transcript, chat_fn=chat, parse_fn=_parse_json
    )


async def extract_facts(user_id: str, day: date | None = None) -> None:
    """把值得记住的事实提炼进 facts 表（带去重）。实现见 daily_facts。"""
    return await _extract_facts_impl(
        user_id, day, chat_fn=chat, parse_fn=_parse_json
    )
