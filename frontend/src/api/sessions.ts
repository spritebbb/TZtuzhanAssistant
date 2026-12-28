// 会话 API（单一会话模式 + 归档）
import { apiGet, apiPost, reraise, type ApiEnvelope } from './client'
import { getApiUrl } from './index'

export interface Message {
  id?: number | null
  /** 仅本机界面保留的未确认发送，供手动重试复用原请求号。 */
  retryRequestId?: string
  role: 'user' | 'bot'
  content: string
  image?: string | null
  explanation?: MessageExplanation | null
  ephemeral?: boolean
  ts: number
  /** 显示层拆行标记：本条是与前一条同属一条数据消息的续行（仅前端显示用，不参与 API 交互）。 */
  continuation?: boolean
}

export interface MessageExplanation {
  version: number
  state: {
    affection: number
    stage: string
    mood: number
    mood_label: string
    energy: number
    resting?: boolean
    rest_until?: string | null
    tension?: number
  }
  behavior: Array<{ label: string; text: string }>
  memories: Array<{ kind: string; text: string; lifecycle?: MemoryLifecycle }>
  tools: { search: boolean; media: 'none' | 'generated_image' | 'sticker' | string }
}

/** G01/F07 记忆生命周期露出：只含非敏感元数据，不含评分权重。 */
export interface MemoryLifecycle {
  fact_id: number
  pinned: boolean
  expires_at: string | null
  tier: 'short' | 'long' | 'legacy' | null
  retention: string
  confidence: number
  verified_at: string | null
  user_confirmed: boolean
  can_edit: boolean
  version: string
}

export interface ProactiveMessage {
  text: string
  image?: string | null
}

function normalizeProactiveMessage(value: unknown): ProactiveMessage | null {
  if (typeof value === 'string' && value.trim()) return { text: value, image: null }
  if (!value || typeof value !== 'object') return null
  const item = value as { text?: unknown; image?: unknown }
  if (typeof item.text !== 'string' || !item.text.trim()) return null
  return {
    text: item.text,
    image: typeof item.image === 'string' && item.image ? item.image : null,
  }
}

export interface ArchiveInfo {
  id: string
  title: string
  created_at: number
  message_count: number
}

export interface ArchiveDetail extends ArchiveInfo {
  messages: Message[]
}

/** 归档搜索结果摘要（列表展示用，不含完整消息）。 */
export interface ArchiveSearchResult {
  id: string
  title: string
  created_at: number
  message_count: number
  preview: string
}

/** 彻底重置（失忆重开）的返回统计。 */
export interface ResetStats {
  userdb_tables: number
  vector: number
  mem0: number
  clear_shared?: boolean
  voice_profiles?: number
  voice_manifests?: number
  cleanup?: Record<string, string>
  media: number
  archives: number
  backups: number
  tts_cache: number
  session_msgs: number
}

// 单一会话固定 id（与后端 CURRENT_SESSION_ID 对齐）
export const CURRENT_SESSION_ID = 'current'

/** `GET /api/sessions/{id}`：**直接返回消息数组**（历史契约如此，没有外壳）。 */
export async function getMessages(id: string): Promise<Message[]> {
  try {
    return await apiGet<Message[]>(`/api/sessions/${id}`)
  } catch {
    return []
  }
}

// ---- 归档 ----

/** `POST /api/sessions/archive`：生成 schema 的外壳 + 视图收窄。 */
type SessionArchiveEnvelope = ApiEnvelope<'SessionArchiveResponse', {
  archive?: ArchiveInfo | null
  archived: boolean
}>
/** `POST /api/user/reset`：生成 schema 的外壳 + 视图收窄。 */
type ResetEnvelope = ApiEnvelope<'ResetResponse', { reset?: ResetStats }>
/** `GET /api/sessions/archives`：生成 schema 的外壳 + 视图收窄。 */
type SessionListEnvelope = ApiEnvelope<'SessionListResponse', { archives?: ArchiveInfo[] }>
/** `GET /api/sessions/archives/{id}`：生成 schema 的外壳 + 视图收窄。 */
type ArchiveDetailEnvelope = ApiEnvelope<'ArchiveDetailResponse', { archive?: ArchiveDetail | null }>
/** `GET /api/sessions/archives/search`：生成 schema 的外壳 + 视图收窄。 */
type SessionSearchEnvelope = ApiEnvelope<'SessionSearchResponse', {
  results?: ArchiveSearchResult[]
}>

