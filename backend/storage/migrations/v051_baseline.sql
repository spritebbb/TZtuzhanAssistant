CREATE TABLE IF NOT EXISTS aesthetic_preferences (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL,
    owner TEXT NOT NULL CHECK(owner IN ('user','assistant')),
    category TEXT NOT NULL CHECK(category IN ('color','style','motif','layout')),
    value TEXT NOT NULL, origin TEXT NOT NULL, source_type TEXT, source_id INTEGER,
    status TEXT NOT NULL DEFAULT 'active', UNIQUE(user_id,owner,category)
);
CREATE TABLE IF NOT EXISTS artifact_placements (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL, artifact_id INTEGER NOT NULL,
    slot TEXT NOT NULL DEFAULT 'room' CHECK(slot='room'), x REAL NOT NULL CHECK(x BETWEEN 0 AND 1),
    y REAL NOT NULL CHECK(y BETWEEN 0 AND 1), theme_version INTEGER NOT NULL DEFAULT 1 CHECK(theme_version=1),
    hidden INTEGER NOT NULL DEFAULT 0 CHECK(hidden IN (0,1)), UNIQUE(user_id,artifact_id)
);
CREATE TABLE IF NOT EXISTS users (
    user_id         TEXT PRIMARY KEY,
    affection       INTEGER NOT NULL DEFAULT 0,
    nickname_pref   TEXT,
    lover_confirm   INTEGER NOT NULL DEFAULT 0,
    first_chat_done INTEGER NOT NULL DEFAULT 0,
    last_chat_date  TEXT,
    last_batch_date TEXT,
    style_profile   TEXT,
    mood_value      INTEGER NOT NULL DEFAULT 60,
    mood_updated_at TEXT,
    trust           INTEGER,            -- P2-01 二维关系：信任 0-100（NULL=未迁移）
    intimacy        INTEGER             -- P2-01 二维关系：亲密 0-100
);
CREATE TABLE IF NOT EXISTS messages (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    role    TEXT NOT NULL,
    content TEXT NOT NULL,
    ts      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS long_memory (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    content TEXT NOT NULL,
    ts      TEXT NOT NULL,
    pinned  INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS manager_memories (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     TEXT NOT NULL,
    rid         INTEGER NOT NULL,          -- 内容 md5 截断（去重键，与向量 id 一致）
    content     TEXT NOT NULL,
    importance  REAL NOT NULL DEFAULT 0.5,
    created_at  TEXT NOT NULL,
    UNIQUE(user_id, rid)
);
CREATE INDEX IF NOT EXISTS idx_manager_memories_user
    ON manager_memories(user_id, created_at);
CREATE TABLE IF NOT EXISTS affection_log (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    delta   INTEGER NOT NULL,
    reason  TEXT NOT NULL,
    ts      TEXT NOT NULL,
    value   INTEGER
);
CREATE TABLE IF NOT EXISTS mood_log (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    value   INTEGER NOT NULL,
    ts      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS facts (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id            TEXT NOT NULL,
    content            TEXT NOT NULL,
    ts                 TEXT NOT NULL,
    source_type        TEXT NOT NULL DEFAULT 'legacy',
    source_message_ids TEXT NOT NULL DEFAULT '[]',
    confidence         REAL NOT NULL DEFAULT 0.5,
    verified_at        TEXT,
    expires_at         TEXT,
    pinned             INTEGER NOT NULL DEFAULT 0,
    surface_policy     TEXT NOT NULL DEFAULT 'normal',
    status             TEXT NOT NULL DEFAULT 'active',
    conflicts_with_fact_id INTEGER
);
CREATE TABLE IF NOT EXISTS user_meta (
    user_id          TEXT PRIMARY KEY,
    last_fact_msg_id INTEGER NOT NULL DEFAULT 0,
    last_profile_msg_id INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS kv_store (
    user_id TEXT NOT NULL,
    key     TEXT NOT NULL,
    value   TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (user_id, key)
);
CREATE TABLE IF NOT EXISTS important_dates (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    date    TEXT NOT NULL,     -- 'MM-DD'（如 '12-25'；无年份的每年一次）
    label   TEXT NOT NULL,     -- 事件名，如 '你的生日' / '我们认识的日子'
    kind    TEXT NOT NULL DEFAULT 'other',  -- birthday / anniversary / other
    year    INTEGER,           -- 有年份则存具体年份；无年份 NULL = 每年
    ts      TEXT NOT NULL,
    namespace TEXT NOT NULL DEFAULT 'user_real'  -- P1-05：user_real / character_fiction
);
CREATE TABLE IF NOT EXISTS stickers (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id  TEXT NOT NULL,    -- 收藏者（哪个用户发的）
    file     TEXT NOT NULL,    -- 本地缓存文件路径
    url      TEXT NOT NULL,    -- 原始图片 URL
    desc     TEXT NOT NULL DEFAULT '',  -- 视觉模型描述（用于话题匹配回发）
    emotion  TEXT NOT NULL DEFAULT '',  -- 情绪标签（逗号分隔，如"开心,可爱"）
    count    INTEGER NOT NULL DEFAULT 1, -- 该表情被看到/收藏的次数
    ts       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS user_profile (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id  TEXT NOT NULL,
    category TEXT NOT NULL,   -- basic / likes / dislikes / habits / personality / other
    content  TEXT NOT NULL,   -- 画像条目（如「喜欢下雨天」）
    source   TEXT NOT NULL DEFAULT 'llm',  -- 来源（llm / manual / date）
    status   TEXT NOT NULL DEFAULT 'active', -- v48 岗位二：active / archived（replace 演化不物理删）
    ts       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS profile_evolution_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    category TEXT NOT NULL,
    old_id INTEGER NOT NULL,
    old_content TEXT NOT NULL,
    new_id INTEGER,
    new_content TEXT,
    op TEXT NOT NULL,                -- v48 岗位二：replace（append-only 审计，演变轨迹）
    reason TEXT NOT NULL,
    decided_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS profile_evolution_user ON profile_evolution_log(user_id, id);
CREATE TABLE IF NOT EXISTS her_statements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    topic TEXT NOT NULL,            -- 岗位三：作息/饮食/研究所/过去/喜好/厌恶/立场/人际/其他
    content TEXT NOT NULL,          -- 自述原文摘录（不改写；LLM 只做提取不做改笔）
    message_id INTEGER,             -- 来源消息（溯源）
    status TEXT NOT NULL DEFAULT 'active',  -- active / resolved（矛盾已交付人格层演绎）
    conflict_group INTEGER,         -- 矛盾组号（同组=互相矛盾的陈述；NULL=无矛盾）
    namespace TEXT NOT NULL DEFAULT 'character_fiction',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_her_statements_user ON her_statements(user_id, status);
CREATE TABLE IF NOT EXISTS user_terms (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    TEXT NOT NULL,
    term       TEXT NOT NULL,   -- 口头禅/黑话词
    category   TEXT NOT NULL DEFAULT 'catchphrase',  -- catchphrase(口头禅) / slang(黑话)
    meaning    TEXT NOT NULL DEFAULT '',  -- 含义（黑话解释）
    count      INTEGER NOT NULL DEFAULT 1,  -- 出现次数
    first_seen TEXT NOT NULL,
    last_seen  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS user_style_map (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id  TEXT NOT NULL,
    situation TEXT NOT NULL,  -- 场景（如「对方倾诉烦恼时」「对方开玩笑时」）
    style    TEXT NOT NULL,   -- 该场景下对方的表达方式（如「喜欢用短句+省略号」）
    count    INTEGER NOT NULL DEFAULT 1,
    ts       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS diary (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    date    TEXT NOT NULL,       -- 日期 YYYY-MM-DD
    content TEXT NOT NULL,       -- 日记正文（菟菚视角）
    mood    TEXT NOT NULL DEFAULT '',  -- 当天心情标签
    ts      TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_diary_user_date ON diary(user_id, date);
CREATE TABLE IF NOT EXISTS research_reports (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    period  TEXT NOT NULL,       -- 覆盖区间，如 2026-08-29~2026-09-04
    title   TEXT NOT NULL,
    content TEXT NOT NULL,
    ts      TEXT NOT NULL,
    UNIQUE(user_id, period)
);
-- 约定/承诺（C6 约定与跟进）：双方明确许下的事 + 该跟进的日子
CREATE TABLE IF NOT EXISTS promises (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    TEXT NOT NULL,
    content    TEXT NOT NULL,               -- 约定内容（一句短话）
    follow_up  TEXT NOT NULL DEFAULT '',    -- 该跟进的日子 YYYY-MM-DD，空=未明确时间
    status     TEXT NOT NULL DEFAULT 'open',  -- open / done / cancelled / expired
    source     TEXT NOT NULL DEFAULT '',    -- 来源对话片段（溯源）
    created_at TEXT NOT NULL,
    done_at    TEXT,
    owner      TEXT NOT NULL DEFAULT 'user',   -- P2-03：谁许下的（user/assistant），旧行=user
    due_at     TEXT,                           -- 到期（可空；空不自动失约）
    action_kind TEXT,                          -- 可执行动作类别；空=纯叙事约定
    namespace  TEXT NOT NULL DEFAULT 'user_real',  -- 角色虚构约定标 character_fiction
    source_message_id INTEGER,
    promise_hash TEXT                          -- NFKC→lower→去标点→压空白 后 sha256
);
-- token 用量（D5 成本面板）：每次 LLM 调用一行
CREATE TABLE IF NOT EXISTS usage_log (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id           TEXT NOT NULL,
    channel           TEXT NOT NULL,         -- reply / chat / perception / tool
    model             TEXT NOT NULL DEFAULT '',
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    estimated         INTEGER NOT NULL DEFAULT 0,  -- 1=本地估算（端点未返回 usage）
    ts                TEXT NOT NULL
);
-- 结构化事实记忆（五元组：主体-谓词-客体-类型），方向 C
CREATE TABLE IF NOT EXISTS triples (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     TEXT NOT NULL,
    subject     TEXT NOT NULL,
    subject_type TEXT NOT NULL DEFAULT 'person',
    predicate   TEXT NOT NULL,
    object      TEXT NOT NULL,
    object_type TEXT NOT NULL DEFAULT 'item',
    source_msg  TEXT NOT NULL DEFAULT '',   -- 来源消息片段（溯源用）
    created_at  TEXT NOT NULL
);
-- 任务/目标追踪（对标 Harness 的 goal + todo 系统）
CREATE TABLE IF NOT EXISTS tasks (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      TEXT NOT NULL,
    content      TEXT NOT NULL,               -- 任务描述（目标）
    status       TEXT NOT NULL DEFAULT 'pending',  -- pending / in_progress / completed / blocked
    phase        TEXT NOT NULL DEFAULT '',    -- 分组/阶段标签（如 v3）
    priority     TEXT NOT NULL DEFAULT 'P1',  -- P0 / P1 / P2 / P3
    progress     TEXT NOT NULL DEFAULT '',    -- 进度说明/备注
    blocked_reason TEXT NOT NULL DEFAULT '',  -- 受阻原因（status=blocked 时填写）
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    completed_at TEXT
);
CREATE TABLE IF NOT EXISTS kb_documents (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     TEXT NOT NULL,
    filename    TEXT NOT NULL,    -- 原始文件名（展示用）
    stored_path TEXT NOT NULL,    -- 落盘路径（data/documents/ 下）
    format      TEXT NOT NULL,    -- pdf / txt / md
    size_bytes  INTEGER NOT NULL DEFAULT 0,
    chunk_count INTEGER NOT NULL DEFAULT 0,
    ts          TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS kb_chunks (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    doc_id  INTEGER NOT NULL,     -- 对应 kb_documents.id
    seq     INTEGER NOT NULL,     -- 文档内分块序号
    text    TEXT NOT NULL,
    ts      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_kb_docs_user ON kb_documents(user_id);
CREATE INDEX IF NOT EXISTS idx_kb_chunks_doc ON kb_chunks(user_id, doc_id);
-- P3-02C 知识内化：角色观点与来源片段分表，绝不写入用户事实。
CREATE TABLE IF NOT EXISTS knowledge_opinions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    document_id INTEGER NOT NULL,
    stance TEXT NOT NULL,
    opinion_hash TEXT NOT NULL,
    origin TEXT NOT NULL,             -- assistant / user
    confidence REAL NOT NULL DEFAULT 0.5,
    version INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'active', -- active / revoked / superseded
    superseded_by INTEGER,            -- v47 岗位一：被哪条新观点取代（演化链，不物理删）
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (user_id, document_id, opinion_hash)
);
CREATE TABLE IF NOT EXISTS knowledge_opinion_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    new_opinion_id INTEGER NOT NULL,  -- 决策时的新观点（corroborate 时为佐证目标）
    target_opinion_id INTEGER,        -- corroborate/supersede 的对象；add 为 NULL
    action TEXT NOT NULL,             -- add / supersede / corroborate（append-only 审计）
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS knowledge_opinion_sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    opinion_id INTEGER NOT NULL,
    chunk_id INTEGER NOT NULL,
    start_offset INTEGER NOT NULL DEFAULT 0,
    end_offset INTEGER NOT NULL DEFAULT 0,
    source_hash TEXT NOT NULL,
    UNIQUE (user_id, opinion_id, chunk_id, start_offset, end_offset)
);
CREATE INDEX IF NOT EXISTS idx_knowledge_opinions_user
    ON knowledge_opinions(user_id, document_id, status);
CREATE INDEX IF NOT EXISTS idx_knowledge_opinion_sources
    ON knowledge_opinion_sources(user_id, opinion_id);
-- L16 可选择共享：默认一切隔离，只有用户明确"分享给某角色"才建 grant（首期只读）。
CREATE TABLE IF NOT EXISTS shared_resources (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       TEXT NOT NULL,          -- owner 命名空间（persona scoped user id）
    resource_type TEXT NOT NULL,          -- kb_document / artifact / writing / list
    resource_id   INTEGER NOT NULL,
    created_at    TEXT NOT NULL,
    revoked_at    TEXT,
    version       INTEGER NOT NULL DEFAULT 1,
    UNIQUE (user_id, resource_type, resource_id)
);
CREATE TABLE IF NOT EXISTS resource_grants (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       TEXT NOT NULL,
    resource_id   INTEGER NOT NULL,       -- 对应 shared_resources.id
    grantee_scope TEXT NOT NULL,          -- 被授权人格命名空间（persona scoped user id）
    permission    TEXT NOT NULL DEFAULT 'read',
    created_at    TEXT NOT NULL,
    revoked_at    TEXT,
    UNIQUE (resource_id, grantee_scope, permission)
);
CREATE INDEX IF NOT EXISTS idx_shared_resources_user
    ON shared_resources(user_id, resource_type, resource_id);
CREATE INDEX IF NOT EXISTS idx_resource_grants_resource
    ON resource_grants(resource_id, grantee_scope);
-- P3-05A 演化日志：白名单参数小步演化，可撤销、重算（撤销重放不覆盖历史）。
CREATE TABLE IF NOT EXISTS persona_evolution_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         TEXT NOT NULL,
    source_event_id INTEGER,               -- 来源关系事件（源删偏移失效）
    parameter       TEXT NOT NULL,         -- 仅限 WHITELIST 表达层三参数
    old             REAL NOT NULL,
    new             REAL NOT NULL,
    delta           REAL NOT NULL,
    rule_version    INTEGER NOT NULL DEFAULT 1,
    reason          TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    reverted_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_evolution_user_param
    ON persona_evolution_log(user_id, parameter, id);
-- §17.2 学习管线：三类候选确认状态机（模型只能提候选，确认权在用户）。
CREATE TABLE IF NOT EXISTS learning_candidates (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id           TEXT NOT NULL,
    type              TEXT NOT NULL,     -- expression_preference / glossary / behavior_feedback
    value_json        TEXT NOT NULL,
    value_key         TEXT NOT NULL,     -- 去重键（type + 规范化 value）
    source_message_id INTEGER,           -- 本人格真实消息（恢复时清空）
    confidence        REAL NOT NULL DEFAULT 0.5,
    status            TEXT NOT NULL DEFAULT 'candidate', -- candidate/active/revoked/expired
    created_at        TEXT NOT NULL,
    expires_at        TEXT NOT NULL,
    reviewed_at       TEXT,
    rule_version      INTEGER NOT NULL DEFAULT 1,
    UNIQUE (user_id, value_key, status)
);
CREATE INDEX IF NOT EXISTS idx_learning_user_status
    ON learning_candidates(user_id, status, id);
-- 监控 Agent：网页/订阅变化监视（只存 URL 与内容哈希，不存网页正文）。
CREATE TABLE IF NOT EXISTS watches (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         TEXT NOT NULL,
    url             TEXT NOT NULL,
    label           TEXT NOT NULL DEFAULT '',
    interval_minutes INTEGER NOT NULL DEFAULT 360,
    last_checked_at TEXT,
    last_hash       TEXT NOT NULL DEFAULT '',
    last_notified_hash TEXT NOT NULL DEFAULT '',
    last_changed_at TEXT,
    status          TEXT NOT NULL DEFAULT 'active',   -- active / paused
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    UNIQUE (user_id, url)
);
CREATE INDEX IF NOT EXISTS idx_watches_user ON watches(user_id, status);
-- P3-05B 本地质量统计：仅聚合计数（无正文），默认本地、可关可清、不入关系包。
CREATE TABLE IF NOT EXISTS experience_metrics (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    TEXT NOT NULL,
    kind       TEXT NOT NULL,   -- rule_failure / repetition / source_pick（延迟与事件流归 telemetry）
    value      TEXT NOT NULL,   -- 档位或对象名（≤120 字，不含聊天正文）
    count      INTEGER NOT NULL DEFAULT 1,
    day        TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (user_id, kind, value, day)
);
-- 38项#22 兴趣源：用户授权的外部信息主题（ feeds=授权清单，items=拉取的素材，
-- 出牌置 used_at；两者均可由用户重新授权/重新拉取重建，不进关系包）。
CREATE TABLE IF NOT EXISTS interest_feeds (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     TEXT NOT NULL,
    keywords    TEXT NOT NULL,          -- 检索关键词（如「星穹铁道 版本资讯」）
    label       TEXT NOT NULL DEFAULT '', -- 展示名（设置页/导出用）
    enabled     INTEGER NOT NULL DEFAULT 1,
    last_pull_at TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    UNIQUE (user_id, keywords)
);
CREATE TABLE IF NOT EXISTS interest_feed_items (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     TEXT NOT NULL,
    feed_id     INTEGER NOT NULL,
    content     TEXT NOT NULL,          -- LLM 压缩后的一条素材（≤80 字）
    created_at  TEXT NOT NULL,
    used_at     TEXT,                   -- 主动分享出牌后置位；NULL=未用
    FOREIGN KEY (feed_id) REFERENCES interest_feeds(id)
);
CREATE INDEX IF NOT EXISTS idx_feed_items_unused
    ON interest_feed_items(user_id, used_at);
-- D3 共同活动：通用活动壳，首期落地「共读」。
CREATE TABLE IF NOT EXISTS activities (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      TEXT NOT NULL,
    kind         TEXT NOT NULL DEFAULT 'reading',
    document_id  INTEGER NOT NULL,   -- focus 类型用 0 作哨兵（无文档）
    title        TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'active',  -- active / paused / completed / cancelled
    position     INTEGER NOT NULL DEFAULT 0,
    planned_minutes INTEGER,          -- M3.2 focus：计划时长（25/50）
    remaining_seconds INTEGER,        -- M3.2 focus：暂停时结算的剩余秒数
    ends_at      TEXT,                -- M3.2 focus：进行中时的预计结束时刻
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    completed_at TEXT
);
CREATE TABLE IF NOT EXISTS activity_notes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     TEXT NOT NULL,
    activity_id INTEGER NOT NULL,
    position    INTEGER NOT NULL,
    content     TEXT NOT NULL,
    ts          TEXT NOT NULL,
    UNIQUE(activity_id, position)
);
CREATE INDEX IF NOT EXISTS idx_activities_user_status
    ON activities(user_id, status, updated_at);
CREATE INDEX IF NOT EXISTS idx_activity_notes_activity
    ON activity_notes(user_id, activity_id, position);
-- Sprint 3 共读 2.0：双方观点按角色分开保存，模型观点不得冒充用户观点。
CREATE TABLE IF NOT EXISTS activity_viewpoints (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     TEXT NOT NULL,
    activity_id INTEGER NOT NULL,
    role        TEXT NOT NULL,      -- user / tuzhan / shared
    position    INTEGER NOT NULL,   -- 针对哪一段（-1 表示全书整体）
    content     TEXT NOT NULL,
    ts          TEXT NOT NULL,
    UNIQUE(activity_id, role, position)
);
CREATE INDEX IF NOT EXISTS idx_activity_viewpoints_activity
    ON activity_viewpoints(user_id, activity_id);
-- M3.3 共同目标：活动壳负责生命周期，目标表保存动机、下一步与陪伴偏好。
CREATE TABLE IF NOT EXISTS activity_goals (
    activity_id  INTEGER PRIMARY KEY,
    user_id      TEXT NOT NULL,
    motivation   TEXT NOT NULL DEFAULT '',
    next_step    TEXT NOT NULL DEFAULT '',
    support_mode TEXT NOT NULL DEFAULT 'companion', -- companion / reminder
    reminder_at  TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS goal_progress (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     TEXT NOT NULL,
    activity_id INTEGER NOT NULL,
    content     TEXT NOT NULL,
    percent     INTEGER,
    next_step   TEXT NOT NULL DEFAULT '',
    ts          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_activity_goals_user
    ON activity_goals(user_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_goal_progress_activity
    ON goal_progress(user_id, activity_id, ts);
-- M3.4 共同创作：活动壳负责生命周期，开头设定与轮流正文保存在专属侧表。
-- 虚构隔离：故事正文只存这里，不进会话历史与记忆提炼；进 prompt 的唯一
-- 通道是 cowriting.cowriting_context 的虚构声明门控注入。
CREATE TABLE IF NOT EXISTS activity_writings (
    activity_id  INTEGER PRIMARY KEY,
    user_id      TEXT NOT NULL,
    premise      TEXT NOT NULL DEFAULT '',   -- 开头设定（题材/世界观一句话）
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS writing_turns (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     TEXT NOT NULL,
    activity_id INTEGER NOT NULL,
    author      TEXT NOT NULL,      -- user / tuzhan
    content     TEXT NOT NULL,
    ts          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_writing_turns_activity
    ON writing_turns(user_id, activity_id, id);
-- 酒馆同玩：一局结束后的剧情沉淀。剧情是「真回忆」（用户拍板 2026-09-14）：
-- 摘要同时写入长期记忆供 recall 检索；本表保存忠实原文，供回忆注入与追溯。
CREATE TABLE IF NOT EXISTS tavern_sessions (
    id          TEXT PRIMARY KEY,
    user_id     TEXT NOT NULL,
    card_name   TEXT NOT NULL DEFAULT '',
    summary     TEXT NOT NULL DEFAULT '',
    turns_json  TEXT NOT NULL DEFAULT '[]',
    played_at   TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tavern_sessions_user
    ON tavern_sessions(user_id, played_at);
-- D9 局势档案：每人格一行的恒定世界快照（派生态，重编译可重建，不进关系包导出）。
-- state_json 六节 + LLM 压缩段；turn_count 为距上次更新的轮数（触发每10轮刷新）。
CREATE TABLE IF NOT EXISTS situation_files (
    user_id        TEXT PRIMARY KEY,
    format_version INTEGER NOT NULL,
    state_json     TEXT NOT NULL,
    char_budget    INTEGER NOT NULL DEFAULT 5000,
    last_event_id  INTEGER,
    turn_count     INTEGER NOT NULL DEFAULT 0,
    updated_at     TEXT NOT NULL,
    recompiled_at  TEXT
);
-- L12-L14 远程三层骨架已于 2026-09-30 归档删除（tag archive/remote-skeleton-l12-l14）。
-- 老库中残存的 channel_bindings/channel_inbox/channel_outbox/devices/
-- push_subscriptions/auth_sessions 表为无害孤儿，不再读写。
-- P3-03 本地声纹（GPT-SoVITS）：人格→模型绑定与素材清单。
-- 素材本体在加密工作区，voice_manifests 只存清单；两者均为运行资产不进关系导出。
CREATE TABLE IF NOT EXISTS voice_manifests (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    path         TEXT NOT NULL,               -- 加密工作区内的参考音频相对路径
    text         TEXT NOT NULL DEFAULT '',    -- 参考音频的标注文本（prompt_text）
    lang         TEXT NOT NULL DEFAULT 'zh',
    sha256       TEXT NOT NULL DEFAULT '',
    duration_sec REAL NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS voice_profiles (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    persona_id            TEXT NOT NULL,
    provider_version      TEXT NOT NULL,      -- 协商固定：实际安装 commit/版本
    model_hash            TEXT NOT NULL DEFAULT '',
    reference_manifest_id INTEGER,
    enabled               INTEGER NOT NULL DEFAULT 1,
    created_at            TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_voice_profiles_persona ON voice_profiles(persona_id, enabled);
-- M3.4 共同清单（歌单/书单）：活动壳负责生命周期，清单类型与条目在专属侧表。
CREATE TABLE IF NOT EXISTS activity_lists (
    activity_id  INTEGER PRIMARY KEY,
    user_id      TEXT NOT NULL,
    list_kind    TEXT NOT NULL DEFAULT 'song',   -- song / book
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS list_items (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     TEXT NOT NULL,
    activity_id INTEGER NOT NULL,
    title       TEXT NOT NULL,
    creator     TEXT NOT NULL DEFAULT '',
    note        TEXT NOT NULL DEFAULT '',
    added_by    TEXT NOT NULL DEFAULT 'user',    -- user / tuzhan
    ts          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_list_items_activity
    ON list_items(user_id, activity_id, id);
-- M8「写给未来的我们」：用户亲手写的未来信件。正文是唯一的私密内容，
-- 锁定态（sealed 且条件未达成）绝不离开后端；ready 由查询时按条件确定性计算。
CREATE TABLE IF NOT EXISTS future_letters (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       TEXT NOT NULL,
    title         TEXT NOT NULL DEFAULT '',
    body          TEXT NOT NULL,                   -- 正文：锁定态任何接口都不返回
    unlock_type   TEXT NOT NULL,                   -- date / goal / event
    unlock_at     TEXT,                            -- date：到达时刻（必须晚于创建时间）
    goal_id       INTEGER,                         -- goal：activities.id（kind='goal'）
    event_type    TEXT,                            -- event：完成/修复类事件白名单
    status        TEXT NOT NULL DEFAULT 'sealed',  -- sealed / opened（ready 是计算态不落状态列）
    unlocked_at   TEXT,                            -- 条件达成落账时间（惰性写、幂等）
    unlocked_by_event_id INTEGER,                  -- event 类型首次匹配的关系事件 id
    opened_at     TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_future_letters_user
    ON future_letters(user_id, status, id);
-- M2 前置最小版：关系事件事实层。本切片只写 reading_finished，
-- 后续事件类型、pending_thoughts 与 Narrative Planner 按 Sprint 2 扩展。
CREATE TABLE IF NOT EXISTS relationship_events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      TEXT NOT NULL,
    event_type   TEXT NOT NULL,      -- 首批：reading_finished
    source_type  TEXT NOT NULL,      -- 来源表：activity / promise / important_date / fact
    source_id    INTEGER NOT NULL,
    subject      TEXT NOT NULL DEFAULT '',
    object       TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    confidence   REAL NOT NULL DEFAULT 1.0,
    privacy      TEXT NOT NULL DEFAULT 'normal',  -- normal / sensitive / ephemeral / never_surface
    occurred_at  TEXT NOT NULL,
    expires_at   TEXT,
    status       TEXT NOT NULL DEFAULT 'active',  -- active / corrected / forgotten / archived
    created_at   TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_relationship_events_idem
    ON relationship_events(user_id, event_type, source_id) WHERE status = 'active';
-- M8 第二垂直切片：30/100/365 天关系快照。确定性汇编真实持久数据（不调用
-- LLM），用户显式创建/删除、绝不自动再生；UNIQUE(user_id, snapshot_days)
-- 保证每个里程碑至多一页。
CREATE TABLE IF NOT EXISTS relationship_snapshots (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id             TEXT NOT NULL,
    snapshot_days       INTEGER NOT NULL,              -- 30 / 100 / 365
    start_date          TEXT NOT NULL,                 -- 关系起点（最早 user 消息的本地日期）
    cutoff_date         TEXT NOT NULL,                 -- start_date + snapshot_days - 1
    generated_at        TEXT NOT NULL,                 -- 快照整理时刻
    source_manifest_json TEXT NOT NULL DEFAULT '{}',   -- 来源清单（type/id/date + counts/omitted）
    rendered_markdown   TEXT NOT NULL,                 -- 模板化正文（只来自真实行）
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    UNIQUE(user_id, snapshot_days)
);
CREATE INDEX IF NOT EXISTS idx_relationship_snapshots_user
    ON relationship_snapshots(user_id, snapshot_days);
-- M8 第三垂直切片：双视角叙事。同一件真实经历，用户与菟菚各自保留一段解释，
-- 并存不合并；菟菚视角默认由 LLM 基于锚点真实记录生成草稿、经用户确认落库，
-- 也可由用户代填（origin 标记来源）。锚点可空（自由主题）；有锚点时取其
-- 真实记录作生成素材并用于展示跳转，锚点 id 属展示性快照，不参与导出重映射。
CREATE TABLE IF NOT EXISTS dual_perspectives (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id            TEXT NOT NULL,
    title              TEXT NOT NULL,               -- 经历标题（用户起名）
    source_type        TEXT,                        -- event / diary / activity / artifact / free
    source_id          INTEGER,                     -- 锚点 id（free 为 NULL）
    source_date        TEXT,                        -- 锚点日期快照（展示用）
    source_label       TEXT NOT NULL DEFAULT '',    -- 锚点摘要快照（展示与取材说明）
    user_view          TEXT NOT NULL DEFAULT '',
    tuzhan_view        TEXT NOT NULL DEFAULT '',
    tuzhan_view_origin TEXT NOT NULL DEFAULT 'user',  -- llm / user
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_dual_perspectives_user
    ON dual_perspectives(user_id, id);
-- M8.7「不同版本的我们」：用户显式创建的关系版本检查点。snapshot_json 只保存
-- 当时的结构化状态、行为帧白名单与记录计数（format_version=1），绝不保存消息
-- 原文、事实正文、事件 payload 或日记/产物内容；一经创建不可修改，只可删除。
CREATE TABLE IF NOT EXISTS relationship_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    label TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    schema_version INTEGER NOT NULL,
    snapshot_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_relationship_versions_user
    ON relationship_versions(user_id, captured_at, id);
-- M5 未完成心事：想问但时机不对、想确认的事；只能携带叙事素材，不能带可执行指令。
CREATE TABLE IF NOT EXISTS pending_thoughts (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id        TEXT NOT NULL,
    kind           TEXT NOT NULL,     -- resume_reading / confirm_memory
    source_type    TEXT NOT NULL,     -- activity / fact
    source_id      INTEGER NOT NULL,
    content        TEXT NOT NULL,     -- 叙事素材（她惦记的事，自然语言）
    earliest_at    TEXT NOT NULL,     -- 最早可表达时间（Narrative Planner 门控）
    expires_at     TEXT,              -- 过期即放弃
    priority       INTEGER NOT NULL DEFAULT 5,  -- 1-9，小=优先
    max_attempts   INTEGER NOT NULL DEFAULT 2,
    attempts       INTEGER NOT NULL DEFAULT 0,
    last_attempt_at TEXT,
    status         TEXT NOT NULL DEFAULT 'pending',  -- pending / expressed / dismissed
    created_at     TEXT NOT NULL,
    UNIQUE(user_id, kind, source_id)
);
CREATE INDEX IF NOT EXISTS idx_pending_thoughts_user
    ON pending_thoughts(user_id, status, earliest_at);
-- M2 前置最小版：可保存的共同产物（首批：共读共同书摘）。
CREATE TABLE IF NOT EXISTS artifacts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       TEXT NOT NULL,
    artifact_type TEXT NOT NULL,     -- 首批：book_summary
    source_type   TEXT NOT NULL,
    source_id     INTEGER NOT NULL,
    title         TEXT NOT NULL,
    content       TEXT NOT NULL,
    version       INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'active',
    UNIQUE (user_id, artifact_type, source_id)
);
-- C4 好感度玩法闭环：解锁时刻（阈值跨越/彩蛋）队列与收集
CREATE TABLE IF NOT EXISTS unlocks (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      TEXT NOT NULL,
    key          TEXT NOT NULL,     -- UNLOCK_DEFS.key（如 stage_lover / easter_streak7）
    kind         TEXT NOT NULL,     -- stage / bond / easter
    title        TEXT NOT NULL,
    anchors      TEXT NOT NULL,     -- JSON 数组：内容锚点（注入 LLM 的要点）
    enqueued_at  TEXT NOT NULL,
    delivered_at TEXT,              -- NULL = 待说出口（pending）
    content      TEXT,              -- 说出口那轮她说的话（摘要）
    UNIQUE (user_id, key)           -- 同 key 一生只解锁一次
);
CREATE INDEX IF NOT EXISTS idx_unlocks_user ON unlocks(user_id, delivered_at);
-- P1-02 语境注册表生命周期：按成功提交的 turn 记 sticky/cooldown（运行态，
-- 不导出；user_id 已含人格 scope，天然按人格隔离）。
CREATE TABLE IF NOT EXISTS context_lifecycle (
    user_id            TEXT NOT NULL,
    entry_id           TEXT NOT NULL,
    last_committed_turn INTEGER NOT NULL,
    sticky_until_turn  INTEGER NOT NULL,
    cooldown_until_turn INTEGER NOT NULL,
    updated_at         TEXT NOT NULL,
    PRIMARY KEY (user_id, entry_id)
);
-- P1-04 角色虚构生活事件：结构化、确定性生成（character_fiction 命名空间，
-- 与双方真实关系事件严格分离）。唯一 (user_id, block_id, occurrence, kind)。
CREATE TABLE IF NOT EXISTS character_life_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    block_id TEXT NOT NULL,
    occurrence TEXT NOT NULL,          -- 发生粒度锚（本地日期或 UTC 周期键）
    kind TEXT NOT NULL,                -- daily_life / block_change
    payload_json TEXT NOT NULL,
    namespace TEXT NOT NULL DEFAULT 'character_fiction',
    occurred_at TEXT NOT NULL,         -- 事件发生在哪个时刻（补算保留真实时刻）
    computed_at TEXT NOT NULL,         -- 实际计算时刻（迟到补算不冒充在线观察）
    UNIQUE (user_id, block_id, occurrence, kind)
);
CREATE INDEX IF NOT EXISTS idx_life_events_user ON character_life_events(user_id, occurred_at);
-- P1-04 后台任务持久认领（JOB-1）：scope/job/period 唯一，租约 CAS 防跨进程
-- 双跑；运行态记录，不随 E03 导出，reset 清理。
CREATE TABLE IF NOT EXISTS job_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope_key TEXT NOT NULL,
    job_key TEXT NOT NULL,
    period_start TEXT NOT NULL,        -- UTC 周期键（整点 ISO）
    status TEXT NOT NULL,              -- pending/running/succeeded/failed/cancelled
    lease_owner TEXT,
    lease_until TEXT,
    attempt INTEGER NOT NULL DEFAULT 0,
    next_retry TEXT,
    finished_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (scope_key, job_key, period_start)
);
-- P2-01 关系二维事件账本：唯一 (user_id, event_id, rule_id)，幂等入账，
-- reverted_at 标记撤销；进入 E03 关系状态类别与 reset 清单。
CREATE TABLE IF NOT EXISTS relationship_dimension_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    event_id INTEGER NOT NULL,
    rule_id TEXT NOT NULL,
    trust_delta INTEGER NOT NULL DEFAULT 0,
    intimacy_delta INTEGER NOT NULL DEFAULT 0,
    occurred_at TEXT NOT NULL,
    reverted_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_dim_ledger_unique
    ON relationship_dimension_ledger(user_id, event_id, rule_id);
-- L03 关系气质证据：唯一 user/event/style；只吃明确事件，90 天窗+30 天半衰期
-- 由 derive_style 现算，不存派生分数。reset 清空，LC-1 长期关系类别导出。
CREATE TABLE IF NOT EXISTS relationship_style_evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    event_id INTEGER NOT NULL,
    style TEXT NOT NULL,               -- companion/playful/confidant/growth/romantic
    weight REAL NOT NULL DEFAULT 1.0,
    occurred_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_style_evidence_unique
    ON relationship_style_evidence(user_id, event_id, style);
CREATE INDEX IF NOT EXISTS idx_style_evidence_user
    ON relationship_style_evidence(user_id, occurred_at);
-- G01 记忆显著度：policy 一条事实一条（shadow 记录分层，不改写 facts）；
-- annotations 她的事实视角侧表；first_occurrences 初历标记（topic_key 规范化唯一）。
-- 三表全部 reset 清空 + LC-1 记忆类别导出。
CREATE TABLE IF NOT EXISTS memory_policy (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    fact_id INTEGER NOT NULL,
    tier TEXT NOT NULL DEFAULT 'short',   -- short / long / legacy
    score INTEGER NOT NULL DEFAULT 0,
    score_version INTEGER NOT NULL DEFAULT 1,
    explicit_importance INTEGER NOT NULL DEFAULT 0,
    relationship_anchor INTEGER NOT NULL DEFAULT 0,
    distinct_days INTEGER NOT NULL DEFAULT 0,
    first_event INTEGER NOT NULL DEFAULT 0,
    legacy INTEGER NOT NULL DEFAULT 0,
    source_message_ids TEXT NOT NULL DEFAULT '[]',
    first_observed_at TEXT,
    review_at TEXT,
    updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_memory_policy_unique
    ON memory_policy(user_id, fact_id);
CREATE TABLE IF NOT EXISTS memory_annotations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    fact_id INTEGER NOT NULL,
    role TEXT NOT NULL DEFAULT 'assistant',
    emotion TEXT NOT NULL DEFAULT '',
    viewpoint TEXT NOT NULL DEFAULT '',
    origin TEXT NOT NULL DEFAULT 'observed',   -- observed / user_teaching / inference
    confidence REAL NOT NULL DEFAULT 0.7,
    source_event_id INTEGER,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))  -- P3-11：与全库本地时间系一致
);
CREATE INDEX IF NOT EXISTS idx_memory_annotations_fact
    ON memory_annotations(user_id, fact_id);
CREATE TABLE IF NOT EXISTS first_occurrences (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    topic_key TEXT NOT NULL,
    source_event_id INTEGER,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),  -- P3-11
    UNIQUE (user_id, event_type, topic_key)
);
-- F01 问候变体冷却（runtime，不导出）：同一变体 7 天冷却，记录上次使用的
-- 素材来源 id 便于审计；变体资源本身在人格切片目录，不在库里。
CREATE TABLE IF NOT EXISTS greeting_variant_usage (
    user_id        TEXT NOT NULL,
    variant_id     TEXT NOT NULL,
    last_used_at   TEXT NOT NULL,
    last_source_id TEXT,
    PRIMARY KEY (user_id, variant_id)
);
-- G03 悬念/开放问题：用户明确要求「有结果告诉我」的事；7 天到期、最多 2 次
-- 复查、间隔 24h；last_evidence_hash 只存证据条目规范化哈希，不存模型叙述。
CREATE TABLE IF NOT EXISTS open_questions (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id            TEXT NOT NULL,
    source_message_id  INTEGER,
    topic              TEXT NOT NULL,
    topic_key          TEXT NOT NULL,           -- 规范化主题（同主题幂等）
    status             TEXT NOT NULL DEFAULT 'open',  -- open/researching/resolved/dismissed/expired
    next_check_at      TEXT,
    expires_at         TEXT NOT NULL,
    attempts           INTEGER NOT NULL DEFAULT 0,
    last_evidence_hash TEXT,
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_open_questions_user
    ON open_questions(user_id, status, next_check_at);
-- G04 她的求助/愿望：亲密与信任双门槛达标时，她偶尔请对方帮个小忙
-- （挑歌/挑书）。候选经主动仲裁投递，24h 未回应过期不再问；接受只写
-- 角色虚构产物，与现实承诺账分离。
CREATE TABLE IF NOT EXISTS companion_requests (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id             TEXT NOT NULL,
    life_event_id       INTEGER,
    kind                TEXT NOT NULL,           -- song_choice / book_choice
    status              TEXT NOT NULL DEFAULT 'candidate',  -- candidate/offered/accepted/declined/expired
    offered_at          TEXT,
    expires_at          TEXT,
    response_message_id INTEGER,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_companion_requests_user
    ON companion_requests(user_id, status);
-- F03 心事注入回执（runtime，不导出）：记录某轮把哪条心事作为语境选中
-- （selected）或确认被采用（committed）；唯一三元组，不存模型全文。
CREATE TABLE IF NOT EXISTS thought_context_receipts (
    user_id    TEXT NOT NULL,
    thought_id INTEGER NOT NULL,
    turn_id    INTEGER NOT NULL,
    status     TEXT NOT NULL DEFAULT 'selected',  -- selected / committed
    created_at TEXT NOT NULL,
    PRIMARY KEY (user_id, thought_id, turn_id)
);
-- L04 幽默记忆（runtime，不导出）：逐次使用/反馈明细。状态由明确反馈推导
-- （7 天内 ≥2 次 positive → approved；负反馈优先 → retired），有效偏好仍由
-- user_terms 承载并随关系包导出，本表只做冷却与授权判定。
CREATE TABLE IF NOT EXISTS humor_usage (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id        TEXT NOT NULL,
    term_id        INTEGER NOT NULL,
    source_turn_id INTEGER,
    reaction       TEXT NOT NULL DEFAULT 'unknown',  -- positive / negative / unknown
    last_used_at   TEXT,
    blocked_until  TEXT,
    status         TEXT NOT NULL DEFAULT 'candidate',  -- candidate / approved / retired
    created_at     TEXT NOT NULL,
    UNIQUE (user_id, term_id, source_turn_id)
);
CREATE INDEX IF NOT EXISTS idx_humor_usage_user
    ON humor_usage(user_id, term_id);
-- F02 素材互通（LC-1）：产物 → 真实来源的引用边。方向明确、无限递归禁止；
-- 源消失即删边，下游不可再引用。owner_type/source_type 均为封闭白名单。
CREATE TABLE IF NOT EXISTS source_links (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id        TEXT NOT NULL,
    owner_type     TEXT NOT NULL,   -- diary / research / promise / artifact
    owner_id       INTEGER NOT NULL,
    source_type    TEXT NOT NULL,   -- event / activity / fact / knowledge / character_life
    source_id      INTEGER NOT NULL,
    source_version TEXT NOT NULL DEFAULT '',
    created_at     TEXT NOT NULL,
    UNIQUE (user_id, owner_type, owner_id, source_type, source_id)
);
CREATE INDEX IF NOT EXISTS idx_source_links_owner
    ON source_links(user_id, owner_type, owner_id);
CREATE INDEX IF NOT EXISTS idx_source_links_source
    ON source_links(user_id, source_type, source_id);
-- F04 专注收尾投递箱：完成事件先写，收尾消息在同事务入箱，后台重试 ≤2 次，
-- delivery_id 去重；用户发起的活动闭环，不占每日主动额度（语义保留）。
CREATE TABLE IF NOT EXISTS wrapup_outbox (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id        TEXT NOT NULL,
    activity_id    INTEGER NOT NULL,
    status         TEXT NOT NULL DEFAULT 'pending',  -- pending / sent / failed / cancelled
    candidate_text TEXT NOT NULL DEFAULT '',
    attempt        INTEGER NOT NULL DEFAULT 0,
    next_retry     TEXT,
    delivery_id    TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    UNIQUE (user_id, activity_id)
);
-- F05 共读方案 C：阅读地图与书签解锁。segments 只建空框架（按文档文本稳定
-- 切分），bookmarks 由用户确认后才算数；finish 是唯一解锁事件。
CREATE TABLE IF NOT EXISTS reading_segments (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id        TEXT NOT NULL,
    activity_id    INTEGER NOT NULL,
    segment_index  INTEGER NOT NULL,
    source_start   INTEGER NOT NULL DEFAULT 0,
    source_end     INTEGER NOT NULL DEFAULT 0,
    source_hash    TEXT NOT NULL DEFAULT '',
    title          TEXT NOT NULL DEFAULT '',
    status         TEXT NOT NULL DEFAULT 'locked',  -- locked/current/read/legacy_position
    completed_at   TEXT,
    UNIQUE (user_id, activity_id, segment_index)
);
CREATE TABLE IF NOT EXISTS reading_bookmarks (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id        TEXT NOT NULL,
    segment_id     INTEGER NOT NULL,
    origin         TEXT NOT NULL DEFAULT 'user',    -- user / tuzhan_draft
    user_view      TEXT NOT NULL DEFAULT '',
    tuzhan_view    TEXT NOT NULL DEFAULT '',
    summary        TEXT NOT NULL DEFAULT '',
    status         TEXT NOT NULL DEFAULT 'empty',   -- empty / draft / confirmed
    source_version TEXT NOT NULL DEFAULT '',
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    UNIQUE (user_id, segment_id)
);
-- F06 活动草稿确认回执（runtime，不导出）：幂等键 user/draft_id → activity_id；
-- 同一草稿二次确认返回同一活动，不重复创建。
CREATE TABLE IF NOT EXISTS activity_draft_receipts (
    user_id     TEXT NOT NULL,
    draft_id    TEXT NOT NULL,
    activity_id INTEGER NOT NULL,
    created_at  TEXT NOT NULL,
    PRIMARY KEY (user_id, draft_id)
);
-- L01 文档摄入：结构化阅读段（独立于检索 chunks）与导入任务。
CREATE TABLE IF NOT EXISTS document_segments (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       TEXT NOT NULL,
    document_id   INTEGER NOT NULL,
    segment_index INTEGER NOT NULL,
    title         TEXT NOT NULL DEFAULT '',
    text_start    INTEGER NOT NULL DEFAULT 0,
    text_end      INTEGER NOT NULL DEFAULT 0,
    content_hash  TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL,
    UNIQUE (user_id, document_id, segment_index)
);
CREATE TABLE IF NOT EXISTS document_import_jobs (
    job_id     TEXT PRIMARY KEY,
    user_id    TEXT NOT NULL,
    kind       TEXT NOT NULL,            -- url / upload
    source     TEXT NOT NULL DEFAULT '', -- 规范化 URL 或文件名（不含正文）
    status     TEXT NOT NULL DEFAULT 'pending',  -- pending/running/succeeded/failed/cancelled
    document_id INTEGER,
    error      TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
-- L02 观察日志：她/用户对真实生活的观察条目（来源可追溯，禁止无源补成纪实）
CREATE TABLE IF NOT EXISTS observation_entries (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     TEXT NOT NULL,
    activity_id INTEGER NOT NULL,
    observed_at TEXT NOT NULL,
    observer    TEXT NOT NULL DEFAULT 'user',   -- user / assistant
    content     TEXT NOT NULL,
    source_type TEXT NOT NULL DEFAULT '',       -- event/activity/fact/character_life
    source_id   INTEGER,
    confidence  REAL NOT NULL DEFAULT 1.0,
    created_at  TEXT NOT NULL
);
-- L05 领域信任：五域事件账与派生快照（与 P2-01 共用唯一 reducer，禁止双算）
CREATE TABLE IF NOT EXISTS domain_trust_events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      TEXT NOT NULL,
    event_id     INTEGER NOT NULL,
    domain       TEXT NOT NULL,
    delta        INTEGER NOT NULL DEFAULT 0,
    rule_version INTEGER NOT NULL DEFAULT 1,
    occurred_at  TEXT NOT NULL,
    reverted_at  TEXT,
    UNIQUE (user_id, event_id, domain)
);
CREATE TABLE IF NOT EXISTS domain_trust_snapshot (
    user_id    TEXT NOT NULL,
    domain     TEXT NOT NULL,
    value      INTEGER NOT NULL DEFAULT 0,
    version    INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (user_id, domain)
);
-- P2-02 用户偏好教学：四类封闭类别，候选→确认→撤销状态机；
-- origin=legacy 的行由旧称呼/提醒配置一次性迁移生成。
CREATE TABLE IF NOT EXISTS user_preferences (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    category TEXT NOT NULL,        -- comfort / address / reminder / humor / style
    value_json TEXT NOT NULL,
    origin TEXT NOT NULL,          -- user_teaching / legacy / observed
    source_message_id INTEGER,
    confidence REAL NOT NULL DEFAULT 1.0,
    status TEXT NOT NULL DEFAULT 'candidate',  -- candidate / active / revoked
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    revoked_at TEXT,
    version INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_user_prefs ON user_preferences(user_id, category, status);
-- P2-04 链式反应实例：最小引擎（明确约定→一次跟进→完成后正向回望收束）。
-- 唯一 (user_id, source_event_id, rule_id)；运行态，reset 清理。
CREATE TABLE IF NOT EXISTS event_chains (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    source_event_id INTEGER NOT NULL,
    rule_id TEXT NOT NULL,
    rule_version INTEGER NOT NULL DEFAULT 1,
    node TEXT NOT NULL,
    status TEXT NOT NULL,            -- waiting / done / closed / expired / cancelled
    due_at TEXT NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 0,
    result_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (user_id, source_event_id, rule_id)
);
-- P2-06 久别重逢三段式：只引用已完成的角色生活事件，不复制叙事原文。
CREATE TABLE IF NOT EXISTS reunion_arcs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    absence_bucket TEXT NOT NULL,
    source_snapshot_id INTEGER NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending', -- pending/offered/responded/closed/expired
    narrative_version INTEGER NOT NULL DEFAULT 1,
    offered_message_id INTEGER,
    response_message_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    UNIQUE (user_id, source_snapshot_id)
);
CREATE INDEX IF NOT EXISTS idx_reunion_arcs_user
    ON reunion_arcs(user_id, state, created_at);
CREATE INDEX IF NOT EXISTS idx_tasks_user ON tasks(user_id, status);
CREATE INDEX IF NOT EXISTS idx_triples_user ON triples(user_id);
CREATE INDEX IF NOT EXISTS idx_messages_user ON messages(user_id, id);
CREATE INDEX IF NOT EXISTS idx_long_memory_user ON long_memory(user_id, id);
CREATE INDEX IF NOT EXISTS idx_facts_user ON facts(user_id, id);
CREATE INDEX IF NOT EXISTS idx_dates_user ON important_dates(user_id);
CREATE INDEX IF NOT EXISTS idx_promises_user ON promises(user_id, status);
CREATE INDEX IF NOT EXISTS idx_usage_user ON usage_log(user_id, ts);
CREATE INDEX IF NOT EXISTS idx_affection_log_user_ts ON affection_log(user_id, ts);
CREATE INDEX IF NOT EXISTS idx_mood_log_user_ts ON mood_log(user_id, ts);
CREATE INDEX IF NOT EXISTS idx_stickers_user ON stickers(user_id);
CREATE INDEX IF NOT EXISTS idx_profile_user ON user_profile(user_id);
CREATE INDEX IF NOT EXISTS idx_terms_user ON user_terms(user_id);
CREATE INDEX IF NOT EXISTS idx_style_map_user ON user_style_map(user_id);

-- ---- 级联触发器（P3-3：单独成段，建表脚本不含触发器） ----
CREATE TRIGGER IF NOT EXISTS room_artifact_deleted AFTER DELETE ON artifacts BEGIN
  DELETE FROM artifact_placements WHERE user_id=OLD.user_id AND artifact_id=OLD.id;
  DELETE FROM aesthetic_preferences WHERE user_id=OLD.user_id AND source_type='artifact' AND source_id=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS room_event_deleted AFTER DELETE ON relationship_events BEGIN
  DELETE FROM artifacts WHERE user_id=OLD.user_id AND artifact_type='relationship_object' AND source_type='relationship_event' AND source_id=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS room_event_invalidated AFTER UPDATE OF status ON relationship_events
WHEN NEW.status!='active' BEGIN
  DELETE FROM artifacts WHERE user_id=NEW.user_id AND artifact_type='relationship_object' AND source_type='relationship_event' AND source_id=NEW.id;
END;
CREATE TRIGGER IF NOT EXISTS aesthetic_opinion_deleted AFTER DELETE ON knowledge_opinions BEGIN
  DELETE FROM aesthetic_preferences WHERE user_id=OLD.user_id AND source_type='knowledge_opinion' AND source_id=OLD.id;
END;
