"""每日对话的语言观察提炼：共同语言（口头禅/黑话/内部梗）+ 场景化表达方式。

从 core/daily.py 抽出，职责单一：读取当天 transcript，调一次小预算 LLM，
按「有效新增」上限写入 user_terms / user_style_map。两者同槽位同成本。

⚠️ chat 与 parse 都通过参数注入：daily.py 的转发函数会传入自己命名空间下的
chat 和 _parse_json，这样下列补丁语义全部保留（daily 的测试补丁全打在它们上面）：
  patch("backend.core.daily.chat")
  patch("backend.core.daily._parse_json")
  patch("backend.core.daily._repair_truncated_json")   ← 经 daily._parse_json 包装间接生效
本模块自带 _default_chat / parse_llm_json 兜底，可独立测试与调用。
"""
from datetime import date

from .llm import chat as _default_chat
from .llm_json import parse_llm_json
from .log import logger
from .userdb import db

TERMS_PROMPT = """你是语言观察员。根据对话，找出「两人之间反复使用的口头禅、黑话、内部梗」，只输出 JSON：
{"terms": [{"term": "词或短句（≤10字）", "category": "catchphrase 或 slang", "meaning": "含义（黑话/梗才需要，口头禅留空）"}]}
规则：
- 只记双方真实说过、且像是会再用的（口头禅、固定叫法、两人之间才懂的梗）；
- 一次性的话题词、普通网络流行语、礼貌用语不算；
- 最多 3 条；没有就输出 {"terms": []}。"""

STYLE_MAP_PROMPT = """你是表达观察员。根据对话，总结「用户在特定场景下的表达方式」，只输出 JSON：
{"styles": [{"situation": "场景（如「倾诉烦恼时」「开玩笑时」，≤20字）", "style": "该场景下用户的表达方式（如「喜欢用短句+省略号」，≤30字）"}]}
规则：
- 只总结「用户」的表达方式，不是助手的；场景要说清是什么情境；
- 只记有辨识度的特征（短句、省略号、爱用反问、先自嘲等），普通正常表达不算；
- 最多 2 条；看不出特征就输出 {"styles": []}。"""

PROMISE_PROMPT = """你是约定记录员。根据对话，找出「双方明确许下的约定、承诺或计划中要做的事」，只输出 JSON：
{"promises": [{"content": "一句短话概括约定（如：用户答应周五把新游戏 demo 发给菟菚看）", "follow_up": "YYYY-MM-DD 或空字符串", "owner": "user 或 assistant", "due_at": "YYYY-MM-DD 或空字符串"}]}
规则：
- 只记明确说出口的约定（"明天给你看""周末一起""回头跟你说那件事"都算，但必须有具体事项）；
- 客套话、已经做完的事、单方面的心愿不算；
- owner 记许下这件事的人：用户许的填 user，菟菚许下的承诺填 assistant（分不清算 user）；
- due_at 只在有明确期限（"周五之前""月底前"）时填；
- follow_up 填最适合自然跟进的日期（约定当天或次日），判断不了就留空；
- 没有约定就输出 {"promises": []}。"""


async def extract_promises(
    user_id: str, day: date, transcript: str, *, chat_fn=None, parse_fn=None
) -> int:
    """从当天对话提炼「约定」进 promises 表（C6）。失败静默，返回新增条数。

    注意 persona_name_for_user_id 的 import 仍留在 try 内：原实现如此，
    挪到 try 外会让该模块导入失败也被算作"正常"路径，改变异常边界。
    """
    from .userdb import save_promise

    chat = _default_chat if chat_fn is None else chat_fn
    parse = parse_llm_json if parse_fn is None else parse_fn
    if not transcript.strip():
        return 0
    try:
        from .persona_profiles import persona_name_for_user_id

        persona_name = persona_name_for_user_id(user_id)
        resp = await chat(
            [
                {"role": "system", "content": PROMISE_PROMPT.replace("菟菚", persona_name)},
                {"role": "user", "content": f"今天的日期：{day.isoformat()}\n对话记录：\n{transcript}"},
            ],
            temperature=0.2,
            max_tokens=300,
            task="extract",
            thinking=False,  # 小预算：思考段会吃光 max_tokens 致正文空
        )
        data = parse(resp)
    except Exception:
        logger.warning("[约定提炼] {} 的约定提炼失败，次日重试", user_id)
        return 0
    items = data.get("promises") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return 0
    added = 0
    for item in items[:5]:
        if not isinstance(item, dict):
            continue
        content = str(item.get("content") or "").strip()
        follow_up = str(item.get("follow_up") or "").strip()
        if not content:
            continue
        owner = str(item.get("owner") or "user").strip()
        if owner not in ("user", "assistant"):
            owner = "user"
        due_at = str(item.get("due_at") or "").strip() or None
        # owner=assistant 且无可执行动作 → 只记为叙事约定，不后台执行任何工具（14.7）
        action_kind = "narrative" if owner == "assistant" else None
        if save_promise(user_id, content, follow_up, source=transcript[:200],
                        owner=owner, due_at=due_at, action_kind=action_kind) is not None:
            added += 1
    return added


