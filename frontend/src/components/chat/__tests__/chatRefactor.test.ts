// Phase 3 · Slice 3.3 —— 对话巨石拆解回归
// 三个观测点：
//  1) computeMessageGroupPositions 与 botSplit.ts 的真实数据标记对齐（单条 / 2 条 / 3+ 条 / 与 user 交替）；
//  2) MessageBubble 按 groupPos 分组：lead/single 露角色名，middle/tail 收敛成续句（边条更细）；
//  3) PersonaCornerWidget：5 档情绪立绘、轻戳问候只停在前端视图态、minimized 三档切换与安静降级。
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { describe, expect, it } from 'vitest'

import { computeMessageGroupPositions } from '../../../composables/useChatSession'
import { useShellStore } from '../../../stores/shell'
import { renderFlavorPack } from '../../../themes/flavorPacks'
import type { Message } from '../../../api/sessions'
import MessageBubble from '../../MessageBubble.vue'
import PersonaCornerWidget from '../PersonaCornerWidget.vue'

function userMessage(content: string): Message {
  return { role: 'user', content, ts: 1780000000 }
}
function botMessage(content: string): Message {
  return { role: 'bot', content, ts: 1780000000 }
}
/** 拆行组里的续行（botSplit.ts：组内前 N-1 行带 continuation） */
function continuation(content: string): Message {
  return { role: 'bot', content, ts: 1780000000, continuation: true }
}

describe('computeMessageGroupPositions（与 botSplit 数据标记对齐）', () => {
  it('空数组与单条消息都是 single', () => {
    expect(computeMessageGroupPositions([])).toEqual([])
    expect(computeMessageGroupPositions([userMessage('在吗')])).toEqual(['single'])
    // 未拆行的 bot（含代码块、超长文本）保持单条：仍然是 single，不会误标成组头
    expect(computeMessageGroupPositions([userMessage('在吗'), botMessage('一整段长回复')]))
      .toEqual(['single', 'single'])
  })

  it('2 条拆行组：组头 lead + 组尾 tail', () => {
    const messages = [userMessage('问'), continuation('第一截'), botMessage('第二截')]
    expect(computeMessageGroupPositions(messages)).toEqual(['single', 'lead', 'tail'])
  })

  it('3+ 条拆行组：中间行全部是 middle，组尾承载操作栏', () => {
    const messages = [
      botMessage('上一轮'),
      continuation('一'),
      continuation('二'),
      continuation('三'),
      botMessage('四'),
    ]
    expect(computeMessageGroupPositions(messages)).toEqual(['single', 'lead', 'middle', 'middle', 'tail'])
  })

  it('与 user 消息交替：每组独立派生，user 永远 single', () => {
    const messages = [
      userMessage('A'),
      continuation('A-1'),
      botMessage('A-2'),
      userMessage('B'),
      continuation('B-1'),
      continuation('B-2'),
      botMessage('B-3'),
      userMessage('C'),
    ]
    expect(computeMessageGroupPositions(messages)).toEqual([
      'single', 'lead', 'tail',
      'single', 'lead', 'middle', 'tail',
      'single',
    ])
  })
})

describe('MessageBubble 按 groupPos 分组渲染', () => {
  function mountBot(groupPos: 'single' | 'lead' | 'middle' | 'tail') {
    return mount(MessageBubble, {
      props: {
        message: botMessage('升级完我哪里不一样了'),
        isStreamingLast: false,
        panelKey: `gp-${groupPos}`,
        personaName: '菟菚',
        groupPos,
      },
    })
  }

  it('single / lead 露角色名与 3.5px 撞色边条', () => {
    for (const pos of ['single', 'lead'] as const) {
      const wrapper = mountBot(pos)
      expect(wrapper.classes()).toContain(`gp-${pos}`)
      expect(wrapper.get('.who').text()).toBe('菟菚')
      wrapper.unmount()
    }
  })

  it('middle / tail 不重复角色名，走 2px 弱边条（续句口径）', () => {
    for (const pos of ['middle', 'tail'] as const) {
      const wrapper = mountBot(pos)
      expect(wrapper.classes()).toContain(`gp-${pos}`)
      expect(wrapper.find('.who').exists()).toBe(false)
      expect(wrapper.find('.bubble.bot').exists()).toBe(true)
      wrapper.unmount()
    }
  })

  it('样式契约：默认 3.5px 品牌边条，续行收敛到 2px 弱边条（源码级，主题无关）', () => {
    const source = readFileSync(join(process.cwd(), 'src', 'components', 'MessageBubble.vue'), 'utf8')
    expect(source).toContain('--stripe-w: 3.5px')
    expect(source).toContain('--stripe-c: var(--bubble-bot-stripe)')
    expect(source).toContain('.msg.gp-middle .bubble.bot, .msg.gp-tail .bubble.bot { --stripe-w: 2px; --stripe-c: var(--bubble-bot-stripe-muted); }')
    // 她的气泡不挂逐条 backdrop-filter（长会话掉帧的元凶）
    expect(source).not.toContain('backdrop-filter: blur(16px) saturate')
  })

  it('操作条是子组件根节点，父级 hover 规则真的能命中它（两个 scope id 同时在场）', () => {
    const wrapper = mount(MessageBubble, {
      props: { message: botMessage('嗯'), isStreamingLast: false, panelKey: 'scope-1', personaName: '菟菚' },
    })
    // 气泡组件与操作条组件的 data-v-* 各一份：`.msg:hover .meta` 这类父级 scoped 选择器才成立
    const scopes = wrapper.get('.meta').element.getAttributeNames().filter(name => name.startsWith('data-v-'))
    expect(scopes.length).toBe(2)
    wrapper.unmount()
  })
})

