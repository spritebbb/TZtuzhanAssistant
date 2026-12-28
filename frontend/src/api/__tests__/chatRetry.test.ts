import { beforeEach, describe, expect, it, vi } from 'vitest'
import { streamChat } from '../chat'
import { apiFetch } from '../index'

vi.mock('../index', () => ({ apiFetch: vi.fn() }))

describe('chat transport identity', () => {
  const fetch = vi.mocked(apiFetch)
  const signal = new AbortController().signal
  const form = (index: number) => new URLSearchParams(String(fetch.mock.calls[index][1]?.body))
  beforeEach(() => {
    fetch.mockReset()
    fetch.mockImplementation(async () => new Response('data: {"done":"answer","reply_id":13}\n\n'))
  })

  it('reuses the supplied key on replay and generates independent keys for new sends', async () => {
    for (const key of ['one', 'one', undefined, undefined]) {
      await streamChat('same', 'current', signal, {}, null, key)
    }
    expect(form(0).get('request_id')).toBe('one')
    expect(form(1).toString()).toBe(form(0).toString())
    expect(form(2).get('request_id')).toBeTruthy()
    expect(form(2).get('request_id')).not.toBe(form(3).get('request_id'))
  })

  it('treats an interrupted stream as an unknown outcome', async () => {
    fetch.mockResolvedValueOnce(new Response('data: {"piece":"partial"}\n\n'))
    await expect(streamChat('same', 'current', signal, {}, null, 'retry')).rejects.toThrow(TypeError)
  })

  it('targets an exact saved answer and accepts the new ID', async () => {
    const onDone = vi.fn()
    await streamChat('', 'current', signal, { onDone }, null, 'change', false, true, 12)
    expect(form(0).get('regenerate')).toBe('true')
    expect(form(0).get('replace_reply_id')).toBe('12')
    expect(onDone).toHaveBeenCalledWith('answer', 13)
    fetch.mockResolvedValueOnce(new Response(null, { status: 429 }))
    await expect(streamChat('', 'current', signal, {}, null, 'again', false, true, 13))
      .rejects.toThrow('稍后再试')
  })
})
