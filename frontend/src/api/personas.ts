import { apiGet, apiJson, reraise, type ApiEnvelope } from './client'

export interface PersonaProfile {
  id: string
  name: string
  subtitle: string
  theme: 'dark' | 'light'
  voice: string
  motion_enabled?: boolean
  active: boolean
  created_at: number
}

/** `GET /api/personas`：生成 schema 的外壳 + 视图收窄。 */
type PersonaListEnvelope = ApiEnvelope<'PersonaListResponse', {
  active: PersonaProfile
  personas?: PersonaProfile[]
}>
/** 人格详情（切换/导入/保存共用）：生成 schema 的外壳 + 视图收窄。 */
type PersonaDetailEnvelope = ApiEnvelope<'PersonaDetailResponse', { persona: PersonaProfile }>
/** `POST /api/personas/convert-stcard`：生成 schema 的外壳 + 视图收窄。 */
type PersonaConvertEnvelope = ApiEnvelope<'PersonaConvertResponse', {
  markdown: string
  name: string
  warnings?: string[]
}>
/** `POST /api/personas/generate`：生成 schema 的外壳 + 视图收窄。 */
type PersonaGenerateEnvelope = ApiEnvelope<'PersonaGenerateResponse', {
  markdown: string
  name: string
}>

export async function listPersonas(): Promise<{ active: PersonaProfile; personas: PersonaProfile[] }> {
  const data = await apiGet<PersonaListEnvelope>('/api/personas').catch(reraise('读取人格列表失败'))
  if (!data.ok) throw new Error(data.error || '读取人格列表失败')
  return { active: data.active, personas: data.personas ?? [] }
}

export async function activatePersona(id: string): Promise<PersonaProfile> {
  const data = await apiJson<PersonaDetailEnvelope>(
    `/api/personas/${encodeURIComponent(id)}/activate`,
    { method: 'POST' },
  ).catch(reraise('切换人格失败'))
  if (!data.ok) throw new Error(data.error || '切换人格失败')
  return data.persona
}

export async function importPersona(file: File): Promise<PersonaProfile> {
  const form = new FormData()
  form.append('file', file)
  const data = await apiJson<PersonaDetailEnvelope>('/api/personas/import', {
    method: 'POST',
    body: form,
  }).catch(reraise('导入人格卡失败'))
  if (!data.ok) throw new Error(data.error || '导入人格卡失败')
  return data.persona
}

/** ST 卡导入向导：卡 → 菟菚人格卡 markdown 预览（不入库，用户确认后走 importPersona）。 */
export async function convertStCard(file: File): Promise<{ markdown: string; name: string; warnings: string[] }> {
  const form = new FormData()
  form.append('file', file)
  const data = await apiJson<PersonaConvertEnvelope>('/api/personas/convert-stcard', {
    method: 'POST',
    body: form,
  }).catch(reraise('ST 卡转换失败'))
  if (!data.ok) throw new Error(data.error || 'ST 卡转换失败')
  return {
    markdown: String(data.markdown || ''),
    name: String(data.name || ''),
    warnings: Array.isArray(data.warnings) ? data.warnings : [],
  }
}

export async function generatePersona(brief: string): Promise<{ markdown: string; name: string }> {
  const data = await apiJson<PersonaGenerateEnvelope>('/api/personas/generate', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ brief }),
  }).catch(reraise('生成人格卡失败'))
  if (!data.ok) throw new Error(data.error || '生成人格卡失败')
  return { markdown: data.markdown, name: data.name }
}

export async function updatePersona(id: string, updates: Partial<PersonaProfile>): Promise<PersonaProfile> {
  const data = await apiJson<PersonaDetailEnvelope>(`/api/personas/${encodeURIComponent(id)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(updates),
  }).catch(reraise('保存人格设置失败'))
  if (!data.ok) throw new Error(data.error || '保存人格设置失败')
  return data.persona
}
