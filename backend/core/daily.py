"""每日总结任务的公开门面。

实现已分层拆出，本模块只保留转发与 _parse_json 兼容包装：
- core/daily_batch.py      每日批处理编排（run_daily_batch）
- core/daily_facts.py      长期事实提炼（facts 表，带去重）
- core/daily_extract.py    约定 / 共同语言 / 场景化表达提炼
- core/diary.py            私人日记与阶段研究报告
- core/llm_json.py         LLM 返回 JSON 的解析与截断修复

由 affection.on_message 跨天回滚或 pipeline 惰性触发。

转发时显式传入本模块命名空间下的 chat 与 _parse_json，以保住既有补丁语义：
    patch("backend.core.daily.chat")
    patch("backend.core.daily._parse_json")
    patch("backend.core.daily._repair_truncated_json")   ← 经 _parse_json 包装间接生效
    patch.object(daily, "extract_facts") 等六个转发函数
"""
from datetime import date

from .daily_extract import extract_promises as _extract_promises_impl
from .daily_extract import extract_style_map as _extract_style_map_impl
from .daily_extract import extract_terms as _extract_terms_impl
from .daily_facts import extract_facts as _extract_facts_impl
from .deferred import module as _deferred
from .diary import maybe_write_research_report as _maybe_write_research_report_impl
from .diary import write_daily_diary as _write_daily_diary_impl
from .llm import chat
from .llm_json import parse_llm_json
from .llm_json import repair_truncated_json as _repair_truncated_json

def _parse_json(resp: str) -> dict:
    """兼容入口：显式传入本模块命名空间下的 _repair_truncated_json，
    保证 patch("backend.core.daily._repair_truncated_json") 仍然生效。"""
    return parse_llm_json(resp, repair=_repair_truncated_json)


async def run_daily_batch(user_id: str, day: date) -> None:
    """昨日好感度判定 + 事实提炼。实现见 daily_batch。

    Slice 1.5b-1：``daily_batch`` 反向依赖本门面（它经 ``daily.extract_facts``
    一类转发函数取实现，以此保住 ``patch.object(daily, "extract_facts")`` 的语义），
    所以这里不能用静态 import 取它——运行时按名取模块，patch 语义不变，静态依赖图
    里也就没有 daily → daily_batch 这条边。
    """
    impl = _deferred("daily_batch").run_daily_batch
    return await impl(
        user_id, day, chat_fn=chat, parse_fn=_parse_json
    )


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
