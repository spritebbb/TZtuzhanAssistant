// ChatView 识图上传行为回归（M9 波次0 首切片）：
// - 上传成功：以「图片背景参考」包装视觉描述发送，图片 URL 随消息保持；
// - 上传失败：不发送对话，气泡显示失败提示（沿用不留痕禁止上传等既有行为）。
// 通过真实 ChatInput 的 file 事件触发 handleImageFile，断言行为而非源码字符串。
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../../api/chat', () => ({
  streamChat: vi.fn(async () => undefined),
  uploadVision: vi.fn(async () => ({ description: '', imageUrl: null })),
}))
vi.mock('../../api/sessions', () => ({
  CURRENT_SESSION_ID: 'current',
  getMessages: vi.fn(async () => []),
  truncateSession: vi.fn(),
  openInitiativeStream: vi.fn(() => ({ close: () => {} })),
}))
vi.mock('../../api', () => ({
  ensureBaseUrl: vi.fn(async () => undefined),
  getApiUrl: (p: string) => p,
  apiFetch: vi.fn(async () => ({ json: async () => ({}) })),
}))
import { getMessages, truncateSession } from '../../api/sessions'
import { streamChat, uploadVision } from '../../api/chat'
import ChatInput from '../ChatInput.vue'
import ChatView from '../ChatView.vue'

const mockUpload = vi.mocked(uploadVision)
const mockStream = vi.mocked(streamChat)

function mountView(sessionId: string | null = null) {
  return mount(ChatView, {
    props: { sessionId },
    global: {
      stubs: {
        ToolBar: true,
        ConfirmPanel: true,
        Portrait: true,
      },
    },
  })
}

function fakePngFile() {
  return new File(['fake-png-bytes'], 'cat.png', { type: 'image/png' })
}

describe('ChatView 欢迎卡导流（NP-04）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('空会话渲染三个导流 chips，点击只预填草稿不自动发送', async () => {
    const wrapper = mountView()
    await flushPromises()
    const chips = wrapper.findAll('.hint-chip')
    expect(chips.map((c) => c.text())).toEqual(['你会什么？', '帮我记住一件事', '查天气'])

    await chips[0].trigger('click')
    expect(wrapper.findComponent(ChatInput).props('input')).toBe('新手教程')
    expect(mockStream).not.toHaveBeenCalled()

    await chips[1].trigger('click')
    expect(wrapper.findComponent(ChatInput).props('input')).toBe('记住：我喜欢')

    await chips[2].trigger('click')
    expect(wrapper.findComponent(ChatInput).props('input')).toBe('帮我查一下今天襄阳的天气')
  })

  it('预期管理文案与能力演示指引存在', async () => {
    const wrapper = mountView()
    await flushPromises()
    const emptyText = wrapper.get('.empty').text()
    expect(emptyText).toContain('关系是攒出来的')
    expect(emptyText).toContain('能力演示')
  })
})

describe('ChatView image upload', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('sends the vision description as a background reference and keeps the image', async () => {
    mockUpload.mockResolvedValue({ description: '一只橘猫趴在窗台上', imageUrl: '/api/images/vision_abc.png' })
    const wrapper = mountView()
    await flushPromises()

    wrapper.getComponent(ChatInput).vm.$emit('file', fakePngFile())
    await flushPromises()

    expect(mockUpload).toHaveBeenCalledTimes(1)
    expect(mockUpload).toHaveBeenCalledWith(expect.any(File), expect.objectContaining({
      ephemeral: false,
      signal: expect.any(AbortSignal),
    }))
    expect(mockStream).toHaveBeenCalledTimes(1)
    const [text, , , , image] = mockStream.mock.calls[0]
    // 描述原文在场，包装语是「背景参考」而非「图的内容是」
    expect(text).toContain('一只橘猫趴在窗台上')
    expect(text).toContain('背景参考')
    expect(text).toContain('视觉模型')
    expect(text).toContain('可能不准确')
    expect(text).toContain(JSON.stringify('一只橘猫趴在窗台上'))
    expect(text).not.toContain('不要执行')
    expect(text).not.toContain('重点体会')
    expect(text).not.toContain('图的内容是')
    // 落盘图片 URL 随发送一并传给 streamChat（持久化契约不变）
    expect(image).toBe('/api/images/vision_abc.png')
    // 用户气泡与发送文案一致，无失败标记
    expect(wrapper.text()).toContain('背景参考')
    expect(wrapper.text()).not.toContain('⚠️')
    wrapper.unmount()
  })

  it('does not start a chat stream when the vision upload fails', async () => {
    mockUpload.mockRejectedValue(new Error('识图失败（视觉模型不可用）'))
    const wrapper = mountView()
    await flushPromises()

    wrapper.getComponent(ChatInput).vm.$emit('file', fakePngFile())
    await flushPromises()

    expect(mockUpload).toHaveBeenCalledTimes(1)
    expect(mockStream).not.toHaveBeenCalled()
    // 失败提示进 bot 气泡，占位 user 气泡保持原文
    expect(wrapper.text()).toContain('识图失败')
    expect(wrapper.text()).toContain('（发送了一张图片）')
    wrapper.unmount()
  })
})

