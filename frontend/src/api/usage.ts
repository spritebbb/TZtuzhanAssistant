import { apiGet, reraise, type ApiEnvelope } from './client'

export interface UsageBucket {
  prompt: number
  completion: number
  calls: number
  estimated: number
  cost: number
}

export interface UsageChannel {
  channel: string
  prompt: number
  completion: number
  calls: number
  cost: number
}

export interface UsageSummary {
  today: UsageBucket
  period: UsageBucket
  days: number
  by_channel: UsageChannel[]
  prices: { input_per_mtok: number; output_per_mtok: number }
}

/** `GET /api/usage/summary`：生成 schema 的外壳 + 视图收窄。 */
type UsageSummaryEnvelope = ApiEnvelope<'UsageSummaryResponse', { usage: UsageSummary }>

export async function getUsageSummary(days = 7): Promise<UsageSummary> {
  const data = await apiGet<UsageSummaryEnvelope>(`/api/usage/summary?days=${days}`)
    .catch(reraise('用量读取失败'))
  return data.usage
}
