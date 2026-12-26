// Part 2B —— 通用插件面板槽位回归（PluginPanelView.vue）
// 覆盖六件事（对应实现清单，不是顺手加的断言）：
//  1) kv / list / markdown 三种形态各按自己的容器渲染，字段一一对上；
//  2) 空数据给出占位文案（不是一块空白卡片）；
//  3) provider 报错（后端 200 + ok=false）时把 error 原样展示，且带 role="alert"；
//  4) **插件输出当纯文本**：markdown 里塞 <img onerror> 必须以文本出现，DOM 里不存在 img 元素；
//  5) 点「刷新」触发第二次请求（拉取只由挂载与用户动作驱动）；
//  6) 全程零定时器（vi.getTimerCount() === 0）——面板不轮询。
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const apiFetchMock = vi.hoisted(() => vi.fn())

vi.mock('../../../api', () => ({ apiFetch: apiFetchMock }))

import PluginPanelView from '../PluginPanelView.vue'

const ENDPOINT = '/api/plugins/demo/panels/panel'

function reply(body: unknown, ok = true, status = 200) {
  return { ok, status, json: async () => body }
}

function panelBody(kind: string, extra: Record<string, unknown> = {}, ok = true) {
  return {
    ok, plugin: 'demo', id: 'panel', title: '面板', kind,
    kv: [], items: [], markdown: '', error: '', ...extra,
  }
}

beforeEach(() => {
  vi.clearAllMocks()
})

async function mountPanel(kind: string, body: unknown) {
  apiFetchMock.mockResolvedValue(reply(body))
  const wrapper = mount(PluginPanelView, {
    props: { pluginName: 'demo', panelId: 'panel', kind },
  })
  await flushPromises()
  return wrapper
}

describe('PluginPanelView（Part 2B）', () => {
  it('kv 面板渲染成 <dl class="settings-kv">，label/value 一一对应', async () => {
    const wrapper = await mountPanel('kv', panelBody('kv', {
      kv: [{ label: '版本', value: '1.0' }, { label: '条目数', value: '3' }],
    }))

    expect(apiFetchMock.mock.calls[0][0]).toBe(ENDPOINT)
    const list = wrapper.find('dl.settings-kv')
    expect(list.exists()).toBe(true)
    expect(list.findAll('dt').map(node => node.text())).toEqual(['版本', '条目数'])
    expect(list.findAll('dd').map(node => node.text())).toEqual(['1.0', '3'])
    expect(wrapper.find('.settings-list').exists()).toBe(false)
    expect(wrapper.find('.settings-panel-text').exists()).toBe(false)
    wrapper.unmount()
  })

  it('list 面板渲染成 <ul class="settings-list">，展示 title / subtitle / meta', async () => {
    const wrapper = await mountPanel('list', panelBody('list', {
      items: [
        { title: '写测试', subtitle: '进行中', meta: 'P0' },
        { title: '收尾', subtitle: '已完成', meta: 'P1' },
      ],
    }))

    const items = wrapper.findAll('ul.settings-list > li')
    expect(items).toHaveLength(2)
    expect(items[0].find('.settings-list-title').text()).toBe('写测试')
    expect(items[0].find('.settings-list-subtitle').text()).toBe('进行中')
    expect(items[0].find('.settings-list-meta').text()).toBe('P0')
    expect(items[1].text()).toContain('收尾')
    wrapper.unmount()
  })

  it('markdown 面板渲染成 <pre> 纯文本', async () => {
    const wrapper = await mountPanel('markdown', panelBody('markdown', {
      markdown: '# 标题\n\n正文一段',
    }))

    const pre = wrapper.find('pre.settings-panel-text')
    expect(pre.exists()).toBe(true)
    expect(pre.text()).toBe('# 标题\n\n正文一段')
    expect(wrapper.find('.settings-kv').exists()).toBe(false)
    wrapper.unmount()
  })

  it('空数据给出占位文案', async () => {
    const wrapper = await mountPanel('kv', panelBody('kv'))
    expect(wrapper.text()).toContain('暂无数据')
    expect(wrapper.find('.settings-msg').exists()).toBe(false)
    wrapper.unmount()
  })

  it('后端 error 原样展示，且带 role="alert"', async () => {
    const wrapper = await mountPanel('list',
      panelBody('list', { error: '面板渲染超时（>3.0s）' }, false))

    const alert = wrapper.find('[role="alert"]')
    expect(alert.exists()).toBe(true)
    expect(alert.text()).toContain('面板渲染超时（>3.0s）')
    // 失败时不留上一份数据（本用例本来也没有），列表容器不渲染
    expect(wrapper.find('.settings-list').exists()).toBe(false)
    wrapper.unmount()
  })

  it('markdown 里的 <img onerror> 只能当文本，DOM 里不存在 img 元素', async () => {
    const payload = '<img src=x onerror=alert(1)>'
    const wrapper = await mountPanel('markdown', panelBody('markdown', { markdown: payload }))

    expect(wrapper.find('pre.settings-panel-text').text()).toBe(payload)
    expect(wrapper.findAll('img')).toHaveLength(0)
    // 渲染出来的是转义后的文本节点，不是可执行标记
    expect(wrapper.html()).toContain('&lt;img')
    expect(wrapper.html()).not.toContain('<img')
    wrapper.unmount()
  })

  it('点「刷新」触发第二次请求（挂载只拉一次）', async () => {
    const wrapper = await mountPanel('kv', panelBody('kv', { kv: [{ label: 'a', value: 'b' }] }))
    expect(apiFetchMock).toHaveBeenCalledTimes(1)

    const refresh = wrapper.findAll('button').find(node => node.text() === '刷新')
    expect(refresh).toBeTruthy()
    await refresh!.trigger('click')
    await flushPromises()

    expect(apiFetchMock).toHaveBeenCalledTimes(2)
    expect(apiFetchMock.mock.calls[1][0]).toBe(ENDPOINT)
    wrapper.unmount()
  })

  it('不使用任何定时器（不轮询）', async () => {
    vi.useFakeTimers()
    try {
      apiFetchMock.mockResolvedValue(reply(panelBody('kv', { kv: [{ label: 'a', value: 'b' }] })))
      const wrapper = mount(PluginPanelView, {
        props: { pluginName: 'demo', panelId: 'panel', kind: 'kv' },
      })
      // 假定时器下不能用 flushPromises（它内部依赖 setImmediate）：手动推完微任务
      await Promise.resolve()
      await vi.advanceTimersByTimeAsync(0)

      expect(apiFetchMock).toHaveBeenCalledTimes(1)
      expect(vi.getTimerCount()).toBe(0)
      wrapper.unmount()
    } finally {
      vi.useRealTimers()
    }
  })
})
