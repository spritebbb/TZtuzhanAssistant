import { apiJson, apiPost, apiPut, reraise, type ApiEnvelope } from './client'
import { getApiUrl } from './index'

export type ViewpointRole = 'user' | 'tuzhan' | 'shared'

export interface ActivityViewpoint {
  role: ViewpointRole
  position: number
  content: string
  ts: string
}

export interface ReadingActivity {
  id: number
  kind: 'reading'
  document_id: number
  title: string
  status: 'active' | 'paused' | 'completed' | 'cancelled'
  position: number
  created_at: string
  updated_at: string
  completed_at: string | null
  filename: string
  format: string
  chunk_count: number
  total: number
  progress: number
  excerpt: string
  note: string
  note_count: number
  viewpoints: ActivityViewpoint[]
  summary: string
}

/** 单个共读记录：生成 schema 的 `ActivityDetailResponse` 外壳 + 视图收窄。 */
type ActivityDetailEnvelope = ApiEnvelope<'ActivityDetailResponse', { activity?: ReadingActivity }>
/** 共读列表：生成 schema 的 `ActivityListResponse` 外壳 + 视图收窄。 */
type ActivityListEnvelope = ApiEnvelope<'ActivityListResponse', { activities?: ReadingActivity[] }>
/** 感想集合：生成 schema 的 `ActivityViewpointsResponse` 外壳 + 视图收窄。 */
type ActivityViewpointsEnvelope = ApiEnvelope<'ActivityViewpointsResponse', {
  viewpoints: ActivityViewpoint[]
}>

async function activityRequest(path: string, init?: RequestInit): Promise<ReadingActivity> {
  const data = await apiJson<ActivityDetailEnvelope>(path, init).catch(reraise('共读记录更新失败'))
  if (!data.ok || !data.activity) throw new Error(data.error || '共读记录更新失败')
  return data.activity
}

export async function listReadingActivities(): Promise<ReadingActivity[]> {
  const data = await apiJson<ActivityListEnvelope>('/api/activities').catch(reraise('共读记录读取失败'))
  if (!data.ok) throw new Error(data.error || '共读记录读取失败')
  return Array.isArray(data.activities) ? data.activities : []
}

export function startReading(documentId: number): Promise<ReadingActivity> {
  return activityRequest('/api/activities/reading', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ document_id: documentId }),
  })
}

export function resumeReading(activityId: number): Promise<ReadingActivity> {
  return activityRequest(`/api/activities/${activityId}/resume`, { method: 'POST' })
}

export function pauseReading(activityId: number): Promise<ReadingActivity> {
  return activityRequest(`/api/activities/${activityId}/pause`, { method: 'POST' })
}

export function cancelReading(activityId: number): Promise<ReadingActivity> {
  return activityRequest(`/api/activities/${activityId}/cancel`, { method: 'POST' })
}

export function setReadingPosition(activityId: number, position: number): Promise<ReadingActivity> {
  return activityRequest(`/api/activities/${activityId}/position`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ position }),
  })
}

export function saveReadingNote(activityId: number, content: string): Promise<ReadingActivity> {
  return activityRequest(`/api/activities/${activityId}/note`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ content }),
  })
}

export function saveReadingViewpoint(
  activityId: number,
  role: ViewpointRole,
  content: string,
): Promise<ReadingActivity> {
  return activityRequest(`/api/activities/${activityId}/viewpoint`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ role, content }),
  })
}

export function completeReading(activityId: number): Promise<ReadingActivity> {
  return activityRequest(`/api/activities/${activityId}/complete`, { method: 'POST' })
}

export async function proposeReadingQuestion(
  activityId: number,
  userViewpoint = '',
): Promise<string> {
  const data = await apiPost<ApiEnvelope<'ActivityQuestionResponse'>>(
    `/api/activities/${activityId}/question`,
    { user_viewpoint: userViewpoint },
  ).catch(reraise('这一段的问题暂时没想出来'))
  if (!data.ok || typeof data.question !== 'string') {
    throw new Error(data.error || '这一段的问题暂时没想出来')
  }
  return data.question
}

export function exportReadingUrl(activityId: number): string {
  // 绝对地址 + query token：`<a href>` 原生导航不带 Authorization 头（P2-20）
  return getApiUrl(`/api/activities/${activityId}/export?format=md`, true)
}

// ---- M8-B 全活动感想栏：任意活动壳类型的双方感想 ----

