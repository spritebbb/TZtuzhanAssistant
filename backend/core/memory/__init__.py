"""记忆系统 v2 包入口。

统一导出与旧版 memory.py 兼容的 API（recall / recall_facts / short_term_messages /
compact_context / load_compact_summary / looks_like_recall 等），调用方无需感知内部重构。

Slice M-1（记忆 2.0 极简重构）砍掉了三块与 ``facts`` / ``long_memory`` 重叠的冗余
记忆：``triple_memory``（七元组侧表）、``fact_extractor``（仅服务前者）与
``topic_memory``（话题侧表）。这里只保留三层正交记忆的读写面：
L1 情景摘要（``long_memory`` + ``compress``）、L2 权威事实（``facts`` 及各
``*_salience/lifecycle/decay/correction`` 模块）、L3 常驻局势（``situation``）。
"""
from .compress import (
    COMPACT_SECTIONS,
    compact_context,
    load_compact_summary,
    save_compact_summary,
)
from .long_term import (
    expand_query,
    looks_like_recall,
    recall,
    recall_facts,
)

# 兼容旧版私有函数名（tools/builtin/memory.py 等仍引用）
from .long_term import _with_expansion as _recall_with_expansion
from .long_term import _with_expansion as _facts_with_expansion
from .short_term import short_term_messages

__all__ = [
    "recall",
    "recall_facts",
    "short_term_messages",
    "looks_like_recall",
    "expand_query",
    "compact_context",
    "load_compact_summary",
    "save_compact_summary",
    "COMPACT_SECTIONS",
    "_recall_with_expansion",
    "_facts_with_expansion",
]
