# -*- coding: utf-8 -*-
"""L1 知识库仓储：文档、切片、导入任务、她的看法与共享资源。

负责的表（Phase 1 Slice 1.3a）：

- ``kb_documents`` / ``kb_chunks``：知识库文档与向量化切片；
- ``document_segments``：长文档分段（导入期的中间态，随文档保留）；
- ``document_import_jobs``：URL/文件导入任务（运行态，可重跑，不进关系包）；
- ``knowledge_opinions`` / ``knowledge_opinion_sources`` /
  ``knowledge_opinion_decisions``：她读完之后形成的看法、来源与采纳决策；
- ``shared_resources`` / ``resource_grants``：共享资源与逐人格授权。

职责边界：文档解析、切片策略、看法生成与采纳判定都在 core
（``document_import`` / ``knowledge`` / ``shared_resources``）；本仓储只管
「这些表怎么读写」，且本切片只迁入向量检索的权威存在性闸门
（``existing_kb_chunk_ids``）——向量命中必须回表确认「切片还在、所属文档还属于
这个用户」，否则文档删掉后孤儿向量会继续召回。

层约束（硬性）：只允许标准库、``backend.foundation.*``、``backend.storage.db_gateway``。
"""
from __future__ import annotations

from backend.foundation.reset_registry import SCOPE_PER_USER, TableSpec, reset_registry
from backend.storage.db_gateway import DatabaseGateway, gateway

__all__ = ["KnowledgeRepo", "knowledge_repo", "KNOWLEDGE_TABLES"]

_OWNER = "knowledge"

#: 本仓储负责的表。导入任务是运行态（可重跑、含外部 URL），不进关系包。
KNOWLEDGE_TABLES: tuple[TableSpec, ...] = (
    TableSpec(name="kb_documents", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="knowledge", owner=_OWNER),
    TableSpec(name="kb_chunks", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="knowledge", owner=_OWNER),
    TableSpec(name="document_segments", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="knowledge", owner=_OWNER),
    TableSpec(name="document_import_jobs", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="", owner=_OWNER),
    TableSpec(name="knowledge_opinions", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="knowledge", owner=_OWNER),
    TableSpec(name="knowledge_opinion_sources", scope=SCOPE_PER_USER,
              user_id_column="user_id", bundle_category="knowledge", owner=_OWNER),
    TableSpec(name="knowledge_opinion_decisions", scope=SCOPE_PER_USER,
              user_id_column="user_id", bundle_category="knowledge", owner=_OWNER),
    TableSpec(name="shared_resources", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="knowledge", owner=_OWNER),
    TableSpec(name="resource_grants", scope=SCOPE_PER_USER, user_id_column="user_id",
              bundle_category="knowledge", owner=_OWNER),
)


class KnowledgeRepo:
    """知识库域的表级读写。"""

    def __init__(self, gw: DatabaseGateway | None = None) -> None:
        self._gateway = gw if gw is not None else gateway

    @property
    def gateway(self) -> DatabaseGateway:
        return self._gateway

    def existing_kb_chunk_ids(self, user_id: str, chunk_ids: list[int]) -> set[int]:
        """kb 分区权威存在性闸门：chunk 行存在且所属文档仍属于该用户才返回。

        向量库是检索索引，不是权威源：文档被删后切片的向量可能残留，召回前
        必须回 ``kb_chunks ⋈ kb_documents`` 确认（join 条件带 user_id，
        防止跨人格串号）。
        """
        clean_ids = sorted({int(value) for value in chunk_ids})
        if not clean_ids:
            return set()
        marks = ",".join("?" for _ in clean_ids)
        with self._gateway.read() as conn:
            rows = conn.execute(
                "SELECT c.id FROM kb_chunks c "
                "JOIN kb_documents d ON d.id = c.doc_id AND d.user_id = c.user_id "
                f"WHERE c.user_id = ? AND c.id IN ({marks})",
                (user_id, *clean_ids),
            ).fetchall()
        return {int(row["id"]) for row in rows}


# 模块级单例：与 userdb 共享全局网关。
knowledge_repo = KnowledgeRepo()

reset_registry.register_many(KNOWLEDGE_TABLES)