async def extract_terms(
    user_id: str, day: date, transcript: str, *, chat_fn=None, parse_fn=None
) -> int:
    """从当天对话提炼「共同语言」（口头禅/黑话/内部梗）进 user_terms（D1）。

    user_terms.add_term 自带去重与次数累加——同一梗被反复提到才长大，
    这是「演化幅度控制」的第一道闸（一次性话题进不来）。
    """
    chat = _default_chat if chat_fn is None else chat_fn
    parse = parse_llm_json if parse_fn is None else parse_fn
    if not transcript.strip():
        return 0
    try:
        resp = await chat(
            [
                {"role": "system", "content": TERMS_PROMPT},
                {
                    "role": "user",
                    "content": f"对话记录：\n{transcript}",
                },
            ],
            temperature=0.2,
            max_tokens=240,
            task="extract",
            thinking=False,  # 小预算：思考段会吃光 max_tokens 致正文空
        )
        data = parse(resp)
    except Exception:
        logger.warning("[共同语言] {} 的口头禅提炼失败，次日重试", user_id)
        return 0
    items = data.get("terms") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return 0
    added = 0
    for item in items:
        if added >= 3:  # 上限按「有效新增」计，空项不占额度
            break
        if not isinstance(item, dict):
            continue
        term = str(item.get("term") or "").strip()
        if not term:
            continue
        category = str(item.get("category") or "catchphrase").strip()
        if category not in ("catchphrase", "slang"):
            category = "catchphrase"
        meaning = str(item.get("meaning") or "").strip()
        if db.add_term(user_id, term, category, meaning):
            added += 1
    return added


async def extract_style_map(
    user_id: str, day: date, transcript: str, *, chat_fn=None, parse_fn=None
) -> int:
    """从当天对话提炼「场景化表达方式」进 user_style_map（D1 复活切片）。

    与 extract_terms 同槽位同成本（复用每日批处理已打开的 transcript）；
    add_style_map 按场景去重累加——同一场景被反复观察到才算数，
    与共同语言一样走「稳定才演化」的第一道闸。
    """
    chat = _default_chat if chat_fn is None else chat_fn
    parse = parse_llm_json if parse_fn is None else parse_fn
    if not transcript.strip():
        return 0
    try:
        resp = await chat(
            [
                {"role": "system", "content": STYLE_MAP_PROMPT},
                {
                    "role": "user",
                    "content": f"对话记录：\n{transcript}",
                },
            ],
            temperature=0.2,
            max_tokens=240,
            task="extract",
            thinking=False,  # 小预算：思考段会吃光 max_tokens 致正文空
        )
        data = parse(resp)
    except Exception:
        logger.warning("[表达观察] {} 的场景化风格提炼失败，次日重试", user_id)
        return 0
    items = data.get("styles") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return 0
    added = 0
    for item in items:
        if added >= 2:  # 上限按「有效新增」计，同场景累加不占额度
            break
        if not isinstance(item, dict):
            continue
        situation = str(item.get("situation") or "").strip()
        style = str(item.get("style") or "").strip()
        if not situation or not style:
            continue
        if db.add_style_map(user_id, situation, style):
            added += 1
    return added
