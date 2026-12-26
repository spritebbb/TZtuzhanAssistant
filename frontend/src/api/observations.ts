import { apiGet, apiJson, reraise, type ApiEnvelope } from './client'

export interface ObservationEntry {
  id: number
  observed_at: string
  observer: 'user' | 'assistant' | string
  content: string
  source_type: string
  source_id: number | null
  confidence: number
}

export interface Observation {
  id: number
  title: string
  status: 'active' | 'paused' | 'completed' | 'cancelled' | string
  created_at: string
  updated_at: string
  entries?: ObservationEntry[]
  log?: string
}

/** 单本观察日志：生成 schema 的 `ObservationDetailResponse` 外壳 + 视图收窄。 */
type ObservationDetailEnvelope = ApiEnvelope<'ObservationDetailResponse', {
  observation?: Observation
}>
/** 观察日志列表：生成 schema 的 `ObservationListResponse` 外壳 + 视图收窄。 */
type ObservationListEnvelope = ApiEnvelope<'ObservationListResponse', {
  observations?: Observation[]
}>

export async function listObservations(): Promise<Observation[]> {
  const data = await apiGet<ObservationListEnvelope>('/api/observations')
    .catch(reraise('观察日志读取失败'))
  if (!data.ok) throw new Error(data.error || '观察日志读取失败')
  return Array.isArray(data.observations) ? data.observations : []
}

export async function startObservation(title: string): Promise<Observation> {
  const data = await apiJson<ObservationDetailEnvelope>('/api/observations', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ title }),
  }).catch(reraise('开始记录失败'))
  if (!data.ok || !data.observation) throw new Error(data.error || '开始记录失败')
  return data.observation
}

export async function getObservation(id: number): Promise<Observation> {
  const data = await apiGet<ObservationDetailEnvelope>(`/api/observations/${id}`)
    .catch(reraise('这本日志不存在'))
  if (!data.ok || !data.observation) throw new Error(data.error || '这本日志不存在')
  return data.observation
}

export async function addObservationEntry(
  id: number, content: string, observer: 'user' | 'assistant' = 'user',
): Promise<Observation> {
  const data = await apiJson<ObservationDetailEnvelope>(`/api/observations/${id}/entries`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ content, observer }),
  }).catch(reraise('记录失败'))
  if (!data.ok || !data.observation) throw new Error(data.error || '记录失败')
  return data.observation
}

export async function completeObservation(id: number): Promise<Observation> {
  const data = await apiJson<ObservationDetailEnvelope>(`/api/observations/${id}/complete`, {
    method: 'POST',
  }).catch(reraise('收尾失败'))
  if (!data.ok || !data.observation) throw new Error(data.error || '收尾失败')
  return data.observation
}

export async function cancelObservation(id: number): Promise<Observation> {
  const data = await apiJson<ObservationDetailEnvelope>(`/api/observations/${id}/cancel`, {
    method: 'POST',
  }).catch(reraise('放下失败'))
  if (!data.ok || !data.observation) throw new Error(data.error || '放下失败')
  return data.observation
}
