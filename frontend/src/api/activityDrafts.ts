import { apiPost, reraise, type ApiEnvelope, type ApiSchemas } from './client'

/** F06 可确认的活动草稿（后端签名短期引用，20 分钟过期）。 */
export interface ActivityDraft {
  draft_id: string
  kind: 'goal' | 'writing' | 'song_list' | 'book_list' | string
  title: string
  payload: Record<string, string>
  expires_at: string
}

/**
 * 确认草稿的响应——直接就是生成 schema 的 `ActivityDraftConfirmResponse`
 * （原手写的同名信封与它一字不差，已删除以免两处漂移）。
 */
export type DraftConfirmResult = ApiSchemas['ActivityDraftConfirmResponse']

export async function confirmActivityDraft(
  draftId: string,
  patch: { title?: string; payload?: Record<string, string> } = {},
): Promise<DraftConfirmResult> {
  const data = await apiPost<ApiEnvelope<'ActivityDraftConfirmResponse'>>(
    '/api/activity-drafts/confirm',
    {
      draft_id: draftId,
      title: patch.title ?? null,
      payload: patch.payload ?? null,
    },
  ).catch(reraise('确认失败'))
  if (!data.ok) throw new Error(data.error || '确认失败')
  return data
}
