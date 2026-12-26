import { apiGet, reraise, type ApiEnvelope } from './client'

export interface ArtifactItem {
  id: number
  artifact_type: string
  source_type: string
  source_id: number
  title: string
  content: string
  version: number
  created_at: string
  updated_at: string
}

/** `GET /api/artifacts`：生成 schema 的外壳 + 视图收窄。 */
type ArtifactListEnvelope = ApiEnvelope<'ArtifactListResponse', { artifacts?: ArtifactItem[] }>

export async function listArtifacts(limit = 50): Promise<ArtifactItem[]> {
  const data = await apiGet<ArtifactListEnvelope>(`/api/artifacts?limit=${limit}`)
    .catch(reraise('我们的角落读取失败'))
  return Array.isArray(data.artifacts) ? data.artifacts : []
}
