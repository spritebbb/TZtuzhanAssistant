import { apiGet, reraise, type ApiEnvelope } from './client'

export interface UnlockSlot {
  key: string
  kind: 'stage' | 'bond' | 'easter'
  title: string
  status: 'delivered' | 'pending' | 'locked'
  delivered_at: string | null
  content: string | null
}

/** `GET /api/unlocks`：生成 schema 的外壳 + 视图收窄。 */
type UnlockListEnvelope = ApiEnvelope<'UnlockListResponse', { slots?: UnlockSlot[] }>

export async function getUnlocks(): Promise<UnlockSlot[]> {
  const data = await apiGet<UnlockListEnvelope>('/api/unlocks').catch(reraise('收集册读取失败'))
  return Array.isArray(data.slots) ? data.slots : []
}
