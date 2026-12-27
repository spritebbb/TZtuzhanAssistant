"""特殊日子记忆：在日常对话里自动识别并记住用户的重要日子（生日/纪念日等）。

保持原 date_memory.py 逻辑（识别 prompt、单句 + 复盘双路径、SQLite 落库），
无向量化需求（日子是精确匹配，不需要语义检索）。
"""
import json
import re
from datetime import date, datetime

from ..llm import chat
from ..log import logger
from ...storage.db_gateway import gateway
from .. import fact_sources
from ..userdb import save_important_date

DETECT_PROMPT = """你是「菟菚」的记忆助手。判断下面这句用户的话，是不是【明确告知或约定了一个值得记住的日子】：
- 明确的日子：生日、纪念日、约定哪天见面/去哪儿、某件重要事情的日子等
- 不算：随口闲聊提到日期、问时间、回忆过去但不指向固定日期的、模糊的"改天/下次/以后"
如果是，提取该日子的信息；如果不是，dates 返回空数组。

只输出 JSON，不要其他文字：
{"dates": [{"date": "MM-DD", "label": "简短名称", "kind": "birthday|anniversary|other", "year": 年份或null}]}

规则：
- date 必须是 "MM-DD" 两位格式（如 "05-20"）
- label 要像菟菚会说的话（如 "你的生日" / "你们认识的日子" / "约好去看海的日子"）
- year：只在用户明确说出完整年份时才填，否则 null（每年都会过）
- 用户说相对日期（如下个月/下周/后天）时，结合「今天日期」推算成具体 MM-DD，但只有含义明确才记
- 一句话最多 2 个日子，没有就 {"dates": []}"""


def _parse_dates(resp: str) -> list[dict]:
    text = resp.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    if text.startswith("json"):
        text = text[4:].strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    dates = data.get("dates", []) if isinstance(data, dict) else []
    out = []
    for d in dates:
        if not isinstance(d, dict):
            continue
        mm = re.match(r"^(\d{1,2})[-/](\d{1,2})$", str(d.get("date", "")).strip())
        if not mm:
            continue
        month, day = int(mm.group(1)), int(mm.group(2))
        if not (1 <= month <= 12 and 1 <= day <= 31):
            continue
        try:
            datetime(2001, month, day)  # P3-41：真实日历校验（02-31/04-31 入库即永不触发的死数据）
        except ValueError:
            continue
        label_val = d.get("label")
        label = str(label_val).strip()[:30] if isinstance(label_val, str) else ""
        if not label:
            continue
        year = d.get("year")
        out.append({
            "date": f"{month:02d}-{day:02d}",
            "label": label,
            "kind": d.get("kind", "other") if d.get("kind") in ("birthday", "anniversary", "other") else "other",
            "year": int(year) if isinstance(year, int) else (int(year) if str(year).isdigit() else None),
        })
    return out


def _store_dates(uid, dates, stamp, rows):
    saved = []
    with gateway.transaction() as conn:
        if fact_sources.epoch(uid) != stamp:
            return []
        for item in dates:
            day, label = item["date"], item["label"]
            if not save_important_date(uid, day, label, item["kind"], item["year"]):
                continue  # 重复项可能由用户创建，不能认作自动产物
            row = conn.execute("SELECT id FROM important_dates WHERE user_id=? AND date=? AND label=?",
                               (uid, day, label)).fetchone()
            if row:
                sources = fact_sources.evidence(label, rows)
                if len(rows) == 1 and rows[0]["role"] == "user" and "id" in rows[0].keys():
                    sources = [rows[0]["id"]]
                fact_sources.link(conn, uid, "date", row[0], sources)
            saved.append(item)
    return saved


async def extract_from_message(user_id: str, text: str, *, mock: bool = False) -> list[dict]:
    """从一句用户消息里识别特殊日子并入库；返回新存的记录（可能为空）。"""
    if mock or not text.strip():
        return []
    stamp = fact_sources.epoch(user_id)
    with gateway.read() as conn:
        rows = conn.execute("SELECT id,role,content FROM messages WHERE user_id=? "
                            "AND role='user' AND content=? ORDER BY id DESC LIMIT 1",
                            (user_id, text)).fetchall()
    today = date.today().strftime("%Y年%m月%d日")
    try:
        from ..persona_profiles import persona_name_for_user_id

        persona_name = persona_name_for_user_id(user_id)
        resp = await chat(
            [
                {"role": "system", "content": DETECT_PROMPT.replace("菟菚", persona_name)},
                {"role": "user", "content": f"今天日期：{today}\n用户的话：{text}"},
            ],
            temperature=0.2,
            max_tokens=200,
            thinking=False,  # 小预算：思考段会吃光 max_tokens 致正文空
        )
        dates = _parse_dates(resp)
    except Exception:
        logger.warning("[日子记忆] 单句识别失败：{}", text)
        return []
    return _store_dates(user_id, dates, stamp, rows)


REVIEW_PROMPT = """你是「菟菚」的记忆助手。看下面这段对话，找出**用户明确告知或约定过的、值得记住的日子**（生日、纪念日、约定哪天见面/去哪儿、重要事情的日子）。
只输出 JSON：{"dates": [{"date": "MM-DD", "label": "简短名称", "kind": "birthday|anniversary|other", "year": 年份或null}]}
- date 必须是两位 "MM-DD"；label 像菟菚会说的话；没有明确的日子就 {"dates": []}
- 最多 3 个，不要臆测，只收明确说出来的"""


async def extract_from_transcript(
    user_id: str, transcript: str, *, mock: bool = False, source_rows=(), expected_epoch=None
) -> list[dict]:
    """从一段对话记录里识别特殊日子并入库（每日复盘兜底）。"""
    if mock or not transcript.strip():
        return []
    stamp = fact_sources.epoch(user_id)
    if expected_epoch is not None and stamp != expected_epoch:
        return []
    # 使用调用方实际读取的行，不能把聊天正文里的伪编号当成证据。
    rows = source_rows
    today = date.today().strftime("%Y年%m月%d日")
    try:
        from ..persona_profiles import persona_name_for_user_id

        persona_name = persona_name_for_user_id(user_id)
        resp = await chat(
            [
                {"role": "system", "content": REVIEW_PROMPT.replace("菟菚", persona_name)},
                {"role": "user", "content": f"今天日期：{today}\n对话：\n{transcript[:4000]}"},
            ],
            temperature=0.2,
            max_tokens=300,
            thinking=False,  # 小预算：思考段会吃光 max_tokens 致正文空
        )
        dates = _parse_dates(resp)
    except Exception:
        logger.warning("[日子记忆] 复盘识别失败")
        return []
    return _store_dates(user_id, dates, stamp, rows)
