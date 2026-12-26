import {
  ApiError, apiDelete, apiGet, apiPatch, apiPost, apiPut, reraise, type ApiEnvelope,
} from './client'

export interface FactItem {
  id: number
  version?: string
  content: string
  ts: string
  source_type: 'legacy' | 'conversation_inference' | 'user_correction' | string
  source_message_ids: string
  confidence: number
  verified_at: string | null
  expires_at: string | null
  pinned: number
  surface_policy: 'normal' | 'do_not_proactively_surface' | 'never_surface'
  status: 'active' | 'pending_confirmation'
  conflicts_with_fact_id: number | null
  conflicting_content: string | null
}

/** `GET /api/memory/facts`：生成 schema 的外壳 + 视图收窄。 */
type FactListEnvelope = ApiEnvelope<'FactListResponse', { facts?: FactItem[] }>

export async function getFacts(limit = 200): Promise<FactItem[]> {
  const data = await apiGet<FactListEnvelope>(`/api/memory/facts?limit=${limit}`)
    .catch(reraise('记忆读取失败'))
  return Array.isArray(data.facts) ? data.facts : []
}

export async function updateFact(id: number, content: string, expectedVersion?: string): Promise<void> {
  await apiPut<ApiEnvelope<'OkResponse'>>(`/api/memory/facts/${id}`, {
    content, expected_version: expectedVersion,
  })
    .catch(reraise('改写失败'))
}

export async function deleteFact(id: number, expectedVersion?: string): Promise<void> {
  const query = expectedVersion ? `?expected_version=${encodeURIComponent(expectedVersion)}` : ''
  try {
    await apiDelete<ApiEnvelope<'OkResponse'>>(`/api/memory/facts/${id}${query}`)
  } catch (error) {
    if (error instanceof ApiError && error.status === 409) {
      throw new Error(error.detail || '这条记忆已变化，请刷新后再删')
    }
    throw new Error(error instanceof ApiError && error.status === 404 ? '这条记忆不存在' : '删除失败')
  }
}

export async function updateFactSurfacePolicy(
  id: number,
  surfacePolicy: 'normal' | 'do_not_proactively_surface',
): Promise<void> {
  await apiPatch<ApiEnvelope<'OkResponse'>>(`/api/memory/facts/${id}/surface-policy`, {
    surface_policy: surfacePolicy,
  }).catch(reraise('呈现策略更新失败'))
}

export async function updateFactPinned(id: number, pinned: boolean): Promise<void> {
  await apiPatch<ApiEnvelope<'OkResponse'>>(`/api/memory/facts/${id}/pinned`, { pinned })
    .catch(reraise('固定设置更新失败'))
}

export async function resolveFactConflict(
  id: number,
  action: 'accept_new' | 'keep_existing',
): Promise<void> {
  await apiPost<ApiEnvelope<'FactConflictResolutionResponse'>>(
    `/api/memory/facts/${id}/resolve-conflict`,
    { action },
  ).catch(reraise('冲突记忆确认失败'))
}

export interface HerProfileSection {
  key: string
  label: string
  items: string[]
}

/** `GET /api/memory/her-profile`：生成 schema 的外壳 + 视图收窄。 */
type HerProfileEnvelope = ApiEnvelope<'HerProfileResponse', { sections?: HerProfileSection[] }>

export async function getHerProfile(): Promise<HerProfileSection[]> {
  const data = await apiGet<HerProfileEnvelope>('/api/memory/her-profile')
    .catch(reraise('她的侧面读取失败'))
  return Array.isArray(data.sections) ? data.sections : []
}

export interface UserTerm {
  id: number
  term: string
  category: string
  meaning: string
  count: number
}

export interface StyleMapEntry {
  id: number
  situation: string
  style: string
  count: number
}

export interface InteractionStyle {
  style: string
  terms: UserTerm[]
  styleMap: StyleMapEntry[]
}

/** `GET /api/memory/interaction-style`：生成 schema 的外壳 + 视图收窄。 */
type InteractionStyleEnvelope = ApiEnvelope<'InteractionStyleResponse', {
  style?: string
  terms?: UserTerm[]
  style_map?: StyleMapEntry[]
}>

