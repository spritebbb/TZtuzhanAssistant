// Phase 3 · Slice 3.2 —— 状态层回归
// 覆盖：壳层外观（按人格独立记忆 / 默认月夜·晨光 / Ctrl+Shift+T 明暗快切 / 应用锁清抽屉）、
//      人格切换即时换装与兼容事件、能力门控，以及 WallpaperStage 缺图零破图降级。
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia, type Pinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import WallpaperStage from '../../components/shell/WallpaperStage.vue'
import { APPEARANCE_KEY_PREFIX, builtinCharacterWallpaperForPersona, useShellStore } from '../shell'
import { usePersonaStore } from '../persona'
import { useCapabilitiesStore } from '../capabilities'
import { archiveCurrent } from '../../api/sessions'

const apiState = vi.hoisted(() => ({
  fail: false,
  flags: { compact_ui_enabled: false, tavern_enabled: true } as Record<string, boolean>,
  capabilities: ['tavern'] as string[],
}))

vi.mock('../../api', () => ({
  ensureBaseUrl: vi.fn(async () => 'http://local'),
  apiFetch: vi.fn(async (path: string) => {
    if (apiState.fail) throw new Error('offline')
    const body = path === '/api/flags'
      ? { ok: true, flags: apiState.flags }
      : path === '/api/plugins'
        ? { ok: true, plugins: [], ui_capabilities: apiState.capabilities }
        : {}
    return { ok: true, json: async () => body }
  }),
}))
vi.mock('../../api/sessions', () => ({
  CURRENT_SESSION_ID: 'current',
  archiveCurrent: vi.fn(),
  resetUser: vi.fn(),
}))
vi.mock('../../api/personas', () => ({
  listPersonas: vi.fn(async () => ({
    active: { id: 'default', name: '菟菚', subtitle: '', theme: 'dark', voice: '', active: true, created_at: 0 },
    personas: [],
  })),
  updatePersona: vi.fn(async (id: string, patch: Record<string, unknown>) => ({
    id, name: '菟菚', subtitle: '', theme: 'dark', voice: '', active: true, created_at: 0, ...patch,
  })),
}))

const archiveMock = vi.mocked(archiveCurrent)

let pinia: Pinia

beforeEach(() => {
  localStorage.clear()
  apiState.fail = false
  pinia = createPinia()
  setActivePinia(pinia)
  archiveMock.mockReset()
  document.documentElement.removeAttribute('data-theme')
  document.documentElement.removeAttribute('data-color-mode')
  document.body.className = ''
})

