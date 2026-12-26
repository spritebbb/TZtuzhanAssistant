import { apiGet, reraise, type ApiEnvelope } from './client'

export interface DiaryEntry {
  id: number
  date: string
  content: string
  mood: string
  ts: string
}

export interface ResearchReport {
  id: number
  period: string
  title: string
  content: string
  ts: string
}

/** `GET /api/diary`：生成 schema 的外壳 + 视图收窄。 */
type DiaryListEnvelope = ApiEnvelope<'DiaryListResponse', { diaries?: DiaryEntry[] }>
/** `GET /api/research-reports`：生成 schema 的外壳 + 视图收窄。 */
type ResearchReportListEnvelope = ApiEnvelope<
  'ResearchReportListResponse',
  { reports?: ResearchReport[] }
>

export async function getDiaries(): Promise<DiaryEntry[]> {
  const data = await apiGet<DiaryListEnvelope>('/api/diary?limit=120').catch(reraise('日记读取失败'))
  return Array.isArray(data.diaries) ? data.diaries : []
}

export async function getResearchReports(): Promise<ResearchReport[]> {
  const data = await apiGet<ResearchReportListEnvelope>('/api/research-reports?limit=40')
    .catch(reraise('研究记录读取失败'))
  return Array.isArray(data.reports) ? data.reports : []
}
