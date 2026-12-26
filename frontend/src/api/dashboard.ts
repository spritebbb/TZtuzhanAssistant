import { apiGet, reraise, type ApiEnvelope } from './client'

export interface DashboardPoint {
  date: string
  affection: number
  mood: number
  messages: number
  user_messages: number
  tokens: number
  calls: number
}

export interface DashboardSummary {
  days: number
  current: {
    affection: {
      value: number
      stage: string
      bond: string
      next: string
      next_at: number | null
      fill: number
    }
    mood: { value: number; label: string }
    energy: number
    resting: boolean
    pending_promises: number
  }
  timeline: DashboardPoint[]
  stats: {
    active_days: number
    messages: number
    user_messages: number
    tokens: number
    cost: number
    diaries: number
    unlocks: number
    unlock_total: number
  }
  promises: Array<{
    id: number
    content: string
    follow_up: string
    created_at: string
  }>
  recent_affection: Array<{
    value: number
    delta: number
    reason: string
    ts: string
  }>
}

/** `GET /api/dashboard`：生成 schema 的外壳 + 视图收窄。 */
type DashboardEnvelope = ApiEnvelope<'DashboardResponse', { dashboard?: DashboardSummary }>

export async function getDashboard(days = 30): Promise<DashboardSummary> {
  const data = await apiGet<DashboardEnvelope>(`/api/dashboard?days=${days}`)
    .catch(reraise('成长总览读取失败'))
  if (!data.ok || !data.dashboard) throw new Error(data.error || '成长总览读取失败')
  return data.dashboard
}