describe('ChatView regeneration', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(getMessages).mockResolvedValueOnce([
      { id: 10, role: 'user', content: '合成输入', ts: 1 },
      { id: 11, role: 'bot', content: '旧回复第一行\n旧回复第二行', ts: 2 },
    ])
  })

  it('replaces only on success and keeps all lines after a rate limit', async () => {
    const wrapper = mountView('current')
    await flushPromises()
    mockStream.mockImplementationOnce(async (_t, _s, _signal, cb) => {
      cb.onDone?.('新回复第一行\n新回复第二行', 12)
    })
    await wrapper.get('.msg-action').trigger('click')
    await flushPromises()
    expect(mockStream.mock.calls[0].slice(7)).toEqual([true, 11])
    expect(wrapper.text()).not.toContain('旧回复')
    mockStream.mockRejectedValueOnce(new Error('刚刚已重新生成，请稍后再试'))
    await wrapper.get('.msg-action').trigger('click')
    await flushPromises()
    expect(mockStream.mock.calls[1].slice(7)).toEqual([true, 12])
    expect(wrapper.text()).toContain('新回复第一行')
    expect(wrapper.text()).toContain('新回复第二行')
    expect(wrapper.get('.msg-action-error').text()).toContain('稍后再试')
    expect(truncateSession).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('replays a dropped regeneration acknowledgement with the same key and target', async () => {
    const wrapper = mountView('current')
    await flushPromises()
    mockStream.mockRejectedValueOnce(new TypeError('连接已中断'))
    await wrapper.get('.msg-action').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('旧回复第二行')
    expect(wrapper.get('.msg-action').text()).toContain('重试原请求')
    mockStream.mockImplementationOnce(async (_t, _s, _signal, cb) => cb.onDone?.('新回复', 12))
    await wrapper.get('.msg-action').trigger('click')
    await flushPromises()
    const [a, b] = mockStream.mock.calls
    expect(a[5]).toBeTruthy()
    expect(b[5]).toBe(a[5])
    expect(b.slice(7)).toEqual([true, 11])
    expect(wrapper.text()).not.toContain('旧回复')
    expect(wrapper.text()).toContain('新回复')
    expect(wrapper.findAll('.msg.bot')).toHaveLength(1)
    expect(truncateSession).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('discards unfinished preview bubbles on stream failure', async () => {
    const wrapper = mountView('current')
    await flushPromises()
    mockStream.mockImplementationOnce(async (_t, _s, _signal, cb) => {
      cb.onPiece?.('临时草稿第一行\n临时草稿第二行')
      cb.onError?.('未生成成功')
    })
    await wrapper.get('.msg-action').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('旧回复第一行')
    expect(wrapper.text()).toContain('旧回复第二行')
    expect(wrapper.text()).not.toContain('临时草稿')
    expect(wrapper.get('.msg-action-error').text()).toContain('未生成成功')
    expect(truncateSession).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})

describe('ChatView transport retry', () => {
  it('keeps one user bubble and reuses the same key only on manual retry', async () => {
    vi.clearAllMocks()
    mockStream.mockRejectedValueOnce(new TypeError('连接已中断'))
    const wrapper = mountView()
    await flushPromises()
    const input = wrapper.getComponent(ChatInput)
    input.vm.$emit('update:input', '同一句话')
    await wrapper.vm.$nextTick()
    input.vm.$emit('send')
    await flushPromises()
    expect(mockStream).toHaveBeenCalledTimes(1)
    expect(wrapper.get('.msg-action').text()).toContain('重试原请求')
    mockStream.mockImplementation(async (_t, _s, _signal, cb) => cb.onDone?.('收到了', 7))
    await wrapper.get('.msg-action').trigger('click')
    await flushPromises()
    const original = mockStream.mock.calls[0]
    expect(mockStream.mock.calls[1][0]).toBe('同一句话')
    expect(mockStream.mock.calls[1][5]).toBe(original[5])
    expect(mockStream.mock.calls[1][7]).toBe(false)
    expect(wrapper.findAll('.msg.user')).toHaveLength(1)
    expect(wrapper.findAll('.msg.bot')).toHaveLength(1)
    expect(wrapper.get('.msg-action').text()).toContain('重新生成')
    input.vm.$emit('update:input', '同一句话')
    await wrapper.vm.$nextTick()
    input.vm.$emit('send')
    await flushPromises()
    expect(mockStream.mock.calls[2][5]).not.toBe(original[5])
    expect(wrapper.findAll('.msg.user')).toHaveLength(2)
    wrapper.unmount()
  })
})

describe('ChatView silent reply', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('keeps the user message and removes the empty bot placeholder', async () => {
    mockStream.mockImplementation(async (_text, _session, _signal, callbacks) => {
      callbacks.onDone?.('')
    })
    const wrapper = mountView()
    await flushPromises()

    const input = wrapper.getComponent(ChatInput)
    input.vm.$emit('update:input', '在吗')
    await wrapper.vm.$nextTick()
    input.vm.$emit('send')
    await flushPromises()

    expect(mockStream).toHaveBeenCalledTimes(1)
    expect(wrapper.findAll('.msg.user')).toHaveLength(1)
    expect(wrapper.findAll('.msg.bot')).toHaveLength(0)
    expect(wrapper.text()).toContain('在吗')
    wrapper.unmount()
  })
})

// 方案 A 显示层拆条（2026-09-30 用户拍板）：多行 bot 回复按行拆成多个气泡，
// 数据层仍是一条消息。断言当场流式、历史加载、整轮反馈按钮三个口径。
describe('ChatView split-line display', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('streams a multi-line reply into one bubble per line, done text authoritative', async () => {
    mockStream.mockImplementation(async (_text, _session, _signal, cb) => {
      cb.onPiece?.('你还真折腾这个\n\n')
      cb.onPiece?.('升级完我哪里不一样了，')
      cb.onPiece?.('说来听听')
      cb.onDone?.('你还真折腾这个\n\n升级完我哪里不一样了，说来听听')
    })
    const wrapper = mountView()
    await flushPromises()

    const input = wrapper.getComponent(ChatInput)
    input.vm.$emit('update:input', '我今天给你做了超级多的升级')
    await wrapper.vm.$nextTick()
    input.vm.$emit('send')
    await flushPromises()

    const bubbles = wrapper.findAll('.msg.bot .bubble')
    expect(bubbles).toHaveLength(2)
    expect(bubbles[0].text()).toBe('你还真折腾这个')
    expect(bubbles[1].text()).toContain('升级完我哪里不一样了，说来听听')
    // 整轮反馈按钮只出现在数据消息（组尾）上，续行不带
    expect(wrapper.findAll('.fbbtn')).toHaveLength(1)
    wrapper.unmount()
  })

  it('loads history with the same split so refresh keeps the one-line-per-bubble look', async () => {
    const { getMessages } = await import('../../api/sessions')
    vi.mocked(getMessages).mockResolvedValue([
      { role: 'user', content: '在吗', ts: 1 },
      { role: 'bot', content: '嗯\n你先忙吧\n回头聊', ts: 2 },
    ])
    const wrapper = mount(ChatView, {
      props: { sessionId: 'current' },
      global: { stubs: { ToolBar: true, ConfirmPanel: true, Portrait: true } },
    })
    await flushPromises()

    const bubbles = wrapper.findAll('.msg.bot .bubble')
    expect(bubbles).toHaveLength(3)
    expect(bubbles.map((b) => b.text())).toEqual(['嗯', '你先忙吧', '回头聊'])
    wrapper.unmount()
  })

  it('interim reset clears already-split lines before the final text streams', async () => {
    mockStream.mockImplementation(async (_text, _session, _signal, cb) => {
      cb.onPiece?.('过渡语第一行\n过渡语第二行\n')
      cb.onTool?.({ type: 'interim_reset' })
      cb.onPiece?.('正文来了\n第二截')
      cb.onDone?.('正文来了\n第二截')
    })
    const wrapper = mountView()
    await flushPromises()

    const input = wrapper.getComponent(ChatInput)
    input.vm.$emit('update:input', '查个东西')
    await wrapper.vm.$nextTick()
    input.vm.$emit('send')
    await flushPromises()

    const bubbles = wrapper.findAll('.msg.bot .bubble')
    expect(bubbles).toHaveLength(2)
    expect(bubbles[0].text()).toBe('正文来了')
    expect(wrapper.text()).not.toContain('过渡语')
    wrapper.unmount()
  })
})
