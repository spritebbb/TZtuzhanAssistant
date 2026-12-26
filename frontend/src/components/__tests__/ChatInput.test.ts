import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import ChatInput from '../ChatInput.vue'

describe('ChatInput privacy mode', () => {
  it('exposes a one-turn no-trace switch', async () => {
    const wrapper = mount(ChatInput, {
      props: {
        input: '',
        ephemeral: false,
        busy: false,
        streaming: false,
      },
    })

    await wrapper.get('[title="快捷指令"]').trigger('click')
    const privacy = wrapper.get('.privacy-toggle')
    expect(privacy.attributes('aria-pressed')).toBe('false')
    await privacy.trigger('click')
    expect(wrapper.emitted('update:ephemeral')?.[0]).toEqual([true])
  })

  it('disables image upload while no-trace mode is active', async () => {
    const wrapper = mount(ChatInput, {
      props: {
        input: '',
        ephemeral: true,
        busy: false,
        streaming: false,
      },
    })

    const imageButton = wrapper.findAll('.icon-btn')[1]
    expect(imageButton.attributes('disabled')).toBeDefined()
    await wrapper.get('[title="快捷指令"]').trigger('click')
    expect(wrapper.get('.privacy-toggle').text()).toContain('已开启')
  })
})

describe('ChatInput Enter 发送（NP-01 IME 守卫）', () => {
  function mountInput(busy = false) {
    return mount(ChatInput, {
      props: { input: '', ephemeral: false, busy, streaming: false },
    })
  }

  function pressEnter(
    wrapper: ReturnType<typeof mountInput>,
    extra: Partial<KeyboardEventInit> = {},
  ): KeyboardEvent {
    const event = new KeyboardEvent('keydown', {
      key: 'Enter',
      bubbles: true,
      cancelable: true,
      ...extra,
    })
    wrapper.get('textarea').element.dispatchEvent(event)
    return event
  }

  it('普通 Enter：发送且阻止默认换行', () => {
    const wrapper = mountInput()
    const event = pressEnter(wrapper)
    expect(wrapper.emitted('send')).toHaveLength(1)
    expect(event.defaultPrevented).toBe(true)
  })

  it('输入法组合中的 Enter（isComposing）：不发送且不拦截上屏', () => {
    const wrapper = mountInput()
    const event = pressEnter(wrapper, { isComposing: true })
    expect(wrapper.emitted('send')).toBeUndefined()
    expect(event.defaultPrevented).toBe(false)
  })

  it('keyCode 229（旧式 IME 信号）：不发送', () => {
    const wrapper = mountInput()
    const legacy = new KeyboardEvent('keydown', {
      key: 'Enter',
      bubbles: true,
      cancelable: true,
    })
    Object.defineProperty(legacy, 'keyCode', { value: 229 })
    wrapper.get('textarea').element.dispatchEvent(legacy)
    expect(wrapper.emitted('send')).toBeUndefined()
    expect(legacy.defaultPrevented).toBe(false)
  })

  it('Shift+Enter：不发送（换行交给默认行为）', () => {
    const wrapper = mountInput()
    pressEnter(wrapper, { shiftKey: true })
    expect(wrapper.emitted('send')).toBeUndefined()
  })
})

describe('ChatInput 语音能力已下线（Prune-Voice）', () => {
  it('输入岛不再渲染麦克风与语音对话入口', () => {
    const wrapper = mount(ChatInput, {
      props: { input: '', ephemeral: false, busy: false, streaming: false },
    })
    expect(wrapper.find('[aria-label="语音输入"]').exists()).toBe(false)
    expect(wrapper.find('[aria-label="语音对话模式"]').exists()).toBe(false)
    // 只剩「快捷指令」与「识图」两个图标按钮
    expect(wrapper.findAll('.icon-btn')).toHaveLength(2)
  })
})

describe('ChatInput 生成期间可打字（NP-02）', () => {
  function mountBusy() {
    return mount(ChatInput, {
      props: { input: '', ephemeral: false, busy: true, streaming: true },
    })
  }

  it('busy 时 textarea 不禁用，可预打草稿', async () => {
    const wrapper = mountBusy()
    const textarea = wrapper.get('textarea')
    expect(textarea.attributes('disabled')).toBeUndefined()
    await textarea.setValue('下一句先打好')
    expect(wrapper.emitted('update:input')?.at(-1)).toEqual(['下一句先打好'])
  })

  it('busy 时 Enter 不发送也不产生换行', () => {
    const wrapper = mountBusy()
    const event = new KeyboardEvent('keydown', {
      key: 'Enter',
      bubbles: true,
      cancelable: true,
    })
    wrapper.get('textarea').element.dispatchEvent(event)
    expect(wrapper.emitted('send')).toBeUndefined()
    expect(event.defaultPrevented).toBe(true)
  })

  it('busy 时发送按钮保持禁用', () => {
    const wrapper = mountBusy()
    expect(wrapper.get('.btn.send').attributes('disabled')).toBeDefined()
  })
})
