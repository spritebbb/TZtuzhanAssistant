import {
  apiDelete, apiGet, apiPost, reraise, type ApiEnvelope,
} from './client'
import { apiFetch } from './index'

export interface BundlePreview {
  ok: boolean
  errors: string[]
  counts: Record<string, number>
  documents_without_originals?: number
  total: number
  kv_exported: number
  kv_skipped?: number
  target_user_id: string
  source_user_id: string | null
}

export function exportRelationshipUrl(): string {
  return '/api/relationship/export'
}

export async function downloadRelationshipBundle(
  categories?: string,
): Promise<{ blob: Blob; filename: string }> {
  if (categories !== undefined && !categories.trim()) throw new Error('请至少选择一个导出类别')
  const path = categories === undefined
    ? exportRelationshipUrl()
    : `${exportRelationshipUrl()}?categories=${encodeURIComponent(categories)}`
  const res = await apiFetch(path)
  if (!res.ok) {
    let message = `导出失败（HTTP ${res.status}）`
    try {
      const body = await res.json() as { error?: string }
      if (body?.error) message = body.error
    } catch { /* ignore non-json error */ }
    throw new Error(message)
  }
  const cd = res.headers.get('content-disposition') || ''
  const match = cd.match(/filename="?([^"]+)"?/i)
  return {
    blob: await res.blob(),
    filename: match?.[1] ? decodeURIComponent(match[1]) : 'relationship-bundle.json',
  }
}

/** `POST /api/relationship/restore/preview`：生成 schema 的外壳 + 视图收窄。 */
type RestorePreviewEnvelope = ApiEnvelope<'RestorePreviewResponse', { preview?: BundlePreview }>
/** `POST /api/relationship/restore`：生成 schema 的外壳 + 视图收窄。 */
type RestoreEnvelope = ApiEnvelope<'RestoreResponse', { total: number }>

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
