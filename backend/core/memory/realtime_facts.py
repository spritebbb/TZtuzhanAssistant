"""轮后提炼有明确信号的用户事实。仅处理当前活跃冲突，不阻塞聊天。"""
from __future__ import annotations

import asyncio
import json
import re

from ...storage.db_gateway import gateway
from ..config import config
from ..fact_sources import epoch
from ..llm import chat
from ..log import logger
from ..userdb import db
from ..vector_store import delete as vec_delete
from ..vector_store import index as vec_index

__all__ = ["has_fact_signal", "capture_realtime_facts"]

#: 事实信号：个人事实、称呼、喜好、禁忌、养成设定、明确的变更语。
#: 宁窄勿宽——漏一条只是晚点被批量提炼捡到，误触发则每轮多花一次 LLM。
_FACT_SIGNAL_RE = re.compile(
    r"我叫|叫我|以后叫我|改叫|我喜欢|我不喜欢|我讨厌|我爱吃|我不吃|我最爱|过敏|"
    r"我住在|我在.{0,12}工作|我养了|记住我|记住你|以后你|别叫我|我不喝|我改|其实我"
)

#: 祈使型信号：整句以问号/「吗」结尾时，这类句子仍是在下指令（「以后叫我阿肆好吗？」）
_IMPERATIVE_HINTS = ("记住", "以后叫", "改叫", "别叫", "以后你")

_MAX_NEW_FACTS = 2       # 单轮最多落 2 条新事实
_MAX_SUPERSEDE = 3       # 单轮最多顶掉 3 条旧事实
_MAX_FACT_CHARS = 40     # 单条事实长度上限（与提示词口径一致）


def has_fact_signal(text: str) -> bool:
    """这句是否值得走一次实时事实抽取（纯确定性判定，零成本）。

    返回 False：短句（< 4 字，按去空白后的字数算）、纯闲聊、纯问句——问句问的是
    「她记不记得」，不是用户在告知新事实，拿去覆盖/写入会把问句当事实存进库。
    """
    clean = re.sub(r"\s+", "", text or "")
    if len(clean) < 4 or _FACT_SIGNAL_RE.search(clean) is None:
        return False
    return not (clean.endswith(("？", "?", "吗"))
                and not any(hint in clean for hint in _IMPERATIVE_HINTS))


def _strip_fence(raw: str) -> str:
    """去掉 ```json 围栏与首尾空白（小模型常带围栏，直接 json.loads 会炸）。"""
    cleaned = (raw or "").strip().strip("`").strip()
    return cleaned[4:].strip() if cleaned.lower().startswith("json") else cleaned


async def _extract(user_text: str, active: list[dict]) -> dict:
    """一次轻量 LLM 抽取：只吐 {"facts": [...], "supersede_ids": [...]}。"""
    listing = "\n".join(f"- id={int(r['id'])}: {r['content']}" for r in active) or "（暂无）"
    prompt = (
        "从用户这句话里抽取需要长期记住的『个人事实』（身份、称呼、喜好、禁忌、习惯、"
        "养成的设定）。只输出 JSON 对象：{\"facts\": [\"...\"], \"supersede_ids\": [1]}。\n"
        f"规则：1) facts 每条 <= {_MAX_FACT_CHARS} 字、写成陈述句、最多 {_MAX_NEW_FACTS} 条，"
        f"没有就给空数组；2) supersede_ids 只能填『现有事实』里被这句话直接推翻/矛盾替换"
        f"的 id、最多 {_MAX_SUPERSEDE} 条，没有就给空数组；"
        "3) 寒暄、问句、情绪发泄、对过去的回忆都不算事实。\n"
        f"现有事实：\n{listing}\n用户这句话：{user_text}"
    )
    resp = await chat(
        [{"role": "system", "content": "只输出 JSON 对象，不要任何解释。"},
         {"role": "user", "content": prompt}],
        temperature=0.1, max_tokens=250,
        thinking=False,  # 小预算：思考段会吃光 max_tokens 致正文空
    )
    data = json.loads(_strip_fence(resp))
    if not isinstance(data, dict):
        raise ValueError("抽取结果不是 JSON 对象")
    return data


