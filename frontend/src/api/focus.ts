import { apiGet, apiJson, reraise, type ApiEnvelope } from './client'
import { getApiUrl } from './index'

export type FocusStatus = 'active' | 'paused' | 'completed' | 'cancelled'

export interface FocusSession {
  id: number
  kind: 'focus'
  title: string
  status: FocusStatus
  planned_minutes: number
  remaining_seconds: number
  elapsed_seconds: number
  ends_at: string | null
  created_at: string
  updated_at: string
  completed_at: string | null
}

/** 单个专注会话：生成 schema 的 `FocusSessionResponse` 外壳 + 视图收窄。 */
type FocusSessionEnvelope = ApiEnvelope<'FocusSessionResponse', { focus?: FocusSession }>
/** `GET /api/focus/current`：无会话时 focus 为 null。 */
type FocusCurrentEnvelope = ApiEnvelope<'FocusCurrentResponse', { focus?: FocusSession | null }>

async function focusRequest(path: string, init?: RequestInit): Promise<FocusSession> {
  const data = await apiJson<FocusSessionEnvelope>(path, init).catch(reraise('专注状态更新失败'))
  if (!data.ok || !data.focus) throw new Error(data.error || '专注状态更新失败')
  return data.focus
}

export async function getCurrentFocus(): Promise<{ focus: FocusSession | null; justFinished: boolean }> {
  const data = await apiGet<FocusCurrentEnvelope>('/api/focus/current').catch(reraise('专注状态读取失败'))
  if (!data.ok) throw new Error(data.error || '专注状态读取失败')
  return { focus: data.focus ?? null, justFinished: Boolean(data.just_finished) }
}

export function startFocus(minutes: 25 | 50): Promise<FocusSession> {
  return focusRequest('/api/focus', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ minutes }),
  })
}

export function pauseFocus(activityId: number): Promise<FocusSession> {
  return focusRequest(`/api/focus/${activityId}/pause`, { method: 'POST' })
}

export function resumeFocus(activityId: number): Promise<FocusSession> {
  return focusRequest(`/api/focus/${activityId}/resume`, { method: 'POST' })
}

export function completeFocus(activityId: number): Promise<FocusSession> {
  return focusRequest(`/api/focus/${activityId}/complete`, { method: 'POST' })
}

export function cancelFocus(activityId: number): Promise<FocusSession> {
  return focusRequest(`/api/focus/${activityId}/cancel`, { method: 'POST' })
}

export function exportFocusUrl(activityId: number): string {
  // 绝对地址 + query token：`<a href>` 原生导航不带 Authorization 头（P2-20）
  return getApiUrl(`/api/focus/${activityId}/export?format=md`, true)
}
