// Phase 3 · Slice 3.2 —— 壳层状态（唯一活跃浮层 / 外观偏好 / 全局提示 / 应用锁）
// 设计约束：App.vue 只留生命周期与快捷键，原先 13 个「xxxOpen」布尔 ref 全部收敛成 activeDrawer。
import { computed, ref } from 'vue'
import { defineStore } from 'pinia'

import { getLockStatus, lockNow, type LockState } from '../api/lock'
import {
  isThemePresetId,
  resolveDefaultAppearanceForPersona,
  type ColorMode,
  type FlavorPackId,
  type PersonaAppearancePrefs,
  type ThemePresetId,
  type WallpaperKind,
  type WidgetMode,
} from '../themes/themeTypes'
import type { NotifyPayload } from '../utils/notify'

/** 同一时刻只允许存在一个活跃浮层（消灭 13 个布尔开关的互斥漂移） */
export type DrawerId =
  | 'memory' | 'knowledge' | 'agent' | 'usage' | 'settings' | 'persona' | 'command' | 'reset'

/** 命令台入口（App 级导航配置；ModalHost 负责渲染与能力门控过滤） */
export interface CommandEntry {
  id: string
  label: string
  hint?: string
  /** 需要的后端能力（如 'tavern_enabled'），缺省表示常显 */
  feature?: string
}

/** 按人格持久化的外观偏好：语义 Token 之外只存「用哪张壁纸、遮罩多厚、模糊多少」 */
export interface AppearancePrefs extends PersonaAppearancePrefs {
  /** 内置壁纸路径或本地上传的 DataURL；'' = 只用极光/纸感渐变底 */
  wallpaperUrl: string
  /** 遮罩不透明度 0.15~0.78 */
  wallpaperScrim: number
  /** 模糊半径 0~24（px） */
  wallpaperBlur: number
  /** 对话阅读区内自动加模糊，避免壁纸和文字抢注意力 */
  autoBlurInChat: boolean
}

export const APPEARANCE_KEY_PREFIX = 'tztuzhan:appearance:v1:'
const RAIL_KEY = 'tztuzhan:rail-collapsed'
const LEGACY_THEME_KEY = 'tztuzhan-theme'
const SCRIM_MIN = 0.15
const SCRIM_MAX = 0.78
const BLUR_MAX = 24
const DEFAULT_SCRIM = 0.2

const BUILTIN_WALLPAPER: Record<'light' | 'dark', string> = {
  dark: '/bg/bg_moonlit-v1.jpg',
  light: '/bg/bg_daylit-greenhouse-v1.png',
}

/** 方案 B 角色剧情壁纸映射（按真实性格校准生成，右三分之一构图 + 左中留白） */
const BUILTIN_CHARACTER_WALLPAPER: Partial<Record<ThemePresetId, string>> = {
  'classic-moonlit': '/bg/bg_tuzhan-moonlit-v2.webp',
  'classic-daylit': '/bg/bg_tuzhan-daylit-v2.webp',
  'fatfish-whale': '/bg/bg_fatfish-whale-v1.webp',
  'gemini-catgirl': '/bg/bg_gemini-catgirl-night.webp',
  'gpt-dragongirl': '/bg/bg_gpt-dragongirl-day.webp',
  'claude-literary': '/bg/bg_claude-literary-day.webp',
}

export function builtinCharacterWallpaper(presetId: ThemePresetId, mode: 'light' | 'dark'): string {
  if (presetId === 'classic-moonlit' || presetId === 'classic-daylit') {
    return mode === 'light' ? '/bg/bg_tuzhan-daylit-v2.webp' : '/bg/bg_tuzhan-moonlit-v2.webp'
  }
  return BUILTIN_CHARACTER_WALLPAPER[presetId] ?? ''
}

const PERSONA_CHAR_WALLPAPERS: readonly { keys: readonly string[]; url: (mode: 'light' | 'dark') => string }[] = [
  { keys: ['大肥鱼', '肥鱼', 'fatfish', '鲸'], url: () => '/bg/bg_fatfish-whale-v1.webp' },
  { keys: ['猫娘', 'gemini', '双子', 'catgirl'], url: () => '/bg/bg_gemini-catgirl-night.webp' },
  { keys: ['龙娘', 'gpt', 'dragongirl'], url: () => '/bg/bg_gpt-dragongirl-day.webp' },
  { keys: ['文学少女', 'claude', 'literary', '林知夏'], url: () => '/bg/bg_claude-literary-day.webp' },
  {
    keys: ['菟菚', 'tuzhan'],
    url: mode => (mode === 'light' ? '/bg/bg_tuzhan-daylit-v2.webp' : '/bg/bg_tuzhan-moonlit-v2.webp'),
  },
]

