// Phase 3 · Slice 3.2 —— 壳层回归：四主入口 + 命令台（Ctrl+K / 「更多功能」）+ 重置弹窗 + 423 应用锁
// 注：这里必须 mount（不能 shallowMount），因为主入口与命令面板都在 SessionGlassRail / ModalHost 里。
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { ref } from 'vue'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import App from '../App.vue'
import { useShellStore } from '../stores/shell'
import { archiveCurrent } from '../api/sessions'

vi.mock('../api', () => ({
  ensureBaseUrl: vi.fn().mockResolvedValue('http://local'),
  apiFetch: vi.fn(async (path: string) => ({
    ok: true,
    json: async () => path === '/api/flags'
      ? { ok: true, flags: { compact_ui_enabled: true, tavern_enabled: true } }
      : path === '/api/plugins'
        ? { ok: true, plugins: [], ui_capabilities: [] }
        : path === '/api/lock'
          ? { ok: true, state: 'inactive', unlocked: false, key_id: '', locked_at: null,
              slots: { initialized: false, local_slot: false, recovery_slot: false },
              data_encrypted: false }
          : { visual_state: { persona_id: 'default', revision: 1, mood_label: '平静', bond_label: '熟悉', energy_band: 'high', activity_kind: 'reading', presence: 'home', quiet: false, reduced_motion: false, source_time: '2026-09-09' }, recent_events: [] },
  })),
}))
vi.mock('../api/sessions', () => ({
  CURRENT_SESSION_ID: 'current',
  archiveCurrent: vi.fn(),
  resetUser: vi.fn(),
}))
vi.mock('../api/personas', () => ({
  listPersonas: vi.fn().mockResolvedValue({
    active: { id: 'default', name: '菟菚', subtitle: '助手', theme: 'dark', voice: '', active: true, created_at: 0, motion_enabled: true },
    personas: [],
  }),
  updatePersona: vi.fn().mockResolvedValue({ id: 'default', name: '菟菚', subtitle: '助手', theme: 'dark', voice: '', active: true, created_at: 0 }),
}))
vi.mock('../utils/focusMode', () => ({
  useFocusMode: () => ({ current: ref(null), remainingSec: ref(0), paused: ref(false), start: vi.fn(), stop: vi.fn() }),
}))

const archiveMock = vi.mocked(archiveCurrent)

let pinia: ReturnType<typeof createPinia>

beforeEach(() => {
  localStorage.clear()
  pinia = createPinia()
  setActivePinia(pinia)
  archiveMock.mockReset()
})
afterEach(() => { document.body.innerHTML = '' })

/** 壳体很薄，但业务面板很重：这里只把聊天流与归档列表换成桩，壳层本身必须真渲染 */
function mountApp(attach = false) {
  const host = document.createElement('div')
  if (attach) document.body.appendChild(host)
  return mount(App, {
    ...(attach ? { attachTo: host } : {}),
    global: {
      plugins: [pinia],
      stubs: { ChatView: true, SessionList: true, Portrait: true, LockScreen: true },
    },
  })
}

it('常驻四个核心入口，命令台收纳其余全部功能', async () => {
  const wrapper = mountApp()
  await flushPromises()

  for (const title of ['一起做点什么', '记忆与她（可改写/删除）', '角落书架（投喂文档）', '更多功能']) {
    expect(wrapper.findAll(`[title="${title}"]`).length, `缺少入口：${title}`).toBeGreaterThan(0)
  }

  await wrapper.get('[title="更多功能"]').trigger('click')
  await flushPromises()
  const palette = wrapper.get('[role="dialog"][aria-label="更多功能"]')
  expect(palette.text()).toContain('成长总览')
  expect(palette.text()).toContain('设置')
  // tavern 入口受能力门控：本条 mock 里 tavern_enabled=true，所以应当露出
  expect(palette.text()).toContain('酒馆同玩')
  wrapper.unmount()
})

it('Ctrl+K 唤起命令台，Tab 焦点陷阱生效，Esc 关闭并把焦点还给触发按钮', async () => {
  const wrapper = mountApp(true)
  await flushPromises()

  const trigger = wrapper.get('[title="更多功能"]')
  ;(trigger.element as HTMLButtonElement).focus()
  await trigger.trigger('click')
  await flushPromises()

  const dialog = wrapper.get('[role="dialog"][aria-label="更多功能"]')
  expect(dialog.get('input').element).toBe(document.activeElement)

  // 焦点陷阱：命令台的候选项走 ↑↓ 选择（不占 Tab 序列），Tab 必须留在对话框内而不是跑到页面背景
  document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }))
  expect(dialog.get('input').element).toBe(document.activeElement)
  expect(dialog.element.contains(document.activeElement)).toBe(true)

  // Esc：命令台自己关闭 + App 的 dismissTop 幂等兜底
  document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))
  await flushPromises()
  expect(wrapper.find('[role="dialog"][aria-label="更多功能"]').exists()).toBe(false)
  expect(trigger.element).toBe(document.activeElement)

  // Ctrl+K 走同一条路（键盘唤起也要能把焦点送进搜索框）
  document.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', ctrlKey: true, bubbles: true, cancelable: true }))
  await flushPromises()
  expect(wrapper.find('[role="dialog"][aria-label="更多功能"]').exists()).toBe(true)
  expect(wrapper.get('[role="dialog"][aria-label="更多功能"] input').element).toBe(document.activeElement)
  wrapper.unmount()
})

it('重置确认弹窗有稳定名称，且默认聚焦「取消」', async () => {
  const wrapper = mountApp(true)
  await flushPromises()

  await wrapper.get('[title="更多功能"]').trigger('click')
  await flushPromises()
  const resetOption = wrapper.findAll('[role="option"]').find(option => option.text().includes('重新开始'))
  expect(resetOption, '命令台缺少「重新开始」入口').toBeTruthy()
  await resetOption!.trigger('click')
  await flushPromises()

  const dialog = wrapper.get('[role="dialog"][aria-labelledby="reset-title"]')
  expect(dialog.text()).toContain('重新开始？')
  const cancel = dialog.get('[data-autofocus]')
  expect(cancel.text()).toContain('取消')
  expect(cancel.element).toBe(document.activeElement)
  wrapper.unmount()
})

it('423 应用锁清空活跃抽屉并拉起锁屏', async () => {
  const wrapper = mountApp()
  await flushPromises()
  const shell = useShellStore()

  await wrapper.get('[title="记忆与她（可改写/删除）"]').trigger('click')
  await flushPromises()
  expect(shell.activeDrawer).toBe('memory')

  window.dispatchEvent(new CustomEvent('tztuzhan:app-locked'))
  await flushPromises()
  expect(shell.activeDrawer).toBeNull()
  expect(shell.lockScreenOpen).toBe(true)
  wrapper.unmount()
})

it('归档空内容 / 归档失败都只弹 toast，全程零 window.alert', async () => {
  const alertMock = vi.fn()
  vi.stubGlobal('alert', alertMock)
  const wrapper = mountApp()
  await flushPromises()

  archiveMock.mockResolvedValueOnce(null)
  await wrapper.get('.rail-new').trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('当前会话还没有可归档的内容')

  archiveMock.mockRejectedValueOnce(new Error('boom'))
  await wrapper.get('.rail-new').trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('归档失败，请稍后重试')

  expect(alertMock).not.toHaveBeenCalled()
  vi.unstubAllGlobals()
  wrapper.unmount()
})