export async function getInteractionStyle(): Promise<InteractionStyle> {
  const data = await apiGet<InteractionStyleEnvelope>('/api/memory/interaction-style')
    .catch(reraise('互动偏好读取失败'))
  return {
    style: String(data.style ?? ''),
    terms: Array.isArray(data.terms) ? data.terms : [],
    styleMap: Array.isArray(data.style_map) ? data.style_map : [],
  }
}

export async function resetInteractionStyle(): Promise<void> {
  await apiDelete<ApiEnvelope<'OkResponse'>>('/api/memory/interaction-style')
    .catch(reraise('重置失败'))
}

export async function deleteUserTerm(id: number): Promise<void> {
  await apiDelete<ApiEnvelope<'OkResponse'>>(`/api/memory/terms/${id}`).catch(reraise('删除失败'))
}

export async function deleteStyleMapEntry(id: number): Promise<void> {
  try {
    await apiDelete<ApiEnvelope<'OkResponse'>>(`/api/memory/style-map/${id}`)
  } catch (error) {
    throw new Error(
      error instanceof ApiError && error.status === 404 ? '这条表达观察不存在' : '删除失败',
    )
  }
}

export interface PendingThought {
  id: number
  kind: string
  content: string
  earliest_at: string
  expires_at: string | null
  priority: number
  attempts: number
  max_attempts: number
  status: string
}

export interface PendingThoughtsData {
  thoughts: PendingThought[]
  stats: { total: number; pending: number; expressed: number; dismissed: number }
}

/** `GET /api/memory/pending-thoughts`：生成 schema 的外壳 + 视图收窄。 */
type PendingThoughtsEnvelope = ApiEnvelope<'PendingThoughtsResponse', {
  thoughts?: PendingThought[]
  stats?: PendingThoughtsData['stats']
}>

export async function getPendingThoughts(): Promise<PendingThoughtsData> {
  const data = await apiGet<PendingThoughtsEnvelope>('/api/memory/pending-thoughts')
    .catch(reraise('心事读取失败'))
  return {
    thoughts: Array.isArray(data.thoughts) ? data.thoughts : [],
    stats: data.stats ?? { total: 0, pending: 0, expressed: 0, dismissed: 0 },
  }
}

export async function dismissPendingThought(id: number): Promise<void> {
  await apiPost<ApiEnvelope<'OkResponse'>>(`/api/memory/pending-thoughts/${id}/dismiss`)
    .catch(reraise('放下失败'))
}

// ---- 38项#32 反馈记录：reply_quality 学习候选的查看 / 确认 / 删除 ----

export interface LearningCandidateValue {
  turn?: string
  reason?: string
  [key: string]: unknown
}

export interface LearningCandidate {
  id: number
  type: string
  value: LearningCandidateValue
  confidence: number
  status: 'candidate' | 'active' | 'revoked' | 'expired'
  created_at: string
  expires_at: string | null
}

/** `GET /api/memory/learning-candidates`：生成 schema 的外壳 + 视图收窄。 */
type LearningCandidateListEnvelope = ApiEnvelope<'LearningCandidateListResponse', {
  items?: LearningCandidate[]
}>

export async function getLearningCandidates(includeRevoked = false): Promise<LearningCandidate[]> {
  const query = includeRevoked ? '?include_revoked=true' : ''
  const data = await apiGet<LearningCandidateListEnvelope>(`/api/memory/learning-candidates${query}`)
    .catch(reraise('反馈记录读取失败'))
  return Array.isArray(data.items) ? data.items : []
}

export async function confirmLearningCandidate(id: number): Promise<void> {
  await apiPost<ApiEnvelope<'LearningCandidateActionResponse'>>(
    `/api/memory/learning-candidates/${id}/confirm`,
  ).catch(reraise('确认失败，稍后再试'))
}

export async function revokeLearningCandidate(id: number): Promise<void> {
  try {
    await apiDelete<ApiEnvelope<'LearningCandidateActionResponse'>>(
      `/api/memory/learning-candidates/${id}`,
    )
  } catch (error) {
    throw new Error(
      error instanceof ApiError && error.status === 404 ? '这条反馈不存在' : '删除失败，稍后再试',
    )
  }
}
