"""私人日记与阶段研究记录。

从 core/daily.py 抽出：当天对话 → 一篇私人日记（含事实型兜底与输出卫生），
每累计七篇日记 → 一份阶段研究记录；以及把当天真实事件/完成活动登记为日记来源。

⚠️ 三处易错的原有行为，搬移时原样保留，不要「顺手修正」：
1. _link_diary_sources 的时间区间是 >= 当日T00:00:00 且 < 当日T23:59:59，
   不是常见的次日零点半开区间。改成次日零点会改变当天最后两秒的归属。
2. _link_diary_sources 的读取走 gateway.read()——它和 userdb.db 是同一把网关
   RLock、同一条连接，必须继续经这个单例网关取库，不能新建连接或复制锁，否则
   来源查询与写入不在同一同步域。
3. write_daily_diary 里 _fallback_diary 被调用两次：一次用于内容为空时兜底，
   一次用于给 protect_visible_text 提供 fallback 文本；两者用途不同。

chat 与 parse 通过参数注入：daily.py 的转发函数会传入自己命名空间下的
chat 和 _parse_json，保住 patch("backend.core.daily.chat") 与
patch("backend.core.daily._parse_json") 的语义。
"""
from datetime import date

from ..storage.db_gateway import gateway
from .llm import chat as _default_chat
from .llm_json import parse_llm_json
from .log import logger
from .userdb import db

DIARY_PROMPT = """你是菟菚，在当天聊天结束后写一小段只给自己看的私人日记。
根据对话，只输出 JSON：{"content":"日记正文","mood":"心情标签"}
要求：第一人称，90-220 个汉字；写出嘴上克制或毒舌、心里真实在意的轻微反差；最多自然提一件对话中的具体小事；不编造没发生的经历、论文或现实接触；不写系统、模型、提示词；不要把对话逐条总结。"""

RESEARCH_PROMPT = """你是研究员菟菚，课题名《观察人类：以你为样本》。
根据最近七篇私人日记写一份阶段研究记录，只输出 JSON：
{"title":"简短标题","content":"正文"}
正文 180-420 个汉字，包含一个观察、一个仍不确定的假设、一个接下来想留意的小问题。语气聪明、有一点腹黑，但尊重对方；只使用材料中确有依据的内容，不做心理诊断，不编造事实。"""


def _fallback_diary(day: date, transcript: str) -> tuple[str, str]:
    """LLM 暂时不可用时也不让日记断档；只引用最后一句用户原话，拒绝编造。"""
    last_user = ""
    for line in reversed(transcript.splitlines()):
        if line.startswith("user:"):
            last_user = line.split(":", 1)[1].strip()[:80]
            break
    detail = f"他说了「{last_user}」" if last_user else "今天有过一段不长的聊天"
    return (
        f"{day.isoformat()}。{detail}。我嘴上大概还是那副不太好哄的样子，"
        "不过愿意把这件小事记下来，本身就已经很说明问题了。其余的，等明天再观察。",
        "平静",
    )


async def write_daily_diary(
    user_id: str, day: date, transcript: str, *, chat_fn=None, parse_fn=None
) -> dict:
    """生成并幂等保存一篇日记；生成失败则写保守的事实型兜底，保证不断档。"""
    from .userdb import get_diary, save_diary

    chat = _default_chat if chat_fn is None else chat_fn
    parse = parse_llm_json if parse_fn is None else parse_fn

    existing = get_diary(user_id, day.isoformat())
    if existing:
        return existing
    content = ""
    mood = ""
    try:
        from .persona_profiles import persona_name_for_user_id

        persona_name = persona_name_for_user_id(user_id)
        resp = await chat(
            [
                {"role": "system", "content": DIARY_PROMPT.replace("菟菚", persona_name)},
                {"role": "user", "content": f"日期：{day.isoformat()}\n当天对话：\n{transcript}"},
            ],
            temperature=0.65,
            max_tokens=520,
            task="batch_diary",
            thinking=False,  # 小预算：思考段会吃光 max_tokens 致正文空
        )
        data = parse(resp)
        content = str(data.get("content") or "").strip()
        mood = str(data.get("mood") or "").strip()
    except Exception:
        logger.warning("[日记] {} 的 {} 生成失败，使用事实型兜底", user_id, day.isoformat())
    if not content:
        content, mood = _fallback_diary(day, transcript)
    from .output_hygiene import HygieneContext, protect_visible_text

    fallback_content, fallback_mood = _fallback_diary(day, transcript)
    content = protect_visible_text(
        content,
        context=HygieneContext(kind="diary", source_namespace="daily"),
        fallback=fallback_content,
    ).text
    if not mood:
        mood = fallback_mood
    mood = protect_visible_text(
        mood,
        context=HygieneContext(kind="diary_mood", source_namespace="daily"),
        fallback=fallback_mood,
    ).text
    diary_id = save_diary(user_id, day.isoformat(), content, mood)
    # F02：日记只汇总当天实际记录——把当天的真实事件/完成活动登记为引用边，
    # 供后续生成素材时校验与追溯（源消失即删边，下游不可再引用）。
    if diary_id:
        try:
            _link_diary_sources(user_id, int(diary_id), day)
        except Exception:
            logger.exception("[日记] 素材引用登记失败（不影响日记）")
    return {
        "id": diary_id,
        "date": day.isoformat(),
        "content": content[:1200],
        "mood": mood[:24],
    }