async def _apply_supersede(user_id: str, raw_ids, active: list[dict], stamp: str) -> int:
    """把合法的 supersede id 置为 superseded，并清理对应向量（尽力而为）。"""
    allowed = {int(row["id"]) for row in active}
    replaced = 0
    for raw in (raw_ids if isinstance(raw_ids, list) else [])[:_MAX_SUPERSEDE]:
        try:
            fact_id = int(raw)
        except (TypeError, ValueError):
            continue
        if fact_id not in allowed:
            continue  # 幻觉 id / 已不在活跃集：一律不认
        try:
            with gateway.transaction():
                if epoch(user_id) != stamp:
                    break
                if not db.supersede_fact(user_id, fact_id):
                    continue
        except Exception as e:  # noqa: BLE001 - 单条失败不影响其余写入
            logger.warning("[记忆] 覆盖旧事实失败 id={}：{}", fact_id, str(e)[:100])
            continue
        replaced += 1
        try:
            await asyncio.to_thread(vec_delete, user_id, "facts", fact_id)
        except Exception:  # noqa: BLE001 - 向量清理失败不影响主流程
            logger.warning("[记忆] 旧事实向量清理失败（SQLite 已置 superseded）id={}", fact_id)
    return replaced


async def _apply_new_facts(user_id: str, raw_facts, active: list[dict],
                           stamp: str, message_id: int | None) -> list[int]:
    """落库新事实（去重、限 2 条），memory_v2 下顺带建向量索引。"""
    existing = {str(row["content"]).strip() for row in active}
    added: list[int] = []
    for raw in (raw_facts if isinstance(raw_facts, list) else []):
        if len(added) >= _MAX_NEW_FACTS:
            break
        clean = str(raw or "").strip()[: _MAX_FACT_CHARS]
        if not clean or clean in existing:
            continue
        try:
            with gateway.transaction():
                if epoch(user_id) != stamp:
                    break
                origin = {"source_message_ids": json.dumps([message_id])} if message_id else {}
                fact_id = db.add_fact(user_id, clean, **origin)
        except Exception as e:  # noqa: BLE001 - 单条失败不影响其余写入
            logger.warning("[记忆] 实时事实落库失败：{}", str(e)[:100])
            continue
        if not fact_id:
            continue  # add_fact 判定重复
        existing.add(clean)
        added.append(int(fact_id))
        if getattr(config, "memory_v2", False):
            try:
                await asyncio.to_thread(vec_index, user_id, int(fact_id), clean, "facts")
            except Exception:  # noqa: BLE001 - SQLite 是权威源，向量失败可回填
                logger.warning("[记忆] 新事实向量写入失败（SQLite 已落库）id={}", fact_id)
    return added


async def capture_realtime_facts(
    user_id: str, user_text: str, *, mock: bool = False,
    message_id: int | None = None, expected_epoch: str | None = None,
) -> list[int]:
    """只在输入快照仍有效时落库；失败返回空列表。"""
    if mock or not has_fact_signal(user_text):
        return []
    try:
        stamp = epoch(user_id)
        if expected_epoch is not None and stamp != expected_epoch:
            return []
        candidates = db.list_facts(user_id, 50)
        allowed = db.recallable_fact_ids(user_id, [row["id"] for row in candidates])
        active = [row for row in candidates if row["id"] in allowed]
        payload = await _extract(user_text, active)
        replaced = await _apply_supersede(user_id, payload.get("supersede_ids"), active, stamp)
        added = await _apply_new_facts(user_id, payload.get("facts"), active, stamp, message_id)
        if added or replaced:
            logger.info("[记忆] 实时事实：新增 {} 条、覆盖 {} 条旧事实", len(added), replaced)
        return added
    except Exception as e:  # noqa: BLE001 - 绝不抛给调用方
        logger.warning("[记忆] 实时事实流程失败，本轮跳过：{}", str(e)[:120])
        return []