/** 结束并归档当前会话：后端打包当前消息存入归档库，清空当前会话。 */
export async function archiveCurrent(): Promise<ArchiveInfo | null> {
  try {
    const d = await apiPost<SessionArchiveEnvelope>('/api/sessions/archive')
    if (!d.archived) return null
    return d.archive ?? null
  } catch {
    return null
  }
}

/** 彻底重置（失忆重开）：清空菟菚积累的记忆/好感/昵称/向量 + 当前会话气泡。
 *
 * 深度重置只影响当前人格。共享文件清理需要单独确认。 */
export async function resetUser(deep = false, clearShared = false): Promise<ResetStats> {
  if (clearShared && !deep) throw new Error('请先确认深度重置')
  const query = deep ? '?deep=true' + (clearShared ? '&clear_shared=true' : '') : ''
  const d = await apiPost<ResetEnvelope>(`/api/user/reset${query}`)
    .catch(reraise('重置失败'))
  if (!d.ok) throw new Error(d.error || '重置失败')
  return d.reset ?? {
    userdb_tables: 0, vector: 0, mem0: 0, media: 0,
    archives: 0, backups: 0, tts_cache: 0, session_msgs: 0,
  }
}

/** 重命名（NP-03）：id='current' 改当前会话标题，否则改对应归档标题。 */
export async function renameSession(id: string, title: string): Promise<boolean> {
  try {
    const d = await apiPost<ApiEnvelope<'SessionRenameResponse'>>(
      `/api/sessions/${encodeURIComponent(id)}/rename`,
      { title },
    )
    return Boolean(d.ok)
  } catch {
    return false
  }
}

/** 截断当前会话（NP-08 重发切片）：保留前 keepCount 条，返回删除条数。 */
export async function truncateSession(keepCount: number): Promise<number | null> {
  try {
    const d = await apiPost<ApiEnvelope<'SessionTruncateResponse'>>(
      '/api/sessions/current/truncate',
      { keep_count: keepCount },
    )
    return d.ok ? Number(d.removed) : null
  } catch {
    return null
  }
}

/** 归档列表（只读回看）。 */
export async function listArchives(): Promise<ArchiveInfo[]> {
  try {
    const d = await apiGet<SessionListEnvelope>('/api/sessions/archives')
    return Array.isArray(d.archives) ? d.archives : []
  } catch {
    return []
  }
}

/** 单条归档详情（含完整消息）。 */
export async function getArchive(id: string): Promise<ArchiveDetail | null> {
  try {
    const d = await apiGet<ArchiveDetailEnvelope>(`/api/sessions/archives/${id}`)
    return d.archive ?? null
  } catch {
    return null
  }
}

/** 按关键词搜索归档（标题 + 内容），后端返回摘要列表（标题/条数/命中预览）。 */
export async function searchArchives(q: string): Promise<ArchiveSearchResult[]> {
  try {
    const d = await apiGet<SessionSearchEnvelope>(
      `/api/sessions/archives/search?q=${encodeURIComponent(q)}`,
    )
    return Array.isArray(d.results) ? d.results : []
  } catch {
    return []
  }
}

// 菟菚主动消息 SSE 长连接：服务端后台生成主动消息时秒级推送（替代 30s 轮询）
export function openInitiativeStream(
  sessionId: string,
  onMessage: (message: ProactiveMessage) => void,
  onError?: () => void,
): EventSource {
  const url = getApiUrl(`/api/initiative/stream?session_id=${encodeURIComponent(sessionId)}`, true)
  const es = new EventSource(url)
  es.addEventListener('initiative', (e: MessageEvent) => {
    try {
      const data = JSON.parse(e.data)
      const message = normalizeProactiveMessage(data)
      if (message) onMessage(message)
    } catch {
      // 解析失败忽略
    }
  })
  if (onError) es.onerror = onError
  return es
}
