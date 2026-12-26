// Phase 3 · Slice 3.5 —— 设置双栏拆解新增回归
// 覆盖两件本片才有的事：
//  1) 外观与主题工坊的改动**实时写入** useShellStore（主题预设 / 明暗 / 遮罩 / 模糊 / 挂件形态），
//     不需要点保存——外观偏好本来就是即改即生效、按人格独立记忆；
//  2) 插件列表的 10 秒轮询只在「扩展页签被激活」时存在：打开设置（默认模型页）一次都不请求
//     /api/plugins，切进扩展页才拉取并起定时器，切走后定时器立刻停（后台零空转）。
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia, type Pinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const apiFetchMock = vi.hoisted(() => vi.fn(async (_path: string, _init?: RequestInit) => ({
  ok: true,
  json: async () => ({}),
})))

vi.mock('../../api', () => ({ apiFetch: apiFetchMock, getApiUrl: (path: string) => path }))
vi.mock('../../api/encryption', () => ({
  getEncryptionStatus: vi.fn(async () => ({ data_encrypted: false })),
  enableEncryption: vi.fn(),
  cleanupPlaintext: vi.fn(),
}))
vi.mock('../../api/backup', () => ({
  getBackupStatus: vi.fn(async () => ({ ok: true, has_backup: true, age_days: 0.2, verify: 'pass', file_count: 3 })),
  runBackupNow: vi.fn(async () => 'now'),
}))

import SettingsPanel from '../SettingsPanel.vue'
import { useShellStore } from '../../stores/shell'

let pinia: Pinia

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  pinia = createPinia()
  setActivePinia(pinia)
})

async function mountPanel() {
  const wrapper = mount(SettingsPanel, {
    props: { show: false, personaName: '菟菚' },
    global: { plugins: [pinia], stubs: { teleport: true } },
  })
  await wrapper.setProps({ show: true })
  await flushPromises()
  return wrapper
}

interface TabHost {
  findAll: (selector: string) => { text: () => string; trigger: (event: string) => Promise<void> }[]
}

async function switchTab(wrapper: TabHost, keyword: string): Promise<void> {
  const tab = wrapper.findAll('[role="tab"]').find(node => node.text().includes(keyword))
  expect(tab, `找不到分类页签：${keyword}`).toBeTruthy()
  await tab!.trigger('click')
  await flushPromises()
}

describe('外观与主题工坊（Slice 3.5）', () => {
  it('10 套预设一键切换后立即写进 useShellStore', async () => {
    const shell = useShellStore()
    const wrapper = await mountPanel()
    await switchTab(wrapper, '陪伴与外观')

    // 10 套预设全部渲染（一键色卡预览）
    const presetButtons = wrapper.findAll('.settings-preset')
    expect(presetButtons).toHaveLength(10)

    expect(shell.appearance.presetId).toBe('classic-moonlit')
    const initialKind = shell.appearance.wallpaperKind
    const initialUrl = shell.appearance.wallpaperUrl
    const initialWidget = shell.appearance.widgetMode

    const fatfish = wrapper.findAll('.settings-preset')
      .find(node => (node.attributes('aria-label') || '').includes('大肥鱼'))
    expect(fatfish).toBeTruthy()
    await fatfish!.trigger('click')
    await flushPromises()

    expect(shell.appearance.presetId).toBe('fatfish-whale')
    expect(document.documentElement.dataset.theme).toBe('fatfish-whale')
    expect(shell.appearance.wallpaperKind).toBe(initialKind)
    expect(shell.appearance.wallpaperUrl).toBe(initialUrl)
    expect(shell.appearance.widgetMode).toBe(initialWidget)
    wrapper.unmount()
  })

  it('明暗模式 / 遮罩浓度 / 模糊度 / 挂件形态全部实时落进 appearance', async () => {
    const shell = useShellStore()
    const wrapper = await mountPanel()
    await switchTab(wrapper, '陪伴与外观')

    const light = wrapper.findAll('button').find(node => node.text() === '亮色')
    expect(light).toBeTruthy()
    await light!.trigger('click')
    await flushPromises()
    expect(shell.appearance.colorMode).toBe('light')
    expect(document.body.classList.contains('theme-light')).toBe(true)

    await wrapper.get('input[aria-label="壁纸遮罩浓度"]').setValue('0.55')
    await flushPromises()
    expect(shell.appearance.wallpaperScrim).toBe(0.55)

    await wrapper.get('input[aria-label="壁纸模糊程度"]').setValue('12')
    await flushPromises()
    expect(shell.appearance.wallpaperBlur).toBe(12)
    expect(document.documentElement.style.getPropertyValue('--wallpaper-blur')).toBe('12px')

    const chibi = wrapper.findAll('button').find(node => node.text() === 'Q 版头像')
    expect(chibi).toBeTruthy()
    await chibi!.trigger('click')
    await flushPromises()
    expect(shell.appearance.widgetMode).toBe('chibi')

    wrapper.unmount()
  })
})

describe('插件轮询只在扩展页签激活时存在（Slice 3.5）', () => {
  const pluginCalls = () => apiFetchMock.mock.calls.filter(call => call[0] === '/api/plugins').length

  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('开设置不发请求；切进扩展页才拉取并每 10 秒刷新；切走后立即停表', async () => {
    const wrapper = await mountPanel()

    // 默认停在「模型配置」：扩展页根本没挂载，一次 /api/plugins 都不该有
    expect(pluginCalls()).toBe(0)

    await switchTab(wrapper, '扩展')
    expect(pluginCalls()).toBe(1)

    await vi.advanceTimersByTimeAsync(10000)
    await flushPromises()
    expect(pluginCalls()).toBe(2)

    // 切走页签 → 面板卸载 → clearInterval：再怎么走时钟也不会再请求
    await switchTab(wrapper, '模型配置')
    const afterLeave = pluginCalls()
    await vi.advanceTimersByTimeAsync(30000)
    await flushPromises()
    expect(pluginCalls()).toBe(afterLeave)

    wrapper.unmount()
  })

  it('关窗（组件卸载）同样把定时器停掉', async () => {
    const wrapper = await mountPanel()
    await switchTab(wrapper, '扩展')
    const afterOpen = pluginCalls()
    expect(afterOpen).toBeGreaterThan(0)

    wrapper.unmount()
    await vi.advanceTimersByTimeAsync(30000)
    await flushPromises()
    expect(pluginCalls()).toBe(afterOpen)
  })
})
