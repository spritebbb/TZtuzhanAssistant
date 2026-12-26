// NP-06 设置面板宠物开关回显回归：此前 petOn 恒初始化 false，
// 宠物实际开着时开关显示关闭，再点一次会误关。现在打开设置即查询真实状态。
// Phase 3 · Slice 3.5：设置拆成双栏 5 分类后，非「模型配置」的目标控件要先切分类再断言
// （业务意图不变：打开设置 → 目标开关回显真实状态 / 备份状态可见 / 保存提交新单价）。
import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const petBridge = vi.hoisted(() => ({
  drag: vi.fn(),
  close: vi.fn(),
  toggleIgnoreMouse: vi.fn(),
  togglePet: vi.fn(async () => false),
  getPetState: vi.fn(async () => true),
}))

const apiFetchMock = vi.hoisted(() =>
  vi.fn(async (_p: string, _opts?: { method?: string; body?: string }) => ({
    ok: true,
    json: async () => ({}),
  })),
)

vi.mock('../../api', () => ({
  apiFetch: apiFetchMock,
}))
vi.mock('../../api/encryption', () => ({
  getEncryptionStatus: vi.fn(async () => ({ enabled: false })),
  enableEncryption: vi.fn(),
  cleanupPlaintext: vi.fn(),
}))
vi.mock('../../api/backup', () => ({
  getBackupStatus: vi.fn(async () => ({
    ok: true,
    has_backup: true,
    encrypted_mode: false,
    age_days: 0.1,
    verify: 'pass',
    file_count: 42,
  })),
  runBackupNow: vi.fn(async () => 'periodic-test-0001'),
}))

import SettingsPanel from '../SettingsPanel.vue'

/** 切到指定分类页签（标签里带 emoji 前缀，用包含匹配避开字形差异） */
interface TabHost {
  findAll: (selector: string) => { text: () => string; trigger: (event: string) => Promise<void> }[]
}

async function switchTab(wrapper: TabHost, keyword: string): Promise<void> {
  const tab = wrapper.findAll('[role="tab"]').find(node => node.text().includes(keyword))
  expect(tab, `找不到分类页签：${keyword}`).toBeTruthy()
  await tab!.trigger('click')
  await flushPromises()
}