describe('useShellStore · 外观', () => {
  it('菟菚默认月夜温室，旧亮色偏好回落晨光温室', () => {
    const shell = useShellStore()

    const dark = shell.applyPersonaAppearance('default', '菟菚', 'dark')
    expect(dark.presetId).toBe('classic-moonlit')
    expect(dark.colorMode).toBe('dark')
    expect(dark.wallpaperKind).toBe('scenery')
    expect(dark.wallpaperUrl).toContain('bg_moonlit')
    expect(document.documentElement.dataset.theme).toBe('classic-moonlit')
    expect(document.documentElement.dataset.colorMode).toBe('dark')
    expect(document.body.classList.contains('theme-light')).toBe(false)

    const light = shell.applyPersonaAppearance('alt', '菟菚', 'light')
    expect(light.presetId).toBe('classic-daylit')
    expect(light.colorMode).toBe('light')
    expect(light.wallpaperUrl).toContain('bg_daylit')
    expect(document.body.classList.contains('theme-light')).toBe(true)
    expect(document.documentElement.style.getPropertyValue('--wallpaper-blur')).toBe('0px')
    expect(document.documentElement.style.getPropertyValue('--wallpaper-image')).toContain('bg_daylit')
  })

  it('主题与壁纸参数按人格独立记忆，切回来即恢复', () => {
    const shell = useShellStore()
    shell.applyPersonaAppearance('luna', 'Luna', 'dark')
    shell.setWallpaperSettings({ wallpaperScrim: 0.5, wallpaperBlur: 12, wallpaperUrl: 'data:image/png;base64,AAA' })
    expect(document.documentElement.style.getPropertyValue('--wallpaper-blur')).toBe('12px')
    expect(document.documentElement.style.getPropertyValue('--wallpaper-scrim-alpha')).toBe('0.5')

    // 换成菟菚：不继承 luna 的壁纸参数
    shell.applyPersonaAppearance('default', '菟菚', 'dark')
    expect(shell.appearance.wallpaperScrim).toBe(0.2)
    expect(shell.appearance.wallpaperBlur).toBe(0)
    expect(shell.appearance.wallpaperUrl).toContain('bg_moonlit')

    // 切回 luna：本地保存的偏好被合并恢复
    const restored = shell.applyPersonaAppearance('luna', 'Luna', 'dark')
    expect(restored.wallpaperScrim).toBe(0.5)
    expect(restored.wallpaperBlur).toBe(12)
    expect(restored.wallpaperUrl).toBe('data:image/png;base64,AAA')
    expect(localStorage.getItem(APPEARANCE_KEY_PREFIX + 'luna')).toContain('"wallpaperBlur":12')
  })

  it('壁纸参数越界被夹回合法区间，坏数据不污染外观', () => {
    const shell = useShellStore()
    shell.applyPersonaAppearance('default', '菟菚', 'dark')
    shell.setWallpaperSettings({ wallpaperScrim: 9, wallpaperBlur: -30 })
    expect(shell.appearance.wallpaperScrim).toBe(0.78)
    expect(shell.appearance.wallpaperBlur).toBe(0)
  })

  it('老用户只存过 tztuzhan-theme 时仍按旧亮色偏好开局', () => {
    localStorage.setItem('tztuzhan-theme', 'light')
    const shell = useShellStore()
    const prefs = shell.applyPersonaAppearance('default', '菟菚', null)
    expect(prefs.colorMode).toBe('light')
    expect(prefs.presetId).toBe('classic-daylit')
    expect(document.body.classList.contains('theme-light')).toBe(true)
  })

  it('Ctrl+Shift+T 语义：toggleColorMode 明暗互换并换装内置壁纸', () => {
    const shell = useShellStore()
    shell.applyPersonaAppearance('default', '菟菚', 'dark')

    expect(shell.toggleColorMode()).toBe('light')
    expect(shell.colorMode).toBe('light')
    expect(shell.appearance.wallpaperUrl).toContain('bg_daylit')
    expect(document.body.classList.contains('theme-light')).toBe(true)

    expect(shell.toggleColorMode()).toBe('dark')
    expect(document.documentElement.dataset.colorMode).toBe('dark')
    expect(shell.appearance.wallpaperUrl).toContain('bg_moonlit')
  })

  it('Store 初始状态为中性默认，不再强绑菟菚壁纸与文案包', () => {
    const shell = useShellStore()
    expect(shell.appearance.presetId).toBe('classic-moonlit')
    expect(shell.appearance.wallpaperKind).toBe('gradient')
    expect(shell.appearance.wallpaperUrl).toBe('')
    expect(shell.appearance.flavorPack).toBe('neutral')
  })

  it('setThemePreset 仅切换配色，不覆盖 wallpaperKind / wallpaperUrl / widgetMode', () => {
    const shell = useShellStore()
    shell.applyPersonaAppearance('default', '菟菚', 'dark')
    const initialUrl = shell.appearance.wallpaperUrl
    expect(shell.appearance.wallpaperKind).toBe('scenery')
    expect(shell.appearance.widgetMode).toBe('cutout')

    shell.setThemePreset('fatfish-whale')
    expect(shell.appearance.presetId).toBe('fatfish-whale')
    expect(shell.appearance.wallpaperKind).toBe('scenery')
    expect(shell.appearance.wallpaperUrl).toBe(initialUrl)
    expect(shell.appearance.widgetMode).toBe('cutout')

    shell.applyPersonaAppearance('custom', '路人甲', 'dark')
    expect(shell.appearance.wallpaperKind).toBe('gradient')
    shell.setThemePreset('classic-moonlit')
    expect(shell.appearance.presetId).toBe('classic-moonlit')
    expect(shell.appearance.wallpaperKind).toBe('gradient')
    expect(shell.appearance.wallpaperUrl).toBe('')
    shell.setThemePreset('crimson-white')
    expect(shell.appearance.presetId).toBe('crimson-white')
    expect(shell.appearance.wallpaperKind).toBe('gradient')
    expect(shell.appearance.wallpaperUrl).toBe('')
  })

  it('builtinCharacterWallpaperForPersona 按当前人格映射立绘壁纸，未知人格返回空', () => {
    expect(builtinCharacterWallpaperForPersona('大肥鱼', 'dark')).toBe('/bg/bg_fatfish-whale-v1.webp')
    expect(builtinCharacterWallpaperForPersona('菟菚', 'dark')).toBe('/bg/bg_tuzhan-moonlit-v2.webp')
    expect(builtinCharacterWallpaperForPersona('菟菚', 'light')).toBe('/bg/bg_tuzhan-daylit-v2.webp')
    expect(builtinCharacterWallpaperForPersona('路人甲', 'dark')).toBe('')
  })

  it('onAppLocked 收起一切活跃抽屉并拉起锁屏', () => {
    const shell = useShellStore()
    shell.openDrawer('memory')
    shell.sidebarOpen = true
    expect(shell.activeDrawer).toBe('memory')

    shell.onAppLocked()
    expect(shell.activeDrawer).toBeNull()
    expect(shell.sidebarOpen).toBe(false)
    expect(shell.lockScreenOpen).toBe(true)

    shell.applyLockState('inactive')
    expect(shell.lockAvailable).toBe(false)
    shell.applyLockState('unlocked')
    expect(shell.lockAvailable).toBe(true)
  })
})

