import {
  apiDelete, apiGet, apiPost, errorDetail, reraise, type ApiEnvelope,
} from './client'
import { apiFetch } from './index'

export interface BundlePreview {
  ok: boolean
  errors: string[]
  counts: Record<string, number>
  total: number
  kv_exported: number
  target_user_id: string
  source_user_id: string | null
}

export function exportRelationshipUrl(): string {
  return '/api/relationship/export'
}

// ---- M8 阶段封存与告别：选定范围导出纪念包 + 告别信（只导出不删除）----

export interface SealPreview {
  categories: string[]
  counts: Record<string, Record<string, number>>
  exported_at: string
}

/** `POST /api/sealing/preview`：生成 schema 的外壳 + 视图收窄。 */
type SealingPreviewEnvelope = ApiEnvelope<'SealingPreviewResponse', {
  categories?: string[]
  counts?: Record<string, Record<string, number>>
  exported_at?: string
}>
/** `POST /api/relationship/restore/preview`：生成 schema 的外壳 + 视图收窄。 */
type RestorePreviewEnvelope = ApiEnvelope<'RestorePreviewResponse', { preview?: BundlePreview }>
/** `POST /api/relationship/restore`：生成 schema 的外壳 + 视图收窄。 */
type RestoreEnvelope = ApiEnvelope<'RestoreResponse', { total: number }>

export async function previewSeal(categories: string[]): Promise<SealPreview> {
  const data = await apiPost<SealingPreviewEnvelope>('/api/sealing/preview', {
    categories,
    letter: false,
  }).catch(reraise('封存预览失败'))
  if (!data.ok) throw new Error(data.error || '封存预览失败')
  return {
    categories: Array.isArray(data.categories) ? data.categories : [],
    counts: data.counts ?? {},
    exported_at: String(data.exported_at ?? ''),
  }
}

export async function sealMemories(categories: string[], withLetter = true): Promise<Blob> {
  // 响应体是二进制纪念包，必须拿原始 Response；失败分支才读 JSON 取文案
  const response = await apiFetch('/api/sealing', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ categories, letter: withLetter }),
  })
  if (!response.ok) {
    let message = '封存没有成功'
    try {
      message = errorDetail(await response.json()) || '封存没有成功'
    } catch {
      // 二进制或空响应体时保留默认文案
    }
    throw new Error(message)
  }
  return await response.blob()
}

export function sealFileName(sealedAt: string): string {
  const day = (sealedAt || '').slice(0, 10) || 'bundle'
  return `sealing-${day}.json`
}

export async function previewRestore(bundle: unknown, targetUserId: string): Promise<BundlePreview> {
  const data = await apiPost<RestorePreviewEnvelope>('/api/relationship/restore/preview', {
    bundle,
    target_user_id: targetUserId,
  }).catch(reraise('预览失败'))
  if (!data.ok || !data.preview) throw new Error(data.error || '预览失败')
  return data.preview
}

export async function restoreRelationship(
  bundle: unknown,
  targetUserId: string,
): Promise<{ total: number }> {
  const data = await apiPost<RestoreEnvelope>('/api/relationship/restore', {
    bundle,
    target_user_id: targetUserId,
    dry_run: false,
  }).catch(reraise('恢复失败'))
  if (!data.ok) throw new Error(data.error || '恢复失败')
  return { total: data.total }
}

// ---- L03 长期关系气质 ----
export interface RelationshipStyle {
  style_ids: string[]
  style_labels: string[]
  forming: boolean
  reasons: string[]
  valid_until: string
}

/** `GET /api/memory/relationship-style`：生成 schema 的外壳 + 视图收窄。 */
type RelationshipStyleEnvelope = ApiEnvelope<'RelationshipStyleResponse', {
  style_ids?: string[]
  style_labels?: string[]
  forming?: boolean
  reasons?: string[]
  valid_until?: string
}>

export async function getRelationshipStyle(): Promise<RelationshipStyle> {
  const data = await apiGet<RelationshipStyleEnvelope>('/api/memory/relationship-style')
    .catch(reraise('关系气质读取失败'))
  return {
    style_ids: data.style_ids ?? [],
    style_labels: data.style_labels ?? [],
    forming: Boolean(data.forming),
    reasons: data.reasons ?? [],
    valid_until: String(data.valid_until ?? ''),
  }
}

export async function blockRelationshipStyle(style: string): Promise<void> {
  await apiPost<ApiEnvelope<'RelationshipStyleBlockResponse'>>(
    `/api/memory/relationship-style/${style}/block`,
  ).catch(reraise('屏蔽失败'))
}

export async function unblockRelationshipStyle(style: string): Promise<void> {
  await apiDelete<ApiEnvelope<'RelationshipStyleBlockResponse'>>(
    `/api/memory/relationship-style/${style}/block`,
  ).catch(reraise('撤销失败'))
}

export interface DomainTrustItem {
  domain: string
  label: string
  value: number
  reasons: { event_id: number; delta: number; occurred_at: string }[]
}

/** `GET /api/memory/domain-trust`：生成 schema 的外壳 + 视图收窄。 */
type DomainTrustEnvelope = ApiEnvelope<'DomainTrustResponse', { domains?: DomainTrustItem[] }>

/** L05 五域信任：高层可依赖程度 + 每域最多 2 条来源（不返回内部权重）。 */
export async function getDomainTrust(): Promise<DomainTrustItem[]> {
  const data = await apiGet<DomainTrustEnvelope>('/api/memory/domain-trust')
    .catch(reraise('领域信任读取失败'))
  const domains: DomainTrustItem[] = Array.isArray(data.domains) ? data.domains : []
  return domains.map((item: DomainTrustItem) => ({
    domain: String(item.domain),
    label: String(item.label),
    value: Number(item.value ?? 0),
    reasons: item.reasons ?? [],
  }))
}