def _link_diary_sources(user_id: str, diary_id: int, day: date) -> int:
    """把该日真实发生的事（关系事件/完成活动）登记为日记的来源。"""
    from .narrative_sources import link_source

    day_iso = day.isoformat()
    with gateway.read() as conn:
        events = conn.execute(
            "SELECT id, occurred_at FROM relationship_events WHERE user_id=? "
            "AND status='active' AND occurred_at >= ? AND occurred_at < ?",
            (user_id, f"{day_iso}T00:00:00", f"{day_iso}T23:59:59"),
        ).fetchall()
        activities = conn.execute(
            "SELECT id, updated_at FROM activities WHERE user_id=? AND status='completed' "
            "AND completed_at IS NOT NULL AND completed_at >= ? AND completed_at < ?",
            (user_id, f"{day_iso}T00:00:00", f"{day_iso}T23:59:59"),
        ).fetchall()
    count = 0
    for row in events:
        if link_source(user_id, "diary", diary_id, "event", int(row["id"]),
                       version=str(row["occurred_at"] or "")):
            count += 1
    for row in activities:
        if link_source(user_id, "diary", diary_id, "activity", int(row["id"]),
                       version=str(row["updated_at"] or "")):
            count += 1
    return count


async def maybe_write_research_report(
    user_id: str, *, chat_fn=None, parse_fn=None
) -> dict | None:
    """每累计七篇新日记产出一份阶段研究记录，失败留到下次继续尝试。"""
    from .userdb import list_diaries, list_research_reports, save_research_report

    chat = _default_chat if chat_fn is None else chat_fn
    parse = parse_llm_json if parse_fn is None else parse_fn

    diaries = list_diaries(user_id, limit=365)
    reports = list_research_reports(user_id, limit=100)
    if len(diaries) < (len(reports) + 1) * 7:
        return None
    batch = list(reversed(diaries[:7]))
    period = f"{batch[0]['date']}~{batch[-1]['date']}"
    transcript = "\n\n".join(f"{d['date']}（{d['mood']}）：{d['content']}" for d in batch)
    try:
        from .persona_profiles import persona_name_for_user_id

        persona_name = persona_name_for_user_id(user_id)
        resp = await chat(
            [
                {"role": "system", "content": RESEARCH_PROMPT.replace("菟菚", persona_name)},
                {"role": "user", "content": transcript},
            ],
            temperature=0.55,
            max_tokens=800,
            task="batch_diary",
        )
        data = parse(resp)
        title = str(data.get("title") or "").strip()
        content = str(data.get("content") or "").strip()
        if not content:
            return None
        from .output_hygiene import HygieneContext, protect_visible_text

        content = protect_visible_text(
            content,
            context=HygieneContext(kind="research_report", source_namespace="daily"),
            fallback="这阶段的材料还不够稳妥，我先把结论留到下一次记录。",
        ).text
        title = protect_visible_text(
            title,
            context=HygieneContext(kind="research_title", source_namespace="daily"),
            fallback="阶段观察",
        ).text
        if not content:
            return None
        report_id = save_research_report(user_id, period, title, content)
        return {"id": report_id, "period": period, "title": title, "content": content}
    except Exception:
        logger.warning("[研究课题] {} 阶段报告生成失败，保留到下次重试", user_id)
        return None