describe('两套设置窗口互斥', () => {
  it('向导开着时打开设置，向导自动收起（不再叠出第二套配置界面）', () => {
    const shell = useShellStore()
    shell.wizardOpen = true

    shell.openDrawer('settings')

    expect(shell.activeDrawer).toBe('settings')
    expect(shell.wizardOpen).toBe(false)
  })
})

describe('usePersonaStore', () => {
  it('切人格即时换装、重置会话键并派发兼容事件', () => {
    const shell = useShellStore()
    const persona = usePersonaStore()
    const seen: string[] = []
    const listener = (event: Event) => seen.push((event as CustomEvent<{ id: string }>).detail.id)
    window.addEventListener('tztuzhan:persona-switched', listener)

    persona.switchPersona({
      id: 'luna', name: 'Luna', subtitle: '', theme: 'light', voice: '', active: true, created_at: 1,
    })

    expect(persona.activePersona.id).toBe('luna')
    expect(shell.appearancePersonaId).toBe('luna')
    expect(shell.colorMode).toBe('light')
    expect(shell.activeDrawer).toBeNull()
    expect(persona.sessionListKey).toBe(1)
    expect(persona.chatReloadKey).toBe(1)
    expect(seen).toEqual(['luna'])

    window.removeEventListener('tztuzhan:persona-switched', listener)
  })

  it('在场状态跟随 visualState 的默认值', () => {
    const persona = usePersonaStore()
    expect(persona.presenceLabel).toBe('陪伴中')
  })

  it('归档空内容与归档失败都走 toast，全程零 window.alert', async () => {
    const shell = useShellStore()
    const persona = usePersonaStore()
    const alertMock = vi.fn()
    vi.stubGlobal('alert', alertMock)

    archiveMock.mockResolvedValueOnce(null)
    await persona.archiveNow()
    expect(shell.toast?.message).toContain('还没有可归档的内容')

    archiveMock.mockRejectedValueOnce(new Error('boom'))
    await persona.archiveNow()
    expect(shell.toast?.message).toContain('归档失败，请稍后重试')
    expect(alertMock).not.toHaveBeenCalled()
    vi.unstubAllGlobals()
  })
})

describe('useCapabilitiesStore', () => {
  it('合并功能开关与插件能力，tavern 门控可识别带后缀与不带后缀两种写法', async () => {
    const caps = useCapabilitiesStore()
    await caps.load()

    expect(caps.compactUi).toBe(false)
    expect(caps.enabledCapabilities).toContain('tavern_enabled')
    expect(caps.hasFeature('tavern_enabled')).toBe(true)
    expect(caps.hasFeature('tavern')).toBe(true)
    expect(caps.hasFeature('nonexistent_feature')).toBe(false)
  })

  it('后端不可用时静默降级：不抛错、保持简洁布局', async () => {
    apiState.fail = true
    const caps = useCapabilitiesStore()

    await expect(caps.load()).resolves.toBeUndefined()
    expect(caps.compactUi).toBe(true)
    expect(caps.enabledCapabilities).toEqual([])
    expect(caps.hasFeature('tavern')).toBe(false)
  })
})

describe('WallpaperStage', () => {
  it('缺图（@error）时隐藏 img，只留渐变骨架，杜绝破图', async () => {
    const shell = useShellStore()
    shell.applyPersonaAppearance('default', '菟菚', 'dark')

    const wrapper = mount(WallpaperStage, { global: { plugins: [pinia] } })
    expect(wrapper.find('img').exists()).toBe(true)
    expect(wrapper.get('img').attributes('src')).toContain('bg_moonlit')

    await wrapper.get('img').trigger('error')
    expect(wrapper.find('img').exists()).toBe(false)
    expect(wrapper.find('.wallpaper-mesh').exists()).toBe(true)
    expect(wrapper.attributes('data-stage')).toBe('mesh')
    wrapper.unmount()
  })

  it('@load 时尝试采样亮度，环境无 canvas 上下文也不抛错', async () => {
    const shell = useShellStore()
    shell.applyPersonaAppearance('default', '菟菚', 'dark')

    const wrapper = mount(WallpaperStage, { global: { plugins: [pinia] } })
    await wrapper.get('img').trigger('load')
    await flushPromises()

    expect(wrapper.attributes('data-stage')).toBe('image')
    expect(wrapper.find('img').exists()).toBe(true)
    wrapper.unmount()
  })

  it('没有壁纸时只渲染渐变骨架，不渲染 img', () => {
    const shell = useShellStore()
    shell.applyPersonaAppearance('custom', '路人甲', 'dark')

    const wrapper = mount(WallpaperStage, { global: { plugins: [pinia] } })
    expect(wrapper.find('img').exists()).toBe(false)
    expect(wrapper.find('.wallpaper-scrim').exists()).toBe(true)
    wrapper.unmount()
  })
})
