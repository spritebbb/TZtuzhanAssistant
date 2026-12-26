// L16 可选择共享：默认一切隔离，只有用户明确「分享给某角色」才建立授权（首期只读）。
import { apiDelete, apiGet, apiPost, reraise, type ApiEnvelope } from './client'

export interface ShareGrant {
  grantee: string
  permission: string
  revoked: boolean
}

export interface ShareItem {
  id: number
  resource_type: string
  resource_id: number
  version: number
  revoked: boolean
  grants: ShareGrant[]
}

/** `GET /api/shared`：生成 schema 的外壳 + 视图收窄。 */
type SharedListEnvelope = ApiEnvelope<'SharedResourceListResponse', { shares?: ShareItem[] }>

export async function listShares(): Promise<ShareItem[]> {
  const data = await apiGet<SharedListEnvelope>('/api/shared').catch(reraise('共享清单读取失败'))
  return Array.isArray(data.shares) ? data.shares : []
}

export async function shareResource(
  resourceType: string,
  resourceId: number,
  granteePersona: string,
): Promise<boolean> {
  try {
    await apiPost<ApiEnvelope<'SharedResourceGrantResponse'>>('/api/shared', {
      resource_type: resourceType,
      resource_id: resourceId,
      grantee_persona: granteePersona,
    })
    return true
  } catch {
    return false
  }
}

export async function revokeShare(
  resourceType: string,
  resourceId: number,
  granteePersona?: string,
): Promise<boolean> {
  const suffix = granteePersona ? `?grantee=${encodeURIComponent(granteePersona)}` : ''
  try {
    await apiDelete<ApiEnvelope<'SharedResourceRevokeResponse'>>(
      `/api/shared/${resourceType}/${resourceId}${suffix}`,
    )
    return true
  } catch {
    return false
  }
}