export function builtinCharacterWallpaperForPersona(personaName: string, mode: 'light' | 'dark'): string {
  const normalized = personaName.toLowerCase()
  const matched = PERSONA_CHAR_WALLPAPERS.find(entry => entry.keys.some(k => normalized.includes(k)))
  return matched ? matched.url(mode) : ''
}

/** 内置实景壁纸（Slice 3.5：设置页的「实景」模式切换要能回到这张图，故对外导出） */
export { BUILTIN_WALLPAPER, BUILTIN_CHARACTER_WALLPAPER }

const FLAVOR_IDS: readonly FlavorPackId[] = ['tuzhan', 'fatfish', 'gemini', 'gpt', 'claude', 'neutral']
const WALLPAPER_KINDS: readonly WallpaperKind[] = ['scenery', 'character', 'gradient']
const WIDGET_MODES: readonly WidgetMode[] = ['cutout', 'chibi', 'minimized']

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value))
}

function autoColorMode(): 'light' | 'dark' {
  const hour = new Date().getHours()
  return hour >= 7 && hour < 19 ? 'light' : 'dark'
}

function normalizeMode(mode: ColorMode): 'light' | 'dark' {
  if (mode === 'auto') return autoColorMode()
  return mode === 'light' ? 'light' : 'dark'
}

/** `?theme=light|dark`：调试与截图验收用的显式覆盖，不落盘 */
function urlModeOverride(): 'light' | 'dark' | null {
  try {
    const value = new URLSearchParams(location.search).get('theme')
    return value === 'light' || value === 'dark' ? value : null
  } catch {
    // 非浏览器环境（SSR/无 location）时忽略查询参数，走默认外观
    return null
  }
}

function defaultAppearance(prefs: PersonaAppearancePrefs, personaName = ''): AppearancePrefs {
  const mode = urlModeOverride() ?? normalizeMode(prefs.colorMode)
  const wallpaperUrl = prefs.wallpaperKind === 'scenery'
    ? BUILTIN_WALLPAPER[mode]
    : prefs.wallpaperKind === 'character'
      ? builtinCharacterWallpaperForPersona(personaName, mode)
      : ''
  return {
    ...prefs,
    colorMode: mode,
    wallpaperUrl,
    wallpaperScrim: DEFAULT_SCRIM,
    wallpaperBlur: 0,
    autoBlurInChat: true,
  }
}

/** 把本地存的任意 JSON 合并回默认外观：逐字段校验类型与范围，坏数据一律丢弃 */
function mergeSaved(base: AppearancePrefs, saved: Record<string, unknown>): AppearancePrefs {
  const next: AppearancePrefs = { ...base }
  if (typeof saved.presetId === 'string' && isThemePresetId(saved.presetId)) {
    next.presetId = saved.presetId as ThemePresetId
  }
  if (saved.colorMode === 'light' || saved.colorMode === 'dark' || saved.colorMode === 'auto') {
    next.colorMode = saved.colorMode
  }
  if (typeof saved.flavorPack === 'string' && FLAVOR_IDS.includes(saved.flavorPack as FlavorPackId)) {
    next.flavorPack = saved.flavorPack as FlavorPackId
  }
  if (typeof saved.wallpaperKind === 'string' && WALLPAPER_KINDS.includes(saved.wallpaperKind as WallpaperKind)) {
    next.wallpaperKind = saved.wallpaperKind as WallpaperKind
  }
  if (typeof saved.widgetMode === 'string' && WIDGET_MODES.includes(saved.widgetMode as WidgetMode)) {
    next.widgetMode = saved.widgetMode as WidgetMode
  }
  if (typeof saved.wallpaperUrl === 'string') next.wallpaperUrl = saved.wallpaperUrl
  if (typeof saved.wallpaperScrim === 'number' && Number.isFinite(saved.wallpaperScrim)) {
    next.wallpaperScrim = clamp(saved.wallpaperScrim, SCRIM_MIN, SCRIM_MAX)
  }
  if (typeof saved.wallpaperBlur === 'number' && Number.isFinite(saved.wallpaperBlur)) {
    next.wallpaperBlur = clamp(saved.wallpaperBlur, 0, BLUR_MAX)
  }
  if (typeof saved.autoBlurInChat === 'boolean') next.autoBlurInChat = saved.autoBlurInChat
  return next
}

