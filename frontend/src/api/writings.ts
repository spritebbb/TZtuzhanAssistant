import { apiGet, apiJson, apiPost, apiPut, reraise, type ApiEnvelope } from './client'
import { getApiUrl } from './index'

export interface WritingTurn {
  id: number
  author: 'user' | 'tuzhan'
  content: string
  ts: string
}

export interface CoWriting {
  id: number
  kind: 'writing'
  title: string
  status: 'active' | 'paused' | 'completed' | 'cancelled'
  premise: string
  created_at: string
  updated_at: string
  completed_at: string | null
  turns: WritingTurn[]
  story: string
  subtype?: 'story' | 'world' | 'character' | string
  subtype_label?: string
  outline?: Record<string, string[]>
}

/** 单篇共同创作：生成 schema 的 `WritingDetailResponse` 外壳 + 视图收窄。 */
type WritingDetailEnvelope = ApiEnvelope<'WritingDetailResponse', { writing?: CoWriting }>
/** 共同创作列表：生成 schema 的 `WritingListResponse` 外壳 + 视图收窄。 */
type WritingListEnvelope = ApiEnvelope<'WritingListResponse', { writings?: CoWriting[] }>

async function writingRequest(path: string, init?: RequestInit): Promise<CoWriting> {
  const data = await apiJson<WritingDetailEnvelope>(path, init).catch(reraise('故事没有记上，再试一次'))
  if (!data.ok || !data.writing) {
    throw new Error(data.error || '故事没有记上，再试一次')
  }
  return data.writing
}

export async function listWritings(): Promise<CoWriting[]> {
  const data = await apiGet<WritingListEnvelope>('/api/writings').catch(reraise('故事列表读取失败'))
  if (!data.ok) throw new Error(data.error || '故事列表读取失败')
  return Array.isArray(data.writings) ? data.writings : []
}

export function startWriting(title: string, premise: string,
                            subtype: 'story' | 'world' | 'character' = 'story'): Promise<CoWriting> {
  return writingRequest('/api/writings', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ title, premise, subtype }),
  })
}

export function addWritingTurn(activityId: number, content: string): Promise<CoWriting> {
  return writingRequest(`/api/writings/${activityId}/turn`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ content }),
  })
}

export function requestTuzhanTurn(activityId: number): Promise<CoWriting> {
  return writingRequest(`/api/writings/${activityId}/tuzhan-turn`, { method: 'POST' })
}

export function pauseWriting(activityId: number): Promise<CoWriting> {
  return writingRequest(`/api/writings/${activityId}/pause`, { method: 'POST' })
}

export function resumeWriting(activityId: number): Promise<CoWriting> {
  return writingRequest(`/api/writings/${activityId}/resume`, { method: 'POST' })
}

export function cancelWriting(activityId: number): Promise<CoWriting> {
  return writingRequest(`/api/writings/${activityId}/cancel`, { method: 'POST' })
}

export function completeWriting(activityId: number, createArtifact: boolean): Promise<CoWriting> {
  return writingRequest(`/api/writings/${activityId}/complete`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ create_artifact: createArtifact }),
  })
}

export function exportWritingUrl(activityId: number): string {
  // 绝对地址 + query token：`<a href>` 原生导航不带 Authorization 头（P2-20）
  return getApiUrl(`/api/writings/${activityId}/export?format=md`, true)
}

/** L02 结构化大纲（世界观/角色设定）。 */
export interface OutlineDraft {
  subtype: string
  fields: string[]
  draft: Record<string, string[]>
  version: number
}

/** 大纲草稿/确认：生成 schema 的 `WritingOutlineResponse` 外壳 + 视图收窄。 */
type WritingOutlineEnvelope = ApiEnvelope<'WritingOutlineResponse', OutlineDraft>

export async function getOutlineDraft(activityId: number): Promise<OutlineDraft> {
  const data = await apiPost<WritingOutlineEnvelope>(`/api/writings/${activityId}/outline-draft`)
    .catch(reraise('大纲草稿生成失败'))
  if (!data.ok) throw new Error(data.error || '大纲草稿生成失败')
  return data
}

export async function confirmOutline(
  activityId: number, outline: Record<string, string[]>, expectedVersion: number,
): Promise<OutlineDraft> {
  const data = await apiPut<WritingOutlineEnvelope>(`/api/writings/${activityId}/outline`, {
    outline,
    expected_version: expectedVersion,
  }).catch(reraise('大纲保存失败'))
  if (!data.ok) throw new Error(data.error || '大纲保存失败')
  return data
}
