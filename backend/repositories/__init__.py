# -*- coding: utf-8 -*-
"""L1 仓储层：业务 SQL 的唯一落点（Phase 1 Slice 1.3a 收口，共九个仓储）。

层约束（硬性，由 ``tests/arch/test_import_dag.py`` 静态守住）：

- 本包内**任何**模块只允许导入标准库、``backend.foundation.*`` 与
  ``backend.storage.db_gateway``；
- 不得导入 ``backend.core.*`` / ``backend.api.*`` / ``backend.orchestration.*``。

也就是说仓储只做「表 ↔ SQL」的翻译，不含业务规则：功能开关、时间语义、
状态机判断都留在 core 层，由调用方决定调哪个仓储方法。这样 core 可以随便
改业务，仓储不会跟着长出上层依赖。少数确实需要 L2 判断的地方（例如「事实
到期闸门开不开」）由门面把判定函数**注入**进仓储（见
``MemoryRepo.expiry_gate``），仓储本身仍然不认识 core。

九个仓储按「谁负责重置/导出这批表」划分：

- :class:`UserStateRepo`：users / user_meta / kv_store / affection_log /
  mood_log / unlocks（用户状态与两个日志）；
- :class:`ConversationRepo`：messages / context_lifecycle / wrapup_outbox /
  tavern_sessions（对话语料与两处运行态投递/生命周期）；
- :class:`MemoryRepo`：长期记忆、事实、policy/注释/初历、画像、偏好、
  词汇表、风格图、学习候选、她的话、管理记忆（记忆域全部表）；
- :class:`OpsRepo`：任务、监视、用量、任务认领、质量统计、演化日志、声纹、
  表情包（运维/统计域）；
- :class:`RelationshipRepo`：特殊日子、约定、关系事件/两维账本/风格证据、
  领域信任、事件链、重逢弧、来源引用（关系域）；
- :class:`ActivityRepo`：共同活动、视角、目标、共创、清单、共读、观察、
  草稿回执（活动域）；
- :class:`KnowledgeRepo`：知识库文档/切片、导入任务、她的看法、共享资源/
  授权（知识域）；
- :class:`KeepsakeRepo`：日记、作品与摆件、审美偏好、未来信、关系快照/
  双视角/版本（珍藏域）；
- :class:`InitiativeRepo`：待说的念头、悬而未决的问题、陪伴请求、她的生活
  事件、问候/玩笑使用记录、情境索引、兴趣源（主动性域）。

每个模块在 import 期把自己负责的 ``TableSpec`` 登记进 ``reset_registry``
（重置清单不再硬编码在 ``userdb.reset()`` / ``core/reset.py`` 里），并导出一个
模块级单例；core 层既可以直接 ``from ..repositories import memory_repo`` 取用，
也可以经由 ``userdb.db`` 门面按方法名透传。
"""
from __future__ import annotations

from .activity_repo import ActivityRepo, activity_repo
from .conversation_repo import ConversationRepo, conversation_repo
from .initiative_repo import InitiativeRepo, initiative_repo
from .keepsake_repo import KeepsakeRepo, keepsake_repo
from .knowledge_repo import KnowledgeRepo, knowledge_repo
from .memory_repo import MemoryRepo, memory_repo
from .ops_repo import OpsRepo, ops_repo
from .relationship_repo import RelationshipRepo, relationship_repo
from .user_state_repo import UserStateRepo, user_state_repo

__all__ = [
    # 用户状态
    "UserStateRepo",
    "user_state_repo",
    # 对话语料
    "ConversationRepo",
    "conversation_repo",
    # 记忆域
    "MemoryRepo",
    "memory_repo",
    # 运维/统计域
    "OpsRepo",
    "ops_repo",
    # 关系域
    "RelationshipRepo",
    "relationship_repo",
    # 活动域
    "ActivityRepo",
    "activity_repo",
    # 知识域
    "KnowledgeRepo",
    "knowledge_repo",
    # 珍藏域
    "KeepsakeRepo",
    "keepsake_repo",
    # 主动性域
    "InitiativeRepo",
    "initiative_repo",
]