describe('PersonaCornerWidget（右下角陪伴挂件）', () => {
  const MOODS = ['low', 'plain', 'lazy', 'happy', 'excited'] as const

  it('5 档情绪映射到 /persona/full/{mood} 立绘', () => {
    for (const mood of MOODS) {
      const wrapper = mount(PersonaCornerWidget, {
        props: { mood, moodLabel: mood, personaName: '菟菚' },
      })
      const img = wrapper.get('img.cutout')
      expect(img.attributes('src')).toContain(`/persona/full/${mood}`)
      expect(img.attributes('alt')).toContain(mood)
      wrapper.unmount()
    }
  })

  it('轻戳只弹本地问候气泡：不写消息流、不外发任何事件', async () => {
    const wrapper = mount(PersonaCornerWidget, {
      props: { mood: 'happy', personaName: '菟菚' },
    })
    expect(wrapper.find('.greet-bubble').exists()).toBe(false)

    await wrapper.get('.persona').trigger('click')
    const expected = renderFlavorPack('tuzhan', '菟菚').pokeLines.happy
    expect(wrapper.get('.greet-bubble').text()).toBe(expected)
    expect(wrapper.classes()).toContain('wiggling')
    // 问候是纯视图态：除了浏览器原生 click 冒泡，组件没有发出任何自定义事件（更不会碰消息流/后端）
    expect(Object.keys(wrapper.emitted()).filter(key => key !== 'click')).toEqual([])
    wrapper.unmount()
  })

  it('wireframe 三档：minimized 收成 36px 胶囊，chibi 走 Q 版头像', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    const shell = useShellStore()

    const wrapper = mount(PersonaCornerWidget, {
      props: { mood: 'lazy', personaName: '菟菚' },
      global: { plugins: [pinia] },
    })
    expect(wrapper.classes()).toContain('mode-cutout')

    shell.appearance.widgetMode = 'chibi'
    await wrapper.vm.$nextTick()
    expect(wrapper.classes()).toContain('mode-chibi')
    expect(wrapper.find('img.chibi').exists()).toBe(true)

    shell.appearance.widgetMode = 'minimized'
    await wrapper.vm.$nextTick()
    expect(wrapper.classes()).toContain('mode-minimized')
    expect(wrapper.get('.pill').text()).toBe('菟')
    expect(wrapper.find('img.cutout').exists()).toBe(false)
    wrapper.unmount()
  })

  it('visualQuiet 降级：安静态挂 quiet class，关掉呼吸与轻抖', async () => {
    const quiet = mount(PersonaCornerWidget, {
      props: { mood: 'lazy', personaName: '菟菚', quiet: true },
    })
    expect(quiet.classes()).toContain('quiet')
    await quiet.get('.persona').trigger('click')
    expect(quiet.classes()).toContain('quiet')

    const lively = mount(PersonaCornerWidget, {
      props: { mood: 'lazy', personaName: '菟菚', quiet: false },
    })
    expect(lively.classes()).not.toContain('quiet')

    // 1.2s 节流：连点两次只触发一次抖动计时器，但问候始终刷新
    await lively.get('.persona').trigger('click')
    await lively.get('.persona').trigger('click')
    expect(lively.get('.greet-bubble').text()).toBe(renderFlavorPack('tuzhan', '菟菚').pokeLines.lazy)
    quiet.unmount()
    lively.unmount()
    await flushPromises()
  })
})
