import {
  apiDelete, apiGet, apiMessage, apiPost, reraise, type ApiEnvelope,
} from './client'

export interface KnowledgeDocument {
  id: number
  filename: string
  format: string
  size_bytes: number
  chunk_count: number
  ts: string
}

export interface UploadResult {
  ok: boolean
  document?: KnowledgeDocument & { indexed?: number }
  error?: string
}

/** `GET /api/knowledge/documents`：生成 schema 的外壳 + 视图收窄。 */
type KnowledgeDocumentListEnvelope = ApiEnvelope<'KnowledgeDocumentListResponse', {
  documents?: KnowledgeDocument[]
}>
/** `POST /api/knowledge/upload`：生成 schema 的外壳 + 视图收窄。 */
type KnowledgeUploadEnvelope = ApiEnvelope<'KnowledgeUploadResponse', {
  document?: KnowledgeDocument & { indexed?: number }
}>

export async function listKnowledgeDocuments(): Promise<KnowledgeDocument[]> {
  const data = await apiGet<KnowledgeDocumentListEnvelope>('/api/knowledge/documents')
    .catch(reraise('知识库读取失败'))
  return data.documents ?? []
}

export async function uploadKnowledgeDocument(file: File): Promise<UploadResult> {
  const form = new FormData()
  form.append('file', file)
  try {
    const data = await apiPost<KnowledgeUploadEnvelope>('/api/knowledge/upload', form)
    return { ok: Boolean(data.ok), document: data.document }
  } catch (error) {
    return { ok: false, error: apiMessage(error, '上传失败，过会儿再试') }
  }
}

export async function deleteKnowledgeDocument(id: number): Promise<boolean> {
  try {
    const data = await apiDelete<ApiEnvelope<'OkResponse'>>(`/api/knowledge/documents/${id}`)
    return Boolean(data.ok)
  } catch {
    return false
  }
}

/** L01 网页导入：返回 job_id（worker 抓取解析，可查询与取消）。 */
type KnowledgeImportEnvelope = ApiEnvelope<'KnowledgeImportJobResponse', {
  job_id: string
  status: string
  document_id?: number
}>

export async function importKnowledgeUrl(url: string): Promise<{ job_id: string; status: string }> {
  const data = await apiPost<KnowledgeImportEnvelope>('/api/knowledge/import-url', { url })
    .catch(reraise('网页导入失败'))
  if (!data.ok) throw new Error(data.error || '网页导入失败')
  return { job_id: data.job_id, status: data.status }
}

export async function getImportJob(jobId: string): Promise<{ status: string; error?: string; document_id?: number }> {
  const data = await apiGet<KnowledgeImportEnvelope>(`/api/knowledge/import-jobs/${jobId}`)
    .catch(reraise('任务查询失败'))
  if (!data.ok) throw new Error(data.error || '任务查询失败')
  return data
}

export async function cancelImportJob(jobId: string): Promise<void> {
  await apiPost<ApiEnvelope<'OkResponse'>>(`/api/knowledge/import-jobs/${jobId}/cancel`)
    .catch(reraise('取消失败'))
}
