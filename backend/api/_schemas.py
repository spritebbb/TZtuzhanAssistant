# -*- coding: utf-8 -*-
"""Phase 2 端点的显式响应模型（OpenAPI 契约层）。

分两批落地：
- Slice 2.1（Batch A，24 个模块）：见下方「chat / sessions / confirm / …」各节；
- Slice 2.2（Batch B，剩余 25 个模块）：见本文件后半段「Batch B」大节。

为什么要有这一层
----------------
这些模块此前全裸奔：路由没有任何 ``response_model``，OpenAPI 里只剩 ``{}``，
前端/插件/自动化无法从 ``/openapi.json`` 得知任何字段。本模块把每个端点的
**真实** JSON 形状显式声明出来，``app.openapi()`` 因此有契约可查，
``scripts/export_openapi.py`` 能把它固化进仓库，
``tests/arch/test_openapi_contract.py`` 能守住「``/api/*`` 100% 有显式模型」。

设计约束（改动时必须整片保持，否则会立刻踩坏线上兼容）
------------------------------------------------------
1. **所有模型都继承 :class:`ApiBase`**，它带 ``model_config = ConfigDict(extra="allow")``。
   显式声明的字段进 OpenAPI；运行时多出来的键（历史兼容字段、插件字段、
   可选/条件字段）原样透传，**绝不因 ``response_model`` 被裁剪**。
2. **只声明确定存在的键**。声明一个实际不存在的字段会把它以默认值塞进响应，
   等于凭空造字段；声明一个类型会漂移的字段（例如可能是 dict 也可能是 None）
   会触发 ``ResponseValidationError``。所以形状不确定的键一律留给 extra，或者
   声明成 ``Any`` / ``X | None``。
3. **三种响应不走校验**：处理器返回 ``JSONResponse`` / ``StreamingResponse`` /
   ``FileResponse`` / ``Response`` 时 FastAPI 直接放行，不做 ``response_model``
   序列化。因此错误分支（``{"ok": False, "error": ...}``）、SSE 流、文件下载都不
   受本层影响；只有「返回普通 dict」的处理器才真正被校验，它们必须与声明一致。
4. 错误分支的键名统一是 ``ok`` / ``error``，与 200 分支共用同一模型即可——
   ``error`` 作为 extra 透传，不会丢。

命名约定：``<主题><动作>Response``；列表项的模型单独声明并在响应模型里引用。
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

# 行/容器的常用简写：既保留「这是个对象/对象数组」的显式类型信息，
# 又不把仓储层每张表的列名焊死在 API 契约里（列一变就报校验错）。
Row = dict[str, Any]
Rows = list[dict[str, Any]]


class ApiBase(BaseModel):
    """Batch A 响应模型基类：显式字段 + extra 透传。

    ``extra="allow"`` 是本次改动的安全底座：Pydantic 校验时保留未声明的键，
    ``model_dump()`` 会一并输出，所以「契约明确了」与「字段一个不少」可以同时成立。
    """

    model_config = ConfigDict(extra="allow")


class OkResponse(ApiBase):
    """纯成功应答：``{"ok": true}``（错误分支的 ok/error 走 extra 透传）。"""

    ok: bool = True


# ==========================================================================
# chat.py
# ==========================================================================


class ChatFeedbackResponse(ApiBase):
    """整轮反馈 → 学习候选（``POST /api/chat/feedback``）。"""

    ok: bool = True
    duplicate: bool = False
    id: int | None = None


# ==========================================================================
# sessions.py
# ==========================================================================


class SessionMessage(ApiBase):
    """单条会话消息（sessions 库 messages 表 → store._get_messages_sync）。"""

    role: str = ""
    content: str | None = None
    image: str | None = None
    explanation: Any = None
    ts: Any = None


class SessionArchiveResponse(ApiBase):
    """``POST /api/sessions/archive``：归档当前会话。"""

    ok: bool = True
    archived: bool = False
    archive: Row | None = None
    message: str | None = None


class SessionListResponse(ApiBase):
    """``GET /api/sessions/archives``：归档列表。"""

    ok: bool = True
    archives: Rows = []


class SessionSearchResponse(ApiBase):
    """``GET /api/sessions/archives/search``：归档检索摘要列表。"""

    ok: bool = True
    results: Rows = []


class ArchiveDetailResponse(ApiBase):
    """``GET /api/sessions/archives/{archive_id}``：单条归档详情。"""

    ok: bool = True
    archive: Row = {}


class SessionTruncateResponse(ApiBase):
    """``POST /api/sessions/current/truncate``（NP-08 重发切片）。"""

    ok: bool = True
    removed: int = 0


class SessionRenameResponse(ApiBase):
    """``POST /api/sessions/{session_id}/rename``（NP-03 重命名）。"""

    ok: bool = True
    session_id: str = ""
    title: str = ""


class SessionDetailResponse(ApiBase):
    """``GET /api/sessions/{session_id}/export?fmt=json``：当前会话导出。

    注意 ``GET /api/sessions/{session_id}`` 本身返回的是**消息数组**
    （``list[SessionMessage]``），不是这个信封——历史契约如此，保持不变。
    """

    ok: bool = True
    session_id: str = ""
    title: str = ""
    messages: list[SessionMessage] = []


# ==========================================================================
# confirm.py
# ==========================================================================


class ConfirmResponse(ApiBase):
    """``POST /api/confirm``：受理结果（ok=已受理，allow=最终决定）。"""

    ok: bool = True
    allow: bool = False


class ConfirmGraceListResponse(ApiBase):
    """``GET /api/confirm/grace``：当前有效的限时免确认授权。"""

    ok: bool = True
    grants: Rows = []


class ConfirmGraceRevokeResponse(ApiBase):
    """``DELETE /api/confirm/grace``：撤销条数。"""

    ok: bool = True
    revoked: int = 0


class ConfirmPendingResponse(ApiBase):
    """``GET /api/confirm/pending``：挂起的确认请求数。"""

    ok: bool = True
    pending: int = 0


# ==========================================================================
# personas.py
# ==========================================================================


class PersonaListResponse(ApiBase):
    """``GET /api/personas``：人格库 + 当前激活人格。"""

    ok: bool = True
    active: Row = {}
    personas: Rows = []


class PersonaGenerateResponse(ApiBase):
    """``POST /api/personas/generate``：模型生成的人格卡（不入库）。"""

    ok: bool = True
    markdown: str = ""
    name: str = ""


class PersonaConvertResponse(ApiBase):
    """``POST /api/personas/convert-stcard``：SillyTavern 卡 → 人格卡预览。"""

    ok: bool = True
    markdown: str = ""
    name: str = ""
    warnings: list[str] = []


class PersonaImportResponse(ApiBase):
    """``POST /api/personas/import``：导入并激活人格（含立绘档位）。"""

    ok: bool = True
    persona: Row = {}
    portraits: list[str] = []


class PersonaDetailResponse(ApiBase):
    """``POST /api/personas/{id}/activate`` 与 ``PATCH /api/personas/{id}``。"""

    ok: bool = True
    persona: Row = {}


# ==========================================================================
# greeting.py
# ==========================================================================


class GreetingResponse(ApiBase):
    """``GET /api/greeting``：久别问候（无会话或未达阈值时 greeting 为 null）。"""

    ok: bool = True
    greeting: str | None = None


# ==========================================================================
# meta.py
# ==========================================================================


class MemoryEngineStatus(ApiBase):
    """记忆引擎状态灯（core.meta._memory_status 的固定三键）。"""

    vector_enabled: bool = False
    vector_count: int = 0
    embed_mode: str = "unknown"


class MoodInfo(ApiBase):
    """心情三件套：数值 + 人话标签 + emoji。

    ``value`` 用 ``int | float`` 而不是单写 ``float``：Pydantic 的 smart union 会
    保持 int 原样，避免把 ``72`` 序列化成 ``72.0`` 这类「契约一上就改了数值表示」
    的隐性变化。
    """

    value: int | float = 0
    label: str | None = None
    emoji: str | None = None


class NegativeMoodInfo(ApiBase):
    """哄好玩法：负面情绪摘要（只到类别/档位，不含分数）。"""

    active: bool = False
    kind: str = ""
    level: str = ""


class MetaResponse(ApiBase):
    """``GET /api/meta``：工具状态 + 记忆状态 + 心情 + 关系展示 + 界面能力面。"""

    ok: bool = True
    uid: str = ""
    tools: Row = {}
    memory: MemoryEngineStatus = MemoryEngineStatus()
    search_last_error: Any = None
    tool_list: Rows = []
    mood: MoodInfo = MoodInfo()
    negative_mood: NegativeMoodInfo = NegativeMoodInfo()
    affection: Row = {}
    persona: Row = {}
    visual_state: Any = None
    ui_capabilities: list[str] = []
    effect_stats: Row = {}


class PresenceResponse(ApiBase):
    """``GET /api/presence``：她此刻在做什么 + 最近生活事件（含外出流）。"""

    ok: bool = True
    activity: Row = {}
    recent_events: Rows = []
    active_outing: Row | None = None
    visual_state: Any = None


# ==========================================================================
# memory：facts / conflicts / policy / 生命周期（memory_facts.py）
# ==========================================================================


class FactItem(ApiBase):
    """一条事实记忆（memory_repo.list_facts 的 SELECT 列，逐列对齐）。"""

    id: int
    content: str = ""
    ts: Any = None
    source_type: str | None = None
    source_message_ids: Any = None
    confidence: float | None = None
    verified_at: Any = None
    expires_at: Any = None
    pinned: int = 0
    surface_policy: str = ""
    status: str = ""
    conflicts_with_fact_id: int | None = None
    conflicting_content: str | None = None


class FactListResponse(ApiBase):
    """``GET /api/memory/facts``。"""

    ok: bool = True
    facts: list[FactItem] = []


class FactConflictResolutionResponse(ApiBase):
    """``POST /api/memory/facts/{id}/resolve-conflict``：处置结果摘要。"""

    ok: bool = True
    resolution: Any = None


class PendingThoughtsResponse(ApiBase):
    """``GET /api/memory/pending-thoughts``：她的未完成心事 + 统计。"""

    ok: bool = True
    thoughts: Rows = []
    stats: Any = None


class HerProfileResponse(ApiBase):
    """``GET /api/memory/her-profile``：她稳定可被了解的一面。"""

    ok: bool = True
    sections: Rows = []


# ==========================================================================
# memory：preferences / learning / terms / profile / aesthetics
# （user_prefs.py）
# ==========================================================================


class PreferenceItem(ApiBase):
    """一条偏好教学记录（user_preferences 表列 + 解析后的 value）。"""

    id: int
    user_id: str | None = None
    category: str = ""
    value: Any = None
    origin: str = ""
    source_message_id: int | None = None
    confidence: float | None = None
    status: str = ""
    created_at: str | None = None
    updated_at: str | None = None
    revoked_at: str | None = None
    version: int | None = None


class PreferenceListResponse(ApiBase):
    """``GET /api/memory/preferences``。"""

    ok: bool = True
    items: list[PreferenceItem] = []


class PreferenceItemResponse(ApiBase):
    """单条偏好增改撤（幂等命中时 ``item`` 为 null，与历史行为一致）。"""

    ok: bool = True
    item: PreferenceItem | None = None


class AddressCandidatesResponse(ApiBase):
    """``GET /api/memory/address-candidates``：称呼候选与形成来源。"""

    ok: bool = True
    forbidden: list[str] = []
    allowed_candidates: list[str] = []
    stage_hint: str = ""
    sources: Rows = []


class InteractionStyleResponse(ApiBase):
    """``GET /api/memory/interaction-style``：自动形成的互动偏好。"""

    ok: bool = True
    style: str | None = None
    terms: Rows = []
    style_map: Rows = []


class AestheticsResponse(ApiBase):
    """``GET /api/memory/aesthetics``：我们的角落（房间 + 审美偏好）。"""

    ok: bool = True
    items: Rows = []
    preferences: Rows = []
    options: Any = None
    theme: Any = None
    enabled: bool = False


class LearningCandidateListResponse(ApiBase):
    """``GET /api/memory/learning-candidates``：学习候选（待用户逐条裁决）。"""

    ok: bool = True
    items: Rows = []


class LearningCandidateActionResponse(ApiBase):
    """``POST|DELETE /api/memory/learning-candidates/{id}[/confirm]``。

    确认/撤销的其余明细（routed_to 等）由 core.learning_pipeline 给出，走 extra 透传。
    """

    ok: bool = True
    routed_to: str | None = None


class InterestFeedListResponse(ApiBase):
    """``GET /api/memory/interest-feeds``：已授权的外部兴趣源。"""

    ok: bool = True
    items: Rows = []


class InterestFeedCreateResponse(ApiBase):
    """``POST /api/memory/interest-feeds``。"""

    ok: bool = True
    id: int | None = None


class ExperienceMetricsResponse(ApiBase):
    """``GET /api/memory/experience-metrics``：本地聚合计数（无正文）。"""

    ok: bool = True
    enabled: bool = False
    items: Rows = []


class ExperienceMetricsClearResponse(ApiBase):
    """``DELETE /api/memory/experience-metrics``：清理条数。"""

    ok: bool = True
    removed: int = 0


class DomainTrustResponse(ApiBase):
    """``GET /api/memory/domain-trust``：领域信任快照（外壳固定，域内结构由 core 决定）。"""

    ok: bool = True


class RelationshipStyleResponse(ApiBase):
    """``GET /api/memory/relationship-style``：长期关系气质（不返回分数）。"""

    ok: bool = True
    style_labels: list[str] = []


class RelationshipStyleBlockResponse(ApiBase):
    """``POST|DELETE /api/memory/relationship-style/{style}/block``。"""

    ok: bool = True
    note: str | None = None
    removed: bool | None = None


# ==========================================================================
# relationship.py
# ==========================================================================


class RestorePreviewResponse(ApiBase):
    """``POST /api/relationship/restore/preview``：恢复前预览（不写库）。"""

    ok: bool = True
    preview: Row = {}


class RestoreResponse(ApiBase):
    """``POST /api/relationship/restore``：恢复统计（具体键由导出模块给出）。"""

    ok: bool = True


# ==========================================================================
# relationship_snapshots.py / relationship_versions.py
# ==========================================================================


class SnapshotStateResponse(ApiBase):
    """``GET /api/relationship-snapshots``：纪念页状态 + 可创建里程碑。"""

    ok: bool = True
    start_date: str | None = None
    today: str = ""
    days_since: int | None = None
    milestones: Rows = []
    snapshots: Rows = []


class SnapshotCreateResponse(ApiBase):
    """``POST /api/relationship-snapshots``：显式整理某一页（幂等）。"""

    ok: bool = True
    snapshot: Row = {}


class RelationshipVersionListResponse(ApiBase):
    """``GET /api/relationship-versions``：检查点列表。"""

    ok: bool = True
    versions: Rows = []


class RelationshipVersionCreateResponse(ApiBase):
    """``POST /api/relationship-versions``：显式创建检查点。"""

    ok: bool = True
    version: Row = {}


class RelationshipVersionCompareResponse(ApiBase):
    """``GET /api/relationship-versions/compare``：确定性数值增减 + 分类变化。"""

    ok: bool = True
    before: Row = {}
    after: Row = {}
    numeric_deltas: dict[str, int] = {}
    changes: Rows = []


# ==========================================================================
# dual_perspectives.py
# ==========================================================================


class DualPerspectiveListResponse(ApiBase):
    """``GET /api/dual-perspectives``：双视角叙事列表。"""

    ok: bool = True
    items: Rows = []


class AnchorCandidatesResponse(ApiBase):
    """``GET /api/dual-perspectives/anchors``：写信表单的锚点候选。"""

    ok: bool = True
    events: Rows = []
    diary: Rows = []
    goals: Rows = []
    artifacts: Rows = []


class DualPerspectiveItemResponse(ApiBase):
    """``POST /api/dual-perspectives`` 与 ``PUT /{id}/view``。"""

    ok: bool = True
    item: Row = {}


class TuzhanDraftResponse(ApiBase):
    """``POST /api/dual-perspectives/{id}/tuzhan-draft``：她的视角草稿（不落库）。"""

    ok: bool = True
    draft: str = ""
    origin: str = ""


# ==========================================================================
# possibilities.py
# ==========================================================================


class PossibilityDraftResponse(ApiBase):
    """``POST /api/possibilities/draft``：虚构草稿（不落库）。"""

    ok: bool = True
    draft: str = ""
    mode: str = ""


class PossibilityCollectResponse(ApiBase):
    """``POST /api/possibilities/collect``：唯一持久化点。"""

    ok: bool = True
    item: Row = {}


# ==========================================================================
# future_letters.py
# ==========================================================================


class LetterListResponse(ApiBase):
    """``GET /api/future-letters``：信件列表 + 解锁选项（选项键由 core 给出）。"""

    ok: bool = True
    letters: Rows = []


class LetterDetailResponse(ApiBase):
    """``POST /api/future-letters`` 与 ``POST /{letter_id}/open``。"""

    ok: bool = True
    letter: Row = {}


# ==========================================================================
# diary.py
# ==========================================================================


class DiaryListResponse(ApiBase):
    """``GET /api/diary``：日记列表（新→旧）。"""

    ok: bool = True
    diaries: Rows = []


class DiaryDetailResponse(ApiBase):
    """``GET /api/diary/{day}``：某一天的日记。"""

    ok: bool = True
    diary: Row = {}


class ResearchReportListResponse(ApiBase):
    """``GET /api/research-reports``：《观察人类》阶段研究记录。"""

    ok: bool = True
    reports: Rows = []


# ==========================================================================
# dashboard.py / initiative.py / artifacts.py
# ==========================================================================


class DashboardResponse(ApiBase):
    """``GET /api/dashboard``：养成仪表盘只读汇总。"""

    ok: bool = True
    dashboard: Row = {}


class InitiativeResponse(ApiBase):
    """``GET /api/initiative``：轮询主动消息（无消息时两个字段均为 null）。"""

    ok: bool = True
    initiative: str | None = None
    message: Row | None = None


class ArtifactListResponse(ApiBase):
    """``GET /api/artifacts``：我们的角落陈列（只列真实产物）。"""

    ok: bool = True
    artifacts: Rows = []


# ==========================================================================
# sealing.py
# ==========================================================================


class SealingPreviewResponse(ApiBase):
    """``POST /api/sealing/preview``：封存范围与计数（不生成告别信）。"""

    ok: bool = True
    categories: list[str] | None = None
    counts: Row = {}
    exported_at: str = ""


# ==========================================================================
# situation.py / offline_recap.py
# ==========================================================================


class SituationResponse(ApiBase):
    """``GET /api/situation``：局势档案本体 + 注入预览（诊断用）。"""

    ok: bool = True
    format_version: int = 0
    updated_at: str = ""
    sections: Row = {}
    compressed_older: str = ""
    prompt_preview: str = ""


class OfflineRecapResponse(ApiBase):
    """``GET /api/offline-recap``：待回放内容（无 pending 时只回 ok/pending）。"""

    ok: bool = True
    pending: bool = False


class OfflineRecapAckResponse(ApiBase):
    """``POST /api/offline-recap/ack``：逐条回放确认（幂等）。"""

    ok: bool = True
    pending: bool = False
    state: str | None = None


# ==========================================================================
# unlocks.py / companion_requests.py / user_reset.py
# ==========================================================================


class UnlockListResponse(ApiBase):
    """``GET /api/unlocks``：解锁收集页 9 槽位状态。"""

    ok: bool = True
    slots: Rows = []


class CompanionRequestListResponse(ApiBase):
    """``GET /api/companion-requests``：她的请求列表（新→旧）。"""

    ok: bool = True
    requests: Rows = []


class CompanionRespondResponse(ApiBase):
    """``POST /api/companion-requests/{id}/respond``：回应结果（status 等由 core 给出）。"""

    ok: bool = True
    status: str | None = None


class ResetResponse(ApiBase):
    """``POST /api/user/reset``：彻底重置的清理统计。"""

    ok: bool = True
    reset: Row = {}


# ==========================================================================
# Phase 2 Slice 2.2：Batch B（剩余 25 个模块）
#
# 覆盖 health / usage / lock / telemetry / config / vision / encryption /
# backup / audit / desktop / goals / activities / activity-drafts / writings /
# lists / focus / observations / knowledge / shared / tavern / agent / mcp /
# plugins / remote / tts。补完这些之后 ``/api/*`` 的每个 JSON 操作都有显式
# ``$ref`` 或带类型信息的数组 schema（``tests/arch/test_openapi_contract.py``
# 会把这条底线钉死）。
#
# 与 Batch A 完全同一套纪律：只声明**确定存在**的键；形状不定或仅部分分支
# 存在的键，要么给 ``X | None``，要么留给 extra。少数端点的降级分支会因此
# 多出显式 null（例如 ``/api/telemetry/trace`` 关闭诊断时），这是「契约明确」
# 换来的唯一代价，且只会**增加**字段、不改任何既有键名。
# ==========================================================================


# --------------------------------------------------------------------------
# health.py
# --------------------------------------------------------------------------


class HealthResponse(ApiBase):
    """``GET /api/health``：maintenance.loop.health() 的固定键。

    ``bot.db`` / ``sessions.db`` 两个带点号的键留给 extra：Pydantic 字段名不能
    带点，而它们的值（``{"exists","size_kb"}``）是内联小对象，不值得为它引入
    别名。
    """

    ok: bool = True
    ts: float = 0.0
    imgs_mb: float = 0.0
    screenshots_mb: float = 0.0
    backups: list[str] = []
    encrypted_backup: Row | None = None
    llm_configured: bool = False
    persona_ok: bool = False
    plugin_load_failures: int = 0
    memory_mode: str = "unknown"


class HealthShutdownResponse(ApiBase):
    """``POST /api/health/shutdown``：受理即回，进程随后 checkpoint 并退出。"""

    ok: bool = True
    note: str = ""


# --------------------------------------------------------------------------
# usage.py
# --------------------------------------------------------------------------


class UsageCounter(ApiBase):
    """用量计数器（今天 / 近 N 天）：calls 是调用次数，cost 由 API 层补算。"""

    prompt: int = 0
    completion: int = 0
    calls: int = 0
    estimated: int = 0
    cost: float = 0.0


class UsageChannel(ApiBase):
    """按渠道分组的一行用量。"""

    channel: str = ""
    prompt: int = 0
    completion: int = 0
    calls: int = 0
    cost: float = 0.0


class UsagePrices(ApiBase):
    """当前生效的单价（元 / 百万 token）。"""

    input_per_mtok: float = 0.0
    output_per_mtok: float = 0.0


class UsageSummary(ApiBase):
    """成本面板主体（ops_repo.usage_summary + API 层补的 cost / prices）。"""

    today: UsageCounter = UsageCounter()
    period: UsageCounter = UsageCounter()
    days: int = 0
    by_channel: list[UsageChannel] = []
    prices: UsagePrices = UsagePrices()


class UsageSummaryResponse(ApiBase):
    """``GET /api/usage/summary``。"""

    ok: bool = True
    usage: UsageSummary = UsageSummary()


# --------------------------------------------------------------------------
# lock.py
# --------------------------------------------------------------------------


class KeySlotsInfo(ApiBase):
    """密钥槽面板信息（只有「有没有槽」，不含任何密钥材料）。"""

    initialized: bool = False
    local_slot: bool = False
    recovery_slot: bool = False


class LockStatusResponse(ApiBase):
    """``GET /api/lock``：锁状态 + 密钥槽 + 磁盘加密实情。"""

    ok: bool = True
    state: str = "inactive"
    unlocked: bool = False
    key_id: str = ""
    locked_at: float | None = None
    slots: KeySlotsInfo = KeySlotsInfo()
    data_encrypted: bool = False


class LockNowResponse(ApiBase):
    """``POST /api/lock``：锁定结果（key_broker.lock() 的三键）。"""

    ok: bool = True
    unlocked: bool = False
    key_id: str = ""
    locked_at: float | None = None


class LockUnlockResponse(ApiBase):
    """``POST /api/lock/unlock``：解锁成功后的 key_id（不含密钥本体）。"""

    ok: bool = True
    unlocked: bool = True
    key_id: str = ""


class LockInitializeResponse(ApiBase):
    """``POST /api/lock/initialize``：初始化密钥槽后回 broker 状态。"""

    ok: bool = True
    state: str = "inactive"
    unlocked: bool = False
    key_id: str = ""
    unlocked_at: float | None = None
    locked_at: float | None = None


# --------------------------------------------------------------------------
# telemetry.py
# --------------------------------------------------------------------------


class TelemetrySummaryResponse(ApiBase):
    """``GET /api/telemetry``：本地日聚合（关闭诊断时只有 ok/enabled/items）。"""

    ok: bool = True
    enabled: bool = False
    items: Rows = []


class TelemetryTraceItem(ApiBase):
    """一条无正文的事件链（已翻译成人话）。"""

    event: str = ""
    sources: list[str] = []
    result: str = ""
    duration: str = ""
    time: str = ""


class TelemetryTraceResponse(ApiBase):
    """``GET /api/telemetry/trace/{request_id}``。

    关闭诊断时 ``request_id`` 不会回显（原样缺键，走 extra 不补 null）——
    所以这里不声明它，避免给降级分支凭空加字段。
    """

    ok: bool = True
    enabled: bool = False
    events: list[TelemetryTraceItem] = []


class TelemetryClearResponse(ApiBase):
    """``DELETE /api/telemetry``：清理条数。"""

    ok: bool = True
    removed: int = 0


# --------------------------------------------------------------------------
# config_api.py（含 /api/config 与 /api/flags）
# --------------------------------------------------------------------------


class ConfigSnapshot(ApiBase):
    """设置面板可见的可编辑配置（密钥一律脱敏，不含明文）。"""

    llm_base_url: str = ""
    llm_model: str = ""
    llm_temperature: float = 0.0
    llm_max_tokens: int = 0
    llm_price_input_per_mtok: float = 0.0
    llm_price_output_per_mtok: float = 0.0
    desktop_awareness: bool = False
    llm_api_key_masked: str = ""
    search_enabled: bool = False
    search_engine: str = ""
    search_api_key_masked: str = ""
    image_base_url: str = ""
    image_model: str = ""
    image_api_key_masked: str = ""
    vision_base_url: str = ""
    vision_model: str = ""
    vision_api_key_masked: str = ""
    mood_city: str = ""
    memory_semantic: bool = False
    proactive_new_user_days: int = 0
    proactive_new_user_idle_hours: int = 0
    proactive_surprise_min_gap_days: int = 0
    proactive_surprise_chance_percent: int = 0
    proactive_surprise_idle_minutes: int = 0


class ConfigGetResponse(ApiBase):
    """``GET /api/config``。"""

    ok: bool = True
    config: ConfigSnapshot = ConfigSnapshot()


class ConfigSetResponse(ApiBase):
    """``POST /api/config``：真正写入 .env 的键名列表。

    无变更分支会多一个 ``note``（"没有需要保存的变更"），走 extra 透传。
    """

    ok: bool = True
    updated: list[str] = []


class FlagsResponse(ApiBase):
    """``GET /api/flags``：全部功能开关当前值 + 用途说明。"""

    ok: bool = True
    flags: dict[str, bool] = {}
    labels: dict[str, str] = {}


class FlagSetResponse(ApiBase):
    """``POST /api/flags``：写入单个开关后刷新整表。"""

    ok: bool = True
    name: str = ""
    value: bool = False
    flags: dict[str, bool] = {}


# --------------------------------------------------------------------------
# vision.py
# --------------------------------------------------------------------------


class VisionResponse(ApiBase):
    """``POST /api/vision``：识图描述 +（落盘成功时）图片 URL。"""

    ok: bool = True
    description: str = ""
    image_url: str | None = None


# --------------------------------------------------------------------------
# encryption.py
# --------------------------------------------------------------------------


class EncryptionStatusResponse(ApiBase):
    """``GET /api/encryption/status``：加密态 / 槽 / 迁移日志 / 持久化门。"""

    ok: bool = True
    data_encrypted: bool = False
    slots_initialized: bool = False
    journal_state: str | None = None
    plaintext_keep: str | None = None
    gate_engaged: bool = False


class EncryptionJournalResponse(ApiBase):
    """``POST /api/encryption/enable`` 与 ``/cleanup``：迁移日志本体。"""

    ok: bool = True
    journal: Row | None = None


# --------------------------------------------------------------------------
# backup.py
# --------------------------------------------------------------------------


class BackupStatusResponse(ApiBase):
    """``GET /api/backup/status``：最新备份概况 + 恢复演习校验结果。

    没有备份时只回 ok/has_backup/encrypted_mode/hint；有备份时 hint 缺省，
    其余字段就位——两分支共用一个模型，缺的那个显式为 null。
    """

    ok: bool = True
    has_backup: bool = False
    encrypted_mode: bool = False
    hint: str | None = None
    name: str | None = None
    completed_at: float | None = None
    age_days: float | None = None
    verify: str | None = None
    verify_error: str | None = None
    file_count: int | None = None


class BackupRunResponse(ApiBase):
    """``POST /api/backup/run``：新备份目录名。"""

    ok: bool = True
    name: str = ""


# --------------------------------------------------------------------------
# audit.py
# --------------------------------------------------------------------------


class AuditLogResponse(ApiBase):
    """``GET /api/audit/log``：过滤后的审计日志分页。"""

    ok: bool = True
    total: int = 0
    offset: int = 0
    limit: int = 0
    rows: Rows = []


class AuditClearResponse(ApiBase):
    """``DELETE /api/audit/log``：清空条数。"""

    ok: bool = True
    cleared: int = 0


# --------------------------------------------------------------------------
# desktop.py
# --------------------------------------------------------------------------


class DesktopFullscreenResponse(ApiBase):
    """``GET /api/desktop/fullscreen``：前台窗口探测（固定七键，永不满屏抛错）。

    注意这个端点历史上**不带** ``ok`` 键——桌面探测是轮询用的裸状态，
    契约保持不变。
    """

    fullscreen: bool = False
    display_id: str = ""
    window_class: str = ""
    process_name: str = ""
    idle_seconds: float = 0.0
    category: str = "other"
    title_context: str = ""


class DesktopForegroundResponse(ApiBase):
    """``GET /api/desktop/foreground``：桌面感知（隐私默认关闭）。

    只声明 ``enabled``：关闭时这个端点**恰好**只回 ``{"enabled": false}``
    （``tests/test_desktop_awareness.py`` 就是这么断言的，且「关闭时不多吐一个
    字段」本身是隐私承诺）。开关打开后才追加 ``category`` / ``title_context`` /
    ``idle_seconds`` / ``fullscreen``，它们走 extra 原样透传——声明成带默认值
    的字段会在关闭态凭空补出四个键，等于改了响应。
    """

    enabled: bool = False


# --------------------------------------------------------------------------
# goals.py
# --------------------------------------------------------------------------


class GoalListResponse(ApiBase):
    """``GET /api/goals``：共同目标列表。"""

    ok: bool = True
    goals: Rows = []


class GoalDetailResponse(ApiBase):
    """单个共同目标（GET/POST/PATCH/进度/暂停/续上/取消/完成共用）。"""

    ok: bool = True
    goal: Row = {}


# --------------------------------------------------------------------------
# activities.py（共读）
# --------------------------------------------------------------------------


class ActivityListResponse(ApiBase):
    """``GET /api/activities``：共读记录列表。"""

    ok: bool = True
    activities: Rows = []


class ActivityDetailResponse(ApiBase):
    """单个共读记录详情。"""

    ok: bool = True
    activity: Row = {}


class ActivityQuestionResponse(ApiBase):
    """``POST /api/activities/{id}/question``：一个可讨论的问题草稿（不落库）。"""

    ok: bool = True
    question: str = ""


class ActivityViewpointsResponse(ApiBase):
    """``GET /api/activities/{id}/viewpoints``：活动外壳 + 双方感想集合。"""

    ok: bool = True
    activity_id: int = 0
    kind: str = ""
    title: str = ""
    status: str = ""
    viewpoints: Rows = []


class ActivityViewpointSaveResponse(ApiBase):
    """``PUT /api/activities/{id}/viewpoint``：共读回活动详情，其余回感想集合。

    两种外壳共用一个模型（M8-B 泛化后的既有契约）：``activity`` 只在共读分支
    出现，``activity_id`` / ``kind`` / ``title`` / ``status`` / ``viewpoints``
    只在非共读分支出现，缺的那一侧显式为 null。
    """

    ok: bool = True
    activity: Row | None = None
    activity_id: int | None = None
    kind: str | None = None
    title: str | None = None
    status: str | None = None
    viewpoints: Rows | None = None


class ActivityViewpointDraftResponse(ApiBase):
    """``POST /api/activities/{id}/viewpoint-draft``：她的感想草稿（不落库）。"""

    ok: bool = True
    draft: str = ""
    origin: str = ""


class ReadingMapResponse(ApiBase):
    """``GET /api/activities/{id}/reading-map`` 与 ``POST .../segments/{i}/finish``。

    两者都返回 core.reading_map.get_map() 的全量地图（finish 复用同一结构）。
    """

    ok: bool = True
    activity_id: int = 0
    segments: Rows = []
    total: int = 0
    read_count: int = 0
    confirmed_bookmarks: int = 0


class ReadingBookmarkDraftResponse(ApiBase):
    """``POST /api/activities/{id}/segments/{sid}/bookmark-draft``：确定性草稿。"""

    ok: bool = True
    draft: Row = {}


class ReadingBookmarkResponse(ApiBase):
    """``PUT /api/activities/{id}/segments/{sid}/bookmark``：用户确认后的书签。"""

    ok: bool = True
    bookmark: Row = {}


# --------------------------------------------------------------------------
# activity_drafts.py
# --------------------------------------------------------------------------


class ActivityDraftConfirmResponse(ApiBase):
    """``POST /api/activity-drafts/confirm``：草稿 → 真实活动（同草稿幂等）。

    ``idempotent`` / ``epoch`` 只在二次确认（命中回执）时出现，其余分支显式 null。
    """

    ok: bool = True
    activity_id: int = 0
    kind: str = ""
    activity: Row | None = None
    idempotent: bool | None = None
    epoch: int | None = None


# --------------------------------------------------------------------------
# writings.py（共同创作）
# --------------------------------------------------------------------------


class WritingListResponse(ApiBase):
    """``GET /api/writings``：共同创作列表。"""

    ok: bool = True
    writings: Rows = []


class WritingDetailResponse(ApiBase):
    """单个共同创作详情（含回合与版本）。"""

    ok: bool = True
    writing: Row = {}


class WritingOutlineResponse(ApiBase):
    """``POST /{id}/outline-draft`` 与 ``PUT /{id}/outline``：结构化大纲。"""

    ok: bool = True
    subtype: str = ""
    fields: list[str] = []
    draft: Row = {}
    version: int = 0


# --------------------------------------------------------------------------
# colists.py（共同清单）
# --------------------------------------------------------------------------


class CoListListResponse(ApiBase):
    """``GET /api/lists``：歌单/书单列表。"""

    ok: bool = True
    lists: Rows = []


class CoListDetailResponse(ApiBase):
    """单份清单详情（增删条目与状态流转都回整份清单）。"""

    ok: bool = True
    list: Row = {}


# --------------------------------------------------------------------------
# focus.py
# --------------------------------------------------------------------------


class FocusSessionResponse(ApiBase):
    """专注会话详情（开始/暂停/续上/完成/取消共用，无会话时 focus 为 null）。"""

    ok: bool = True
    focus: Row | None = None


class FocusListResponse(ApiBase):
    """``GET /api/focus``：专注记录列表。"""

    ok: bool = True
    sessions: Rows = []


class FocusCurrentResponse(ApiBase):
    """``GET /api/focus/current``：当前专注 + 是否刚刚自然到点结算。"""

    ok: bool = True
    focus: Row | None = None
    just_finished: bool = False


# --------------------------------------------------------------------------
# observations.py
# --------------------------------------------------------------------------


class ObservationListResponse(ApiBase):
    """``GET /api/observations``：观察日志列表。"""

    ok: bool = True
    observations: Rows = []


class ObservationDetailResponse(ApiBase):
    """单本观察日志详情（记一条与状态流转都回整本）。"""

    ok: bool = True
    observation: Row = {}


# --------------------------------------------------------------------------
# knowledge.py
# --------------------------------------------------------------------------


class KnowledgeDocument(ApiBase):
    """知识库文档条目（建表列 + 入库时的向量化计数）。

    ``id`` 给了 ``0`` 默认值：真实响应里它永远存在（主键），默认值只是为了让
    :class:`KnowledgeUploadResponse` 能持有一个占位实例（Pydantic 要求模型字段
    的默认值本身合法）。若把它写成必填，占位实例会在 import 期就抛校验错。
    """

    id: int = 0
    filename: str = ""
    format: str = ""
    size_bytes: int = 0
    chunk_count: int = 0
    ts: str = ""
    indexed: int | None = None


class KnowledgeUploadResponse(ApiBase):
    """``POST /api/knowledge/upload``：文档已入库（含向量化条数）。"""

    ok: bool = True
    document: KnowledgeDocument = KnowledgeDocument()


class KnowledgeDocumentListResponse(ApiBase):
    """``GET /api/knowledge/documents``。"""

    ok: bool = True
    documents: list[KnowledgeDocument] = []


class KnowledgeImportJobResponse(ApiBase):
    """``POST /api/knowledge/import-url`` 与 ``GET|POST .../import-jobs/{id}[/cancel]``。

    任务其余明细（``document_id`` / ``error`` / ``updated_at`` / ``cancel`` 等）
    由 worker 线程按进度补写，形状随状态变化，因此留给 extra。
    """

    ok: bool = True
    job_id: str = ""
    status: str = ""


class KnowledgeOpinionListResponse(ApiBase):
    """``GET /api/knowledge/opinions``：带来源的观点列表。"""

    ok: bool = True
    opinions: Rows = []


class KnowledgeOpinionExtractResponse(ApiBase):
    """``POST /api/knowledge/documents/{doc_id}/extract-opinions``。

    一条都没读出来时多一个 ``note`` 人话说明；正常分支 note 显式为 null。
    """

    ok: bool = True
    opinions: Rows = []
    note: str | None = None


class KnowledgeOpinionResponse(ApiBase):
    """``POST /api/knowledge/documents/{doc_id}/opinions``：新建的一条观点。"""

    ok: bool = True
    opinion: Row = {}


# --------------------------------------------------------------------------
# shared_resources.py
# --------------------------------------------------------------------------


class SharedResourceGrantResponse(ApiBase):
    """``POST /api/shared``：分享结果（只读授权，含新建/复用的授权 id）。"""

    ok: bool = True
    resource_id: int = 0
    grant_id: int = 0
    resource_type: str = ""
    permission: str = ""


class SharedResourceRevokeResponse(ApiBase):
    """``DELETE /api/shared/{resource_type}/{resource_id}``：撤销条数。"""

    ok: bool = True
    revoked: int = 0


class SharedResourceListResponse(ApiBase):
    """``GET /api/shared``：我分享出去的东西与授权状态。"""

    ok: bool = True
    shares: Rows = []


# --------------------------------------------------------------------------
# tavern.py
# --------------------------------------------------------------------------


class TavernTurnResponse(ApiBase):
    """``POST /api/tavern/turn``：一轮接话（``silent`` 表示她这轮没接）。"""

    ok: bool = True
    session_id: str = ""
    name: str = ""
    reply: str = ""
    silent: bool = False


class TavernEndResponse(ApiBase):
    """``POST /api/tavern/end``：结束一局（只清内存暂存）。"""

    ok: bool = True
    removed: bool = False


class TavernSaveResponse(ApiBase):
    """``POST /api/tavern/save``：收局沉淀结果。"""

    ok: bool = True
    session_id: str = ""
    summary: str = ""
    memory_id: int | None = None


class TavernSessionListResponse(ApiBase):
    """``GET /api/tavern/sessions``：内存里仍活着的对局。"""

    ok: bool = True
    sessions: Rows = []


class TavernSessionInfo(ApiBase):
    """一局对局的元信息（不含剧情正文）。"""

    id: str = ""
    card_name: str = ""
    created_at: float | None = None
    turn_count: int = 0


class TavernSessionResponse(ApiBase):
    """``GET /api/tavern/session/{session_id}``：已散场时 session 为 null。"""

    ok: bool = True
    session: TavernSessionInfo | None = None


# --------------------------------------------------------------------------
# agent.py（长任务）
# --------------------------------------------------------------------------


class AgentTaskStep(ApiBase):
    """计划里的一步。"""

    title: str = ""
    detail: str = ""
    status: str = "pending"
    result: str = ""
    ts: float = 0.0


class AgentTaskInfo(ApiBase):
    """agent.session.to_dict() 的固定键（任务本体，不含 SSE 事件）。"""

    id: str = ""
    objective: str = ""
    plan: list[AgentTaskStep] = []
    status: str = "planned"
    artifact_path: str = ""
    scheduled_at: float = 0.0
    attempt: int = 0
    max_attempts: int = 0
    step_confirmations: dict[str, str] = {}
    pending_steps: list[int] = []
    log: Rows = []
    result: str = ""
    created_at: float = 0.0
    updated_at: float = 0.0


class AgentTaskResponse(ApiBase):
    """创建 / 查询 / 确认 / 定时 / 取消任务后的任务快照。"""

    ok: bool = True
    task: AgentTaskInfo = AgentTaskInfo()


class AgentTaskListResponse(ApiBase):
    """``GET /api/agent/tasks``：任务列表。"""

    ok: bool = True
    tasks: list[AgentTaskInfo] = []


class AgentRunResponse(ApiBase):
    """``POST /api/agent/tasks/{id}/run``：受理即回，进度走 SSE。"""

    ok: bool = True
    status: str = "running"


class AgentRetryResponse(ApiBase):
    """``POST /api/agent/tasks/{id}/retry``：重试已受理 + 最新任务快照。"""

    ok: bool = True
    status: str = "running"
    task: AgentTaskInfo | None = None


# --------------------------------------------------------------------------
# mcp_servers.py
# --------------------------------------------------------------------------


class McpServerListResponse(ApiBase):
    """``GET /api/mcp/servers``：已注册的外部 MCP 服务器与工具数。"""

    ok: bool = True
    servers: Rows = []


class McpServerInfo(ApiBase):
    """注册成功后回显的一条服务器配置。"""

    name: str = ""
    url: str = ""
    keywords: list[str] = []


class McpServerRegisterResponse(ApiBase):
    """``POST /api/mcp/servers``。"""

    ok: bool = True
    server: McpServerInfo | None = None


class McpServerDeleteResponse(ApiBase):
    """``DELETE /api/mcp/servers/{name}``：ok 即卸载结果（幂等，不再补 error）。"""

    ok: bool = False


# --------------------------------------------------------------------------
# plugins.py
# --------------------------------------------------------------------------


class PluginListResponse(ApiBase):
    """``GET /api/plugins``：插件状态 + 各插件声明 + 汇总的能力清单。"""

    ok: bool = True
    plugins: Rows = []
    ui_capabilities: list[str] = []


class PluginDetailResponse(ApiBase):
    """启用 / 禁用 / 重载某个插件后的插件状态。"""

    ok: bool = True
    plugin: Row = {}


class PluginSourceResponse(ApiBase):
    """``GET /api/plugins/{name}/source``：源码只读预览（截断到 10 万字符）。"""

    ok: bool = True
    name: str = ""
    source: str = ""


# --------------------------------------------------------------------------
# remote.py
# --------------------------------------------------------------------------


class RemoteTaskCreateResponse(ApiBase):
    """``POST /api/remote/task``：任务已受理，凭 task_id 轮询。"""

    ok: bool = True
    task_id: str = ""
    status: str = "running"


class RemoteTaskStatusResponse(ApiBase):
    """``GET /api/remote/task/{task_id}``：任务状态与结果正文。"""

    ok: bool = True
    task_id: str = ""
    status: str = ""
    result: str = ""
    user_id: str = ""
    created_at: float = 0.0


class RemoteTaskCancelResponse(ApiBase):
    """``POST /api/remote/task/{task_id}/cancel``：取消已受理。"""

    ok: bool = True
    task_id: str = ""
    status: str = "cancelling"


# --------------------------------------------------------------------------
# tts.py
# --------------------------------------------------------------------------


class TtsLocalCapabilities(ApiBase):
    """本地 GPT-SoVITS 能力协商结果（无密钥无正文）。"""

    flag_on: bool = False
    negotiated: bool = False
    provider_version: str = ""
    gpu: bool = False
    endpoint: str = ""


class TtsVoiceProfile(ApiBase):
    """当前人格的声纹摘要（profile_id 可能是 int 或 str，按存储原样透出）。"""

    profile_id: Any = None
    model_hash: str = ""
    ref_lang: str = ""


class TtsProviderResponse(ApiBase):
    """``GET /api/tts/provider``：本地服务协商 + 声纹 + 回退方案。"""

    ok: bool = True
    local: TtsLocalCapabilities = TtsLocalCapabilities()
    voice_profile: TtsVoiceProfile | None = None
    fallback: str = "edge-tts"


__all__ = [
    "ApiBase",
    "OkResponse",
    "ActivityDetailResponse",
    "ActivityDraftConfirmResponse",
    "ActivityListResponse",
    "ActivityQuestionResponse",
    "ActivityViewpointDraftResponse",
    "ActivityViewpointSaveResponse",
    "ActivityViewpointsResponse",
    "AgentRetryResponse",
    "AgentRunResponse",
    "AgentTaskInfo",
    "AgentTaskListResponse",
    "AgentTaskResponse",
    "AgentTaskStep",
    "AuditClearResponse",
    "AuditLogResponse",
    "BackupRunResponse",
    "BackupStatusResponse",
    "CoListDetailResponse",
    "CoListListResponse",
    "ConfigGetResponse",
    "ConfigSetResponse",
    "ConfigSnapshot",
    "DesktopForegroundResponse",
    "DesktopFullscreenResponse",
    "EncryptionJournalResponse",
    "EncryptionStatusResponse",
    "FlagSetResponse",
    "FlagsResponse",
    "FocusCurrentResponse",
    "FocusListResponse",
    "FocusSessionResponse",
    "GoalDetailResponse",
    "GoalListResponse",
    "HealthResponse",
    "HealthShutdownResponse",
    "KeySlotsInfo",
    "KnowledgeDocument",
    "KnowledgeDocumentListResponse",
    "KnowledgeImportJobResponse",
    "KnowledgeOpinionExtractResponse",
    "KnowledgeOpinionListResponse",
    "KnowledgeOpinionResponse",
    "KnowledgeUploadResponse",
    "LockInitializeResponse",
    "LockNowResponse",
    "LockStatusResponse",
    "LockUnlockResponse",
    "McpServerDeleteResponse",
    "McpServerInfo",
    "McpServerListResponse",
    "McpServerRegisterResponse",
    "ObservationDetailResponse",
    "ObservationListResponse",
    "PluginDetailResponse",
    "PluginListResponse",
    "PluginSourceResponse",
    "ReadingBookmarkDraftResponse",
    "ReadingBookmarkResponse",
    "ReadingMapResponse",
    "RemoteTaskCancelResponse",
    "RemoteTaskCreateResponse",
    "RemoteTaskStatusResponse",
    "SharedResourceGrantResponse",
    "SharedResourceListResponse",
    "SharedResourceRevokeResponse",
    "TavernEndResponse",
    "TavernSaveResponse",
    "TavernSessionInfo",
    "TavernSessionListResponse",
    "TavernSessionResponse",
    "TavernTurnResponse",
    "TelemetryClearResponse",
    "TelemetrySummaryResponse",
    "TelemetryTraceItem",
    "TelemetryTraceResponse",
    "TtsLocalCapabilities",
    "TtsProviderResponse",
    "TtsVoiceProfile",
    "UsageChannel",
    "UsageCounter",
    "UsagePrices",
    "UsageSummary",
    "UsageSummaryResponse",
    "VisionResponse",
    "WritingDetailResponse",
    "WritingListResponse",
    "WritingOutlineResponse",
    "AnchorCandidatesResponse",
    "AestheticsResponse",
    "AddressCandidatesResponse",
    "ArchiveDetailResponse",
    "ArtifactListResponse",
    "ChatFeedbackResponse",
    "CompanionRequestListResponse",
    "CompanionRespondResponse",
    "ConfirmGraceListResponse",
    "ConfirmGraceRevokeResponse",
    "ConfirmPendingResponse",
    "ConfirmResponse",
    "DashboardResponse",
    "DiaryDetailResponse",
    "DiaryListResponse",
    "DomainTrustResponse",
    "DualPerspectiveItemResponse",
    "DualPerspectiveListResponse",
    "ExperienceMetricsClearResponse",
    "ExperienceMetricsResponse",
    "FactConflictResolutionResponse",
    "FactItem",
    "FactListResponse",
    "GreetingResponse",
    "HerProfileResponse",
    "InitiativeResponse",
    "InteractionStyleResponse",
    "InterestFeedCreateResponse",
    "InterestFeedListResponse",
    "LearningCandidateActionResponse",
    "LearningCandidateListResponse",
    "LetterDetailResponse",
    "LetterListResponse",
    "MemoryEngineStatus",
    "MetaResponse",
    "MoodInfo",
    "NegativeMoodInfo",
    "OfflineRecapAckResponse",
    "OfflineRecapResponse",
    "PendingThoughtsResponse",
    "PersonaConvertResponse",
    "PersonaDetailResponse",
    "PersonaGenerateResponse",
    "PersonaImportResponse",
    "PersonaListResponse",
    "PossibilityCollectResponse",
    "PossibilityDraftResponse",
    "PreferenceItem",
    "PreferenceItemResponse",
    "PreferenceListResponse",
    "PresenceResponse",
    "RelationshipStyleBlockResponse",
    "RelationshipStyleResponse",
    "RelationshipVersionCompareResponse",
    "RelationshipVersionCreateResponse",
    "RelationshipVersionListResponse",
    "ResearchReportListResponse",
    "ResetResponse",
    "RestorePreviewResponse",
    "RestoreResponse",
    "SealingPreviewResponse",
    "SessionArchiveResponse",
    "SessionDetailResponse",
    "SessionListResponse",
    "SessionMessage",
    "SessionRenameResponse",
    "SessionSearchResponse",
    "SessionTruncateResponse",
    "SituationResponse",
    "SnapshotCreateResponse",
    "SnapshotStateResponse",
    "TuzhanDraftResponse",
    "UnlockListResponse",
]