function readSaved(personaId: string): Record<string, unknown> | null {
  try {
    const raw = localStorage.getItem(APPEARANCE_KEY_PREFIX + personaId)
    if (!raw) return null
    const parsed: unknown = JSON.parse(raw)
    return parsed && typeof parsed === 'object' ? (parsed as Record<string, unknown>) : null
  } catch {
    // 存储不可用（隐私模式）或内容损坏：当作没保存过，回落到人格默认外观
    return null
  }
}

function readFlag(key: string): boolean {
  try {
    return localStorage.getItem(key) === '1'
  } catch {
    // 存储不可用：折叠偏好不持久化，本次会话仍按默认展开
    return false
  }
}

/** 旧版把明暗偏好单独存在 tztuzhan-theme：新外观没有存档时用它兜底，老用户不掉回默认 */
function readLegacyTheme(): 'light' | 'dark' | null {
  try {
    const value = localStorage.getItem(LEGACY_THEME_KEY)
    return value === 'light' || value === 'dark' ? value : null
  } catch {
    // 存储不可用：没有旧偏好可继承，直接走人格默认外观
    return null
  }
}

function writeStorage(key: string, value: string): void {
  try {
    localStorage.setItem(key, value)
  } catch {
    // 存储不可用时偏好不落盘（会话内仍生效），不打断用户操作
  }
}

/** 把外观写进 documentElement / body：主题预设、亮暗模式、壁纸三件套 CSS 变量 */
function applyDocument(prefs: AppearancePrefs): void {
  if (typeof document === 'undefined') return
  const mode = prefs.colorMode === 'light' ? 'light' : 'dark'
  const root = document.documentElement
  root.dataset.theme = prefs.presetId
  root.dataset.colorMode = mode
  document.body?.classList.toggle('theme-light', mode === 'light')
  const url = prefs.wallpaperUrl.trim()
  root.style.setProperty('--wallpaper-image', url ? `url("${url.replace(/["\\]/g, '')}")` : 'none')
  root.style.setProperty('--wallpaper-blur', `${prefs.wallpaperBlur}px`)
  root.style.setProperty('--wallpaper-scrim-alpha', String(prefs.wallpaperScrim))
}

