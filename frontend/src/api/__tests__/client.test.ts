// Phase 2 Slice 2.3：强类型客户端回归（client.ts）
//
// 只测**行为**：成功取 JSON、非 2xx 抛 ApiError 并抽出后端文案、
// 423 仍由 apiFetch 唤起全局锁屏（锁面板自身放行）。
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError, apiGet, apiJson, apiPost } from '../client'
import { deleteFact, updateFact } from '../memory'
import { downloadRelationshipBundle } from '../relationship'
import { resetUser } from '../sessions'

const fetchMock = vi.fn()

/** 最小 Response 替身：只带 client 用到的 ok/status/json。 */
function reply(status: number, body: unknown): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  } as unknown as Response
}

function lastCall(): unknown[] {
  const calls = fetchMock.mock.calls as unknown[][]
  return calls[calls.length - 1] ?? []
}

function lastInit(): RequestInit {
  return (lastCall()[1] ?? {}) as RequestInit
}

function lastUrl(): string {
  return String(lastCall()[0] ?? '')
}

describe('apiJson / apiGet / apiPost', () => {
  beforeEach(() => {
    fetchMock.mockReset()
    vi.stubGlobal('fetch', fetchMock)
  })

  it('requires a separate confirmation for device-wide files', async () => {
    fetchMock.mockResolvedValue(reply(200, { ok: true, reset: {} }))
    await resetUser()
    expect(lastUrl()).toMatch(/\/api\/user\/reset$/)
    await resetUser(true)
    expect(lastUrl()).toMatch(/reset\?deep=true$/)
    await resetUser(true, true)
    expect(lastUrl()).toMatch(/reset\?deep=true&clear_shared=true$/)
    await expect(resetUser(false, true)).rejects.toThrow('深度重置')
    expect(fetchMock).toHaveBeenCalledTimes(3)
  })

  it('apiJson 成功时返回解析后的 JSON', async () => {
    fetchMock.mockResolvedValue(reply(200, { ok: true, has_backup: true }))
    const data = await apiJson<{ ok: boolean; has_backup: boolean }>('/api/backup/status')
    expect(data).toEqual({ ok: true, has_backup: true })
    expect(lastUrl()).toContain('/api/backup/status')
  })

  it('sends the displayed fact version and surfaces stale-delete errors', async () => {
    fetchMock.mockResolvedValueOnce(reply(200, { ok: true }))
    await updateFact(7, '新地址', 'v1')
    expect(lastInit().method).toBe('PUT')
    expect(JSON.parse(String(lastInit().body))).toEqual({ content: '新地址', expected_version: 'v1' })
    fetchMock.mockResolvedValueOnce(reply(409, { ok: false, error: '记忆已变化，请刷新后再删' }))
    await expect(deleteFact(7, 'v2')).rejects.toThrow('记忆已变化，请刷新后再删')
    expect(lastInit().method).toBe('DELETE')
    expect(lastUrl()).toContain('/api/memory/facts/7?expected_version=v2')
  })

  it('选择性导出保留类别参数，空选择不发完整导出请求', async () => {
    await expect(downloadRelationshipBundle('')).rejects.toThrow('至少选择')
    expect(fetchMock).not.toHaveBeenCalled()
    fetchMock.mockImplementation(async () => new Response('{}'))
    await downloadRelationshipBundle('events,memory')
    expect(lastUrl()).toContain('/api/relationship/export?categories=events%2Cmemory')
    await downloadRelationshipBundle()
    expect(lastUrl()).toMatch(/\/api\/relationship\/export$/)
  })

  it('apiGet 用 GET，apiPost 带 JSON body 与 Content-Type', async () => {
    fetchMock.mockResolvedValue(reply(200, { ok: true }))
    await apiGet('/api/unlocks')
    expect(lastInit().method).toBe('GET')

    fetchMock.mockResolvedValue(reply(200, { ok: true, grant_id: 7 }))
    const data = await apiPost<{ ok: boolean; grant_id: number }>('/api/shared', {
      resource_type: 'kb_document',
      resource_id: 5,
    })
    expect(data.grant_id).toBe(7)
    expect(lastInit().method).toBe('POST')
    expect(lastInit().body).toBe('{"resource_type":"kb_document","resource_id":5}')
    expect(new Headers(lastInit().headers).get('Content-Type')).toBe('application/json')
  })

  it('空响应体（204/无正文）返回空对象而不是抛错', async () => {
    fetchMock.mockResolvedValue({
      ok: true,
      status: 204,
      json: async () => {
        throw new SyntaxError('Unexpected end of JSON input')
      },
    } as unknown as Response)
    await expect(apiJson('/api/lock')).resolves.toEqual({})
  })
})

