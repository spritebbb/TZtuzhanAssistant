# -*- coding: utf-8 -*-
"""L0 纯文本工具：当前只有中文二元组集合（关键词检索的共同底座）。

为什么放在 L0：``userdb`` 时代 ``_bigrams`` 是 ``backend/core/userdb.py`` 里的
私有函数，但真正需要它的是三处**不同层**的代码——

- L1 仓储（``memory_repo`` 的事实/长期记忆关键词打分）；
- L2 core（``context_registry`` 的语境条目匹配、``her_statements`` 的自述去重）；
- 兼容门面（``userdb._bigrams``，历史调用点仍在用）。

放在任何一层都会让另一层反向依赖，所以下沉到 L0：无 IO、无状态、可随意复用。

层约束（硬性）：本模块属于 L0，**不得**导入 ``backend.core`` / ``backend.storage``
/ ``backend.api`` / ``backend.repositories`` / ``backend.orchestration``。
"""
from __future__ import annotations

__all__ = ["bigrams"]


def bigrams(text: str) -> set[str]:
    """返回去空白后的相邻两字片段集合（单字/空串返回空集）。

    中文没有空格分词，本地关键词检索靠「二元组重叠数」近似语义相似度：
    这是 userdb 时代就定下的口径，仓储与 core 必须用同一份实现，否则
    「展示层算出来的相关」和「检索层算出来的相关」会漂移。
    """
    clean = str(text or "").strip()
    if len(clean) < 2:
        return set()
    return {clean[index : index + 2] for index in range(len(clean) - 1)}
