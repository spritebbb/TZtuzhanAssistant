import { apiDelete, apiGet, apiPost, reraise, type ApiEnvelope } from './client'

export interface SnapshotMilestone {
  days: number
  eligible: boolean
  has_snapshot: boolean
  snapshot_id: number | null
}

export interface SnapshotSourceCount {
  count: number
  omitted: number
  cap: number
}

export interface RelationshipSnapshot {
  id: number
  snapshot_days: number
  start_date: string
  cutoff_date: string
  generated_at: string
  created_at: string
  updated_at: string
  /** 每类来源的收录/截断计数；截断必须在界面上显式可见 */
  source_counts: Record<string, SnapshotSourceCount>
  rendered_markdown: string
}

export interface RelationshipSnapshotsBoard {
  start_date: string | null
  today: string
  days_since: number | null
  milestones: SnapshotMilestone[]
  snapshots: RelationshipSnapshot[]
}

/** 纪念页状态：生成 schema 的 `SnapshotStateResponse` 外壳 + 视图收窄。 */
type SnapshotStateEnvelope = ApiEnvelope<'SnapshotStateResponse', {
  milestones?: SnapshotMilestone[]
  snapshots?: RelationshipSnapshot[]
}>
/** 新建纪念页：生成 schema 的 `SnapshotCreateResponse` 外壳 + 视图收窄。 */
type SnapshotCreateEnvelope = ApiEnvelope<'SnapshotCreateResponse', {
  snapshot?: RelationshipSnapshot
}>

export async function listRelationshipSnapshots(): Promise<RelationshipSnapshotsBoard> {
  const data = await apiGet<SnapshotStateEnvelope>('/api/relationship-snapshots')
    .catch(reraise('纪念页读取失败'))
  if (!data.ok) throw new Error(data.error || '纪念页读取失败')
  return {
    start_date: data.start_date ?? null,
    today: typeof data.today === 'string' ? data.today : '',
    days_since: data.days_since ?? null,
    milestones: Array.isArray(data.milestones) ? data.milestones : [],
    snapshots: Array.isArray(data.snapshots) ? data.snapshots : [],
  }
}

export async function createRelationshipSnapshot(days: number): Promise<RelationshipSnapshot> {
  const data = await apiPost<SnapshotCreateEnvelope>('/api/relationship-snapshots', {
    snapshot_days: days,
  }).catch(reraise('这一页没有整理好，再试一次'))
  if (!data.ok || !data.snapshot) {
    throw new Error(data.error || '这一页没有整理好，再试一次')
  }
  return data.snapshot
}

export async function deleteRelationshipSnapshot(days: number): Promise<void> {
  const data = await apiDelete<ApiEnvelope<'OkResponse'>>(`/api/relationship-snapshots/${days}`)
    .catch(reraise('删除没有成功'))
  if (!data.ok) throw new Error(data.error || '删除没有成功')
}
