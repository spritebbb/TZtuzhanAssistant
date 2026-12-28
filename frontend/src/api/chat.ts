// 对话 API（SSE 流式）
import { apiJson, reraise, type ApiEnvelope } from './client'
import { apiFetch } from './index'
import type { MessageExplanation } from './sessions'

export interface ChatCallbacks {
  onPiece?: (piece: string) => void
  onDone?: (text: string, replyId?: number) => void
  onError?: (err: string, replyId?: number) => void
  onReset?: () => void
  onImageStart?: () => void
  onImageUrl?: (url: string) => void
  onConfirmRequest?: (req: any) => void
  onTool?: (event: ToolProgressEvent) => void
  onExplanation?: (value: MessageExplanation) => void
}

// 工具循环进度事件（后端 run_tool_loop 通过 on_progress 推送）
// interim：工具选择轮的过渡语片段，直接上屏；interim_reset：过渡语清空，
// 最终正文流式前调用（保证气泡内容=持久化正文，过渡语不落库）
export interface ToolProgressEvent {
  type: 'thinking' | 'tool' | 'tool_done' | 'interim' | 'interim_reset'
  name?: string
  text?: string
}

export async function streamChat(
  text: string,
  sessionId: string | null,
  signal: AbortSignal,
  cb: ChatCallbacks,
  image?: string | null,
  requestId?: string,
  ephemeral = false,
  regenerate = false,
  replaceReplyId?: number,
): Promise<void> {
  const body = new URLSearchParams()
  body.set('text', text)
  if (sessionId) body.set('session_id', sessionId)
  if (image) body.set('image', image)
  // A transport retry reuses this body. A deliberate new send gets a fresh ID.
  body.set('request_id', requestId || crypto.randomUUID())
  if (ephemeral) body.set('ephemeral', 'true')
  if (regenerate) body.set('regenerate', 'true')
  if (replaceReplyId) body.set('replace_reply_id', String(replaceReplyId))

  // SSE：必须拿原始 Response 读流，不能走 apiJson（它会整体吞掉响应体）
  const res = await apiFetch('/api/chat', {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: body.toString(),
    signal,
  })
  if (!res.ok || !res.body) {
    if (res.status === 429 && regenerate) throw new Error('刚刚已重新生成，请稍后再试')
    if (res.status === 409) throw new Error('请求处理中或会话已更新，请刷新会话')
    throw new Error('HTTP ' + res.status)
  }

  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buf = ''
  let finished = false
  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    buf += decoder.decode(value, { stream: true })
    let idx: number
    while ((idx = buf.indexOf('\n\n')) >= 0) {
      const chunk = buf.slice(0, idx)
      buf = buf.slice(idx + 2)
      if (!chunk.startsWith('data: ')) continue
      try {
        const obj = JSON.parse(chunk.slice(6))
        if (obj.image_start) cb.onImageStart?.()
        else if (obj.image_url) cb.onImageUrl?.(obj.image_url)
        else if (obj.confirm_request) cb.onConfirmRequest?.(obj.confirm_request)
        else if (obj.tool) cb.onTool?.(obj.tool)
        else if (obj.explanation) cb.onExplanation?.(obj.explanation)
        else if (obj.piece !== undefined) cb.onPiece?.(obj.piece)
        else if (obj.done !== undefined) {
          finished = true
          cb.onDone?.(obj.done, obj.reply_id)
        } else if (obj.reset) cb.onReset?.()
        else if (obj.error) {
          finished = true
          cb.onError?.(obj.error, obj.reply_id)
        }
      } catch { /* ignore malformed chunk */ }
    }
  }
  if (!finished) throw new TypeError('连接已中断，尚未收到最终结果')
}

// 识图：返回描述 + 落盘后的图片 URL（图片已由后端存到 data/imgs/，前端可持久化展示）
export interface VisionResult {
  description: string
  imageUrl: string | null
}

/** `POST /api/vision`：生成 schema 的外壳 + 视图收窄。 */
type VisionEnvelope = ApiEnvelope<'VisionResponse', { image_url?: string | null }>

// 38项#32 整轮反馈：标记「这轮回答不好」→ reply_quality 学习候选
// （整轮方案：后端自己定位最近一轮，前端不传消息 id）
export async function sendReplyFeedback(reason?: string): Promise<{ id: number; duplicate: boolean }> {
  const data = await apiJson<ApiEnvelope<'ChatFeedbackResponse'>>('/api/chat/feedback', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(reason ? { reason } : {}),
  }).catch(reraise('反馈失败，稍后再试'))
  if (!data.ok) throw new Error(data.error || '反馈失败，稍后再试')
  return { id: Number(data.id ?? 0), duplicate: Boolean(data.duplicate) }
}

export async function uploadVision(
  file: File,
  options?: { ephemeral?: boolean; signal?: AbortSignal },
): Promise<VisionResult> {
  const fd = new FormData()
  fd.append('file', file)
  if (options?.ephemeral) fd.append('ephemeral', 'true')
  const d = await apiJson<VisionEnvelope>('/api/vision', {
    method: 'POST',
    body: fd,
    signal: options?.signal,
  }).catch(reraise('识图失败'))
  if (!d.description) throw new Error(d.error || '识图失败')
  return { description: d.description, imageUrl: d.image_url ?? null }
}