export async function getActivityViewpoints(activityId: number): Promise<{
  activity_id: number
  kind: string
  title: string
  status: string
  viewpoints: ActivityViewpoint[]
}> {
  const data = await apiJson<ActivityViewpointsEnvelope>(
    `/api/activities/${activityId}/viewpoints`,
  ).catch(reraise('感想读取失败'))
  if (!data.ok) throw new Error(data.error || '感想读取失败')
  return {
    activity_id: Number(data.activity_id),
    kind: String(data.kind ?? ''),
    title: String(data.title ?? ''),
    status: String(data.status ?? ''),
    viewpoints: Array.isArray(data.viewpoints) ? data.viewpoints : [],
  }
}

export async function saveActivityViewpoint(
  activityId: number,
  role: ViewpointRole,
  content: string,
): Promise<ActivityViewpoint[]> {
  const data = await apiPut<ApiEnvelope<'ActivityViewpointSaveResponse', {
    activity?: ReadingActivity | null
    viewpoints?: ActivityViewpoint[] | null
  }>>(`/api/activities/${activityId}/viewpoint`, { role, content })
    .catch(reraise('感想保存失败'))
  if (!data.ok) throw new Error(data.error || '感想保存失败')
  // 非共读活动返回观点集合；共读返回活动详情（含 viewpoints）
  const viewpoints = data.viewpoints ?? data.activity?.viewpoints
  return Array.isArray(viewpoints) ? viewpoints : []
}

export async function generateActivityViewpointDraft(activityId: number): Promise<string> {
  const data = await apiPost<ApiEnvelope<'ActivityViewpointDraftResponse'>>(
    `/api/activities/${activityId}/viewpoint-draft`,
  ).catch(reraise('草稿没有生成，稍后再试或代她写下这一段'))
  if (!data.ok) throw new Error(data.error || '草稿没有生成，稍后再试或代她写下这一段')
  return String(data.draft ?? '')
}

// ---- F05 阅读地图与书签 ----

export interface ReadingBookmark {
  id: number
  segment_id: number
  origin: string
  user_view: string
  tuzhan_view: string
  summary: string
  status: 'empty' | 'draft' | 'confirmed'
}

export interface ReadingSegment {
  id: number
  segment_index: number
  title: string
  status: 'locked' | 'current' | 'read' | 'legacy_position'
  source_hash: string
  bookmark?: ReadingBookmark | null
}

export interface ReadingMap {
  activity_id: number
  segments: ReadingSegment[]
  total: number
  read_count: number
  confirmed_bookmarks: number
}

/** 阅读地图：生成 schema 的 `ReadingMapResponse` 外壳 + 视图收窄。 */
type ReadingMapEnvelope = ApiEnvelope<'ReadingMapResponse', { segments: ReadingSegment[] }>

export async function getReadingMap(activityId: number): Promise<ReadingMap> {
  const data = await apiJson<ReadingMapEnvelope>(
    `/api/activities/${activityId}/reading-map`,
  ).catch(reraise('阅读地图读取失败'))
  if (!data.ok) throw new Error(data.error || '阅读地图读取失败')
  return data
}

export async function finishSegment(
  activityId: number, index: number, expectedVersion?: string,
): Promise<ReadingMap> {
  const data = await apiPost<ReadingMapEnvelope>(
    `/api/activities/${activityId}/segments/${index}/finish`,
    { expected_version: expectedVersion ?? null },
  ).catch(reraise('完成这一段失败'))
  if (!data.ok) throw new Error(data.error || '完成这一段失败')
  return data
}

export async function getBookmarkDraft(activityId: number, segmentId: number) {
  const data = await apiPost<ApiEnvelope<'ReadingBookmarkDraftResponse', {
    draft: { segment_id: number; excerpt: string; user_view: string; tuzhan_view: string }
  }>>(`/api/activities/${activityId}/segments/${segmentId}/bookmark-draft`)
    .catch(reraise('草稿生成失败'))
  if (!data.ok) throw new Error(data.error || '草稿生成失败')
  return data.draft
}

export async function saveBookmark(
  activityId: number, segmentId: number,
  payload: { user_view: string; tuzhan_view?: string; summary?: string },
): Promise<ReadingBookmark> {
  const data = await apiPut<ApiEnvelope<'ReadingBookmarkResponse', { bookmark: ReadingBookmark }>>(
    `/api/activities/${activityId}/segments/${segmentId}/bookmark`,
    {
      user_view: payload.user_view,
      tuzhan_view: payload.tuzhan_view ?? '',
      summary: payload.summary ?? '',
    },
  ).catch(reraise('书签保存失败'))
  if (!data.ok) throw new Error(data.error || '书签保存失败')
  return data.bookmark
}