describe('ApiError 文案抽取', () => {
  beforeEach(() => {
    fetchMock.mockReset()
    vi.stubGlobal('fetch', fetchMock)
  })

  it('非 2xx 的 {error} 变成 ApiError.detail 与 message', async () => {
    fetchMock.mockResolvedValue(reply(400, { ok: false, error: '口令不对' }))
    const error = await apiJson('/api/lock/unlock').catch((e: unknown) => e)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toBeInstanceOf(Error)
    const apiError = error as ApiError
    expect(apiError.status).toBe(400)
    expect(apiError.detail).toBe('口令不对')
    expect(apiError.message).toBe('口令不对')
    expect(apiError.body).toEqual({ ok: false, error: '口令不对' })
  })

  it('FastAPI 校验错误（detail 是数组）取第一条 msg', async () => {
    fetchMock.mockResolvedValue(reply(422, {
      detail: [{ loc: ['body', 'title'], msg: 'field required', type: 'value_error.missing' }],
    }))
    const apiError = await apiJson('/api/memory/facts', { method: 'POST' }).catch((e: unknown) => e) as ApiError
    expect(apiError).toBeInstanceOf(ApiError)
    expect(apiError.status).toBe(422)
    expect(apiError.detail).toBe('field required')
  })

  it('没有可识别文案时退回 HTTP 状态码', async () => {
    fetchMock.mockResolvedValue(reply(500, {}))
    const apiError = await apiGet('/api/meta').catch((e: unknown) => e) as ApiError
    expect(apiError).toBeInstanceOf(ApiError)
    expect(apiError.detail).toBe('')
    expect(apiError.message).toBe('HTTP 500')
  })
})

describe('423 应用锁', () => {
  beforeEach(() => {
    fetchMock.mockReset()
    vi.stubGlobal('fetch', fetchMock)
  })

  it('业务接口 423 唤起全局锁屏事件，并抛 status=423 的 ApiError', async () => {
    const locked = vi.fn()
    window.addEventListener('tztuzhan:app-locked', locked)
    fetchMock.mockResolvedValue(reply(423, { ok: false, error: '应用已锁定' }))

    const apiError = await apiJson('/api/meta').catch((e: unknown) => e) as ApiError

    expect(apiError).toBeInstanceOf(ApiError)
    expect(apiError.status).toBe(423)
    expect(apiError.detail).toBe('应用已锁定')
    expect(locked).toHaveBeenCalledTimes(1)
    window.removeEventListener('tztuzhan:app-locked', locked)
  })

  it('锁面板自身（/api/lock*）423 不触发全局锁屏，避免自我递归', async () => {
    const locked = vi.fn()
    window.addEventListener('tztuzhan:app-locked', locked)
    fetchMock.mockResolvedValue(reply(423, { ok: false, error: '应用已锁定' }))

    const apiError = await apiPost('/api/lock/unlock', { method: 'local' })
      .catch((e: unknown) => e) as ApiError

    expect(apiError).toBeInstanceOf(ApiError)
    expect(apiError.status).toBe(423)
    expect(locked).not.toHaveBeenCalled()
    window.removeEventListener('tztuzhan:app-locked', locked)
  })
})