describe('SettingsPanel 宠物开关状态回显（NP-06）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    ;(window as unknown as Record<string, unknown>).tuzhanPet = petBridge
  })
  afterEach(() => {
    delete (window as unknown as Record<string, unknown>).tuzhanPet
  })

  it('打开设置时宠物开关回显真实状态（getPetState=true → 勾选）', async () => {
    const wrapper = mount(
      SettingsPanel,
      { props: { show: false, personaName: '菟菚' }, global: { stubs: { teleport: true } } },
    )
    await wrapper.setProps({ show: true })
    await flushPromises()

    expect(petBridge.getPetState).toHaveBeenCalled()
    // 桌面宠物开关在「陪伴与外观」分类里
    await switchTab(wrapper, '陪伴与外观')
    const checkbox = wrapper.get('input[aria-label="桌面宠物"]')
    expect((checkbox.element as HTMLInputElement).checked).toBe(true)
  })

  it('getPetState 失败不阻塞设置页打开（保持默认关闭态）', async () => {
    petBridge.getPetState.mockRejectedValue(new Error('ipc boom'))
    const wrapper = mount(
      SettingsPanel,
      { props: { show: false, personaName: '菟菚' }, global: { stubs: { teleport: true } } },
    )
    await wrapper.setProps({ show: true })
    await flushPromises()

    await switchTab(wrapper, '陪伴与外观')
    const checkbox = wrapper.get('input[aria-label="桌面宠物"]')
    expect((checkbox.element as HTMLInputElement).checked).toBe(false)
  })

  it('NP-07：单价输入回显配置值，保存时随 body 提交', async () => {
    apiFetchMock.mockImplementation(async (path: string, opts?: { method?: string; body?: string }) => {
      if (path === '/api/config' && !opts?.method) {
        return {
          ok: true,
          json: async () => ({
            ok: true,
            config: {
              llm_base_url: 'https://api.deepseek.com/v1',
              llm_model: 'deepseek-chat',
              llm_price_input_per_mtok: 2,
              llm_price_output_per_mtok: 8,
            },
          }),
        }
      }
      return { ok: true, json: async () => ({ ok: true }) }
    })

    const wrapper = mount(
      SettingsPanel,
      { props: { show: false, personaName: '菟菚' }, global: { stubs: { teleport: true } } },
    )
    await wrapper.setProps({ show: true })
    await flushPromises()

    // 默认分类就是「模型配置」，单价字段开箱可见
    const inputField = wrapper.get('input[aria-label="输入单价（元每百万token）"]')
    const outputField = wrapper.get('input[aria-label="输出单价（元每百万token）"]')
    expect((inputField.element as HTMLInputElement).value).toBe('2')
    expect((outputField.element as HTMLInputElement).value).toBe('8')

    await inputField.setValue('3.5')
    // 触发保存（按文本精确定位，面板内其他区域也有按钮）
    const saveBtn = wrapper.findAll('button').find((b) => b.text() === '保存')
    expect(saveBtn).toBeTruthy()
    await saveBtn!.trigger('click')
    await flushPromises()

    const postCall = apiFetchMock.mock.calls.find(
      (c) => c[0] === '/api/config' && c[1]?.method === 'POST',
    )
    expect(postCall).toBeTruthy()
    const body = JSON.parse(String(postCall![1]!.body)) as Record<string, string>
    expect(body.llm_price_input_per_mtok).toBe('3.5')
    expect(body.llm_price_output_per_mtok).toBe('8')
  })

  it('NP-12：打开设置展示备份状态（校验通过）；立即备份后状态刷新', async () => {
    const backupMod = (await import('../../api/backup')) as unknown as {
      getBackupStatus: ReturnType<typeof vi.fn>
      runBackupNow: ReturnType<typeof vi.fn>
    }
    const { getBackupStatus, runBackupNow } = backupMod

    const wrapper = mount(
      SettingsPanel,
      { props: { show: false, personaName: '菟菚' }, global: { stubs: { teleport: true } } },
    )
    await wrapper.setProps({ show: true })
    await flushPromises()

    expect(getBackupStatus).toHaveBeenCalled()
    // 备份状态在「数据与安全」分类里
    await switchTab(wrapper, '数据与安全')
    expect(wrapper.text()).toContain('最新备份校验通过')

    const backupBtn = wrapper.findAll('button').find((b) => b.text() === '立即备份')
    expect(backupBtn).toBeTruthy()
    await backupBtn!.trigger('click')
    await flushPromises()
    expect(runBackupNow).toHaveBeenCalled()
    // 备份成功后会刷新状态（真实场景读到新备份）——最终行回到校验通过
    expect(wrapper.text()).toContain('最新备份校验通过')
  })

  it('NP-12：超 3 天未备份的黄色提醒（stale 样式）', async () => {
    const { getBackupStatus } = (await import('../../api/backup')) as unknown as {
      getBackupStatus: ReturnType<typeof vi.fn>
    }
    getBackupStatus.mockResolvedValue({
      ok: true,
      has_backup: true,
      encrypted_mode: false,
      age_days: 5.2,
      verify: 'pass',
      file_count: 40,
    })

    const wrapper = mount(
      SettingsPanel,
      { props: { show: false, personaName: '菟菚' }, global: { stubs: { teleport: true } } },
    )
    await wrapper.setProps({ show: true })
    await flushPromises()
    await switchTab(wrapper, '数据与安全')

    const line = wrapper.findAll('[role="status"]').find(node => node.text().includes('天前'))
    expect(line, '备份状态行未渲染').toBeTruthy()
    expect(line!.text()).toContain('5 天前')
    // 裸 #hex 已按本片护栏清掉，改为语义 Token 下的 .is-stale 状态类
    expect(line!.classes()).toContain('is-stale')
  })

  it('扩展与诊断分类隐藏底栏保存/取消按钮，只展示关闭按钮', async () => {
    const wrapper = mount(
      SettingsPanel,
      { props: { show: true, personaName: '菟菚' }, global: { stubs: { teleport: true } } },
    )
    await flushPromises()
    expect(wrapper.findAll('button').some(b => b.text().trim() === '保存')).toBe(true)

    await switchTab(wrapper, '扩展')
    expect(wrapper.findAll('button').some(b => b.text().trim() === '保存')).toBe(false)
    expect(wrapper.findAll('button').some(b => b.text().trim() === '关闭')).toBe(true)

    await switchTab(wrapper, '诊断')
    expect(wrapper.findAll('button').some(b => b.text().trim() === '保存')).toBe(false)
    expect(wrapper.findAll('button').some(b => b.text().trim() === '关闭')).toBe(true)
  })
})