export const useShellStore = defineStore('shell', () => {
  // —— 浮层：唯一活跃抽屉 + 侧栏 + 锁屏 + 首次向导 ——
  const activeDrawer = ref<DrawerId | null>(null)
  const sidebarOpen = ref(false)
  const railCollapsed = ref(readFlag(RAIL_KEY))
  const lockScreenOpen = ref(false)
  const lockAvailable = ref(false)
  const wizardOpen = ref(false)

  // —— 全局提示 ——
  const toast = ref<NotifyPayload | null>(null)
  let toastTimer: ReturnType<typeof setTimeout> | null = null

  // —— 外观 ——
  const appearance = ref<AppearancePrefs>(defaultAppearance(resolveDefaultAppearanceForPersona('')))
  const appearancePersonaId = ref('')
  const appearancePersonaName = ref('')
  const colorMode = computed<'light' | 'dark'>(() =>
    appearance.value.colorMode === 'light' ? 'light' : 'dark',
  )

  function pushToast(payload: NotifyPayload): void {
    toast.value = payload
    if (toastTimer) clearTimeout(toastTimer)
    toastTimer = setTimeout(() => { toast.value = null }, 3500)
  }

  /** 统一出口：所有原本 `window.alert` 的地方改走这里（零原生弹窗） */
  function showToast(message: string, kind: NotifyPayload['kind'] = 'error'): void {
    pushToast({ message, kind })
  }

  /**
   * 打开抽屉。首启向导与设置弹窗是两套「配置引导」界面：
   * 同屏会互相遮挡、又都要抢焦点（用户实测反馈的「两套设置窗口叠在一起」），
   * 所以任何抽屉一打开就先收掉向导；设置弹窗另在 ModalHost 里加递归守卫。
   */
  function openDrawer(id: DrawerId): void {
    wizardOpen.value = false
    activeDrawer.value = id
    sidebarOpen.value = false
  }

  function closeDrawer(): void {
    activeDrawer.value = null
  }

  function toggleDrawer(id: DrawerId): void {
    activeDrawer.value = activeDrawer.value === id ? null : id
  }

  /** Esc：先收起浮层，再收起窄屏侧栏（一层一次，不做「一次全关」） */
  function dismissTop(): void {
    if (activeDrawer.value) {
      activeDrawer.value = null
      return
    }
    sidebarOpen.value = false
  }

  function toggleRail(): void {
    railCollapsed.value = !railCollapsed.value
    writeStorage(RAIL_KEY, railCollapsed.value ? '1' : '0')
  }

  function persistAppearance(): void {
    if (!appearancePersonaId.value) return
    writeStorage(APPEARANCE_KEY_PREFIX + appearancePersonaId.value, JSON.stringify(appearance.value))
  }

  /**
   * 切人格即时换装：默认外观来自 resolveDefaultAppearanceForPersona，
   * 本地已存该人格偏好时逐字段合并恢复（主题/壁纸/遮罩/模糊都按人格独立记忆）。
   */
  function applyPersonaAppearance(
    personaId: string,
    personaName: string,
    legacyTheme?: 'dark' | 'light' | null,
  ): AppearancePrefs {
    const base = defaultAppearance(
      resolveDefaultAppearanceForPersona(personaName, legacyTheme ?? readLegacyTheme() ?? undefined),
      personaName,
    )
    const saved = readSaved(personaId)
    const next = saved ? mergeSaved(base, saved) : base
    appearancePersonaId.value = personaId
    appearancePersonaName.value = personaName
    appearance.value = next
    applyDocument(next)
    return next
  }

  /** 任意外观补丁：范围校验 → 落盘 → 立即作用于文档 */
  function setWallpaperSettings(patch: Partial<AppearancePrefs>): AppearancePrefs {
    const next = mergeSaved(appearance.value, patch as Record<string, unknown>)
    appearance.value = next
    applyDocument(next)
    persistAppearance()
    return next
  }

  function setThemePreset(id: ThemePresetId): void {
    if (!isThemePresetId(id)) return
    setWallpaperSettings({ presetId: id })
  }

  /** Ctrl+Shift+T 与底栏快切共用；实景与角色立绘顺带在日/夜内置图之间换装 */
  function toggleColorMode(): 'light' | 'dark' {
    const current = appearance.value
    const next = current.colorMode === 'light' ? 'dark' : 'light'
    const builtinScenery = Object.values(BUILTIN_WALLPAPER)
    const builtinChar = Object.values(BUILTIN_CHARACTER_WALLPAPER)
    const patch: Partial<AppearancePrefs> = { colorMode: next }
    if (current.wallpaperKind === 'scenery' && (!current.wallpaperUrl || builtinScenery.includes(current.wallpaperUrl))) {
      patch.wallpaperUrl = BUILTIN_WALLPAPER[next]
    } else if (current.wallpaperKind === 'character' && (!current.wallpaperUrl || builtinChar.includes(current.wallpaperUrl))) {
      patch.wallpaperUrl = builtinCharacterWallpaperForPersona(appearancePersonaName.value, next) || current.wallpaperUrl
    }
    setWallpaperSettings(patch)
    return next
  }

  // —— 应用锁（P3-04）：任何 423 都收敛到这里 ——
  /** 锁定：关掉一切活跃抽屉并拉起锁屏（锁屏期间不展示旧界面数据） */
  function onAppLocked(): void {
    activeDrawer.value = null
    sidebarOpen.value = false
    lockScreenOpen.value = true
  }

  function applyLockState(state: LockState): void {
    lockAvailable.value = state === 'locked' || state === 'unlocked'
  }

  async function refreshLockStatus(): Promise<void> {
    try {
      const status = await getLockStatus()
      // 只认已知状态：异常响应（旧后端/mock 缺 state）不显示锁定入口
      applyLockState(status.state)
      if (status.state === 'locked') onAppLocked()
    } catch {
      // 锁状态读不到不阻塞启动：当作「无锁定能力」，界面不露锁屏入口
    }
  }

  async function lockApp(): Promise<void> {
    try {
      await lockNow()
    } catch {
      // 后端会如实返回错误；本地仍立即收起界面进入锁屏（宁可多锁一次）
    }
    onAppLocked()
  }

  function onUnlocked(): void {
    lockScreenOpen.value = false
    try {
      // 锁定期间启动加载（人格/会话/视觉状态）都拿到过 423，解锁后整页重载一次
      window.location.reload()
    } catch {
      // 嵌入式或测试环境不支持刷新：收起锁屏，继续用当前会话
    }
  }

  return {
    activeDrawer,
    sidebarOpen,
    railCollapsed,
    lockScreenOpen,
    lockAvailable,
    wizardOpen,
    toast,
    appearance,
    appearancePersonaId,
    appearancePersonaName,
    colorMode,
    pushToast,
    showToast,
    openDrawer,
    closeDrawer,
    toggleDrawer,
    dismissTop,
    toggleRail,
    applyPersonaAppearance,
    setWallpaperSettings,
    setThemePreset,
    toggleColorMode,
    onAppLocked,
    applyLockState,
    refreshLockStatus,
    lockApp,
    onUnlocked,
  }
})
