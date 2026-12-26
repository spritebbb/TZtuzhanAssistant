// Phase 3 · Slice 3.1 —— 主题元数据（纯前端）
// 这一层只描述"主题有哪些、每套长什么样、某个人格该默认用哪套"，
// 不包含任何文案（文案在 flavorPacks.ts），也不触达后端 Prompt。

export type ThemePresetId =
  | 'classic-moonlit'
  | 'classic-daylit'
  | 'fatfish-whale'
  | 'gemini-catgirl'
  | 'gpt-dragongirl'
  | 'claude-literary'
  | 'crimson-white'
  | 'mono-noir'
  | 'sunset-amber'
  | 'sakura-milk'

/** 'auto' = 跟随本地昼夜（7:00–19:00 亮色），由上层解析成 light/dark */
export type ColorMode = 'light' | 'dark' | 'auto'

/** 壁纸类型：实景 / 角色立绘 / 纯渐变（渐变最省 GPU） */
export type WallpaperKind = 'scenery' | 'character' | 'gradient'

/** 桌面挂件形态：抠图 / Q 版 / 最小化（最小化用于避免挡脸撞脸） */
export type WidgetMode = 'cutout' | 'chibi' | 'minimized'

/** 性格皮肤包 ID：只影响前端微文案，不影响模型输出 */
export type FlavorPackId = 'tuzhan' | 'fatfish' | 'gemini' | 'gpt' | 'claude' | 'neutral'

/** 某个人格的外观偏好（后端只需持久化这一份，不存具体色值） */
export interface PersonaAppearancePrefs {
  presetId: ThemePresetId
  colorMode: ColorMode
  wallpaperKind: WallpaperKind
  widgetMode: WidgetMode
  flavorPack: FlavorPackId
}

/** 单个模式下的关键色（与 styles/themes.css 中同名预设逐一对应，测试会核对） */
export interface ThemeModeSpec {
  brandSolid: string
  canvas: string
  textOnBrand: string
}

export interface ThemePreset {
  id: ThemePresetId
  label: string
  owner: string
  glyph: string
  description: string
  light: ThemeModeSpec
  dark: ThemeModeSpec
}

export const THEME_PRESETS: readonly ThemePreset[] = [
  {
    id: 'classic-moonlit',
    label: '菟菚 · 月夜温室 v2',
    owner: '菟菚',
    glyph: '🌙',
    description: '深墨紫底板 + 藤蔓紫罗兰，夜间默认。',
    light: { brandSolid: '#775c91', canvas: '#f7f3fb', textOnBrand: '#ffffff' },
    dark: { brandSolid: '#a99ac5', canvas: '#151522', textOnBrand: '#191727' },
  },
  {
    id: 'classic-daylit',
    label: '菟菚 · 晨光温室 v2',
    owner: '菟菚',
    glyph: '🌿',
    description: '暖白纸张 + 草本绿，日间默认。',
    light: { brandSolid: '#526b3f', canvas: '#f8f3e7', textOnBrand: '#ffffff' },
    dark: { brandSolid: '#a9c07f', canvas: '#131a12', textOnBrand: '#141a10' },
  },
  {
    id: 'fatfish-whale',
    label: 'DeepSeek · 大肥鱼',
    owner: 'DeepSeek',
    glyph: '🐋',
    description: '鲸蓝 + 白米饭，摸鱼也要有干饭人的尊严。',
    light: { brandSolid: '#0f62fe', canvas: '#f4f8ff', textOnBrand: '#ffffff' },
    dark: { brandSolid: '#3b82f6', canvas: '#061024', textOnBrand: '#061024' },
  },
  {
    id: 'gemini-catgirl',
    label: 'Gemini · 双子猫娘',
    owner: 'Gemini',
    glyph: '🐱',
    description: '星紫 + 异瞳红，Surprise 制造者。',
    light: { brandSolid: '#5b4ce6', canvas: '#f6f5ff', textOnBrand: '#ffffff' },
    dark: { brandSolid: '#8b7bff', canvas: '#0b0a1f', textOnBrand: '#0b0a1f' },
  },
  {
    id: 'gpt-dragongirl',
    label: 'GPT · 龙娘',
    owner: 'GPT',
    glyph: '🐉',
    description: '雾紫 + 冷白，AI 界老资历的从容。',
    light: { brandSolid: '#56509e', canvas: '#f5f4fb', textOnBrand: '#ffffff' },
    dark: { brandSolid: '#9e99e8', canvas: '#0e0d22', textOnBrand: '#0e0d22' },
  },
  {
    id: 'claude-literary',
    label: 'Claude · 文学少女',
    owner: 'Claude',
    glyph: '📖',
    description: '陶土橘 + 暖纸，严谨的傲娇大小姐。',
    light: { brandSolid: '#c44819', canvas: '#faf5f1', textOnBrand: '#ffffff' },
    dark: { brandSolid: '#e86f3e', canvas: '#1c0e08', textOnBrand: '#1c0e08' },
  },
  {
    id: 'crimson-white',
    label: '绯红 × 纯白',
    owner: '通用',
    glyph: '🩸',
    description: '高饱和绯红撞纯白，锋利且干净。',
    light: { brandSolid: '#c81e3a', canvas: '#fdf5f6', textOnBrand: '#ffffff' },
    dark: { brandSolid: '#fb7185', canvas: '#23060c', textOnBrand: '#23060c' },
  },
  {
    id: 'mono-noir',
    label: '极简黑 × 纯白',
    owner: '通用',
    glyph: '◼',
    description: '只剩黑白与字重，信息密度最高。',
    light: { brandSolid: '#111318', canvas: '#f6f7f9', textOnBrand: '#ffffff' },
    dark: { brandSolid: '#f8fafc', canvas: '#090a0f', textOnBrand: '#090a0f' },
  },
  {
    id: 'sunset-amber',
    label: '落日橙 × 纯白',
    owner: '通用',
    glyph: '🌇',
    description: '落日橙，暖到有点像傍晚的窗台。',
    light: { brandSolid: '#b83b08', canvas: '#fdf6f0', textOnBrand: '#ffffff' },
    dark: { brandSolid: '#fb923c', canvas: '#240e04', textOnBrand: '#240e04' },
  },
  {
    id: 'sakura-milk',
    label: '樱粉 × 柔白',
    owner: '通用',
    glyph: '🌸',
    description: '樱粉 + 柔白，最轻的一套。',
    light: { brandSolid: '#b83260', canvas: '#fdf4f7', textOnBrand: '#ffffff' },
    dark: { brandSolid: '#f472b6', canvas: '#260816', textOnBrand: '#260816' },
  },
] as const

const PRESET_INDEX: Record<string, ThemePreset> = Object.fromEntries(
  THEME_PRESETS.map(preset => [preset.id, preset]),
)

export function isThemePresetId(value: string): value is ThemePresetId {
  return Object.prototype.hasOwnProperty.call(PRESET_INDEX, value)
}

export function getThemePreset(id: ThemePresetId): ThemePreset {
  return PRESET_INDEX[id] ?? PRESET_INDEX['classic-moonlit']
}

function hit(text: string, needles: readonly string[]): boolean {
  return needles.some(needle => text.includes(needle))
}

function build(
  presetId: ThemePresetId,
  colorMode: 'light' | 'dark',
  flavorPack: FlavorPackId,
  wallpaperKind: WallpaperKind = 'gradient',
): PersonaAppearancePrefs {
  return {
    presetId,
    colorMode,
    wallpaperKind,
    // 角色立绘最容易和桌宠头像撞脸，默认收成最小化挂件
    widgetMode: wallpaperKind === 'character' ? 'minimized' : 'cutout',
    flavorPack,
  }
}

/**
 * 人格名 → 默认外观。只读名字与旧版暗/亮记号，不做网络请求。
 * 匹配顺序按"特异度"排：先四大 AI 拟人，再菟菚/其他。
 */
export function resolveDefaultAppearanceForPersona(
  personaName: string,
  legacyTheme?: 'dark' | 'light',
): PersonaAppearancePrefs {
  const raw = (personaName ?? '').toString()
  const lower = raw.toLowerCase()

  if (hit(lower, ['肥鱼', '鲸', 'deepseek'])) {
    return build('fatfish-whale', 'light', 'fatfish')
  }
  if (hit(lower, ['猫', 'gemini', '双子'])) {
    return build('gemini-catgirl', 'dark', 'gemini')
  }
  if (hit(lower, ['龙', 'gpt'])) {
    return build('gpt-dragongirl', 'light', 'gpt')
  }
  if (hit(lower, ['文学', 'claude'])) {
    return build('claude-literary', 'light', 'claude')
  }

  const isTuzhan = hit(raw, ['菟菚'])
  const flavorPack: FlavorPackId = isTuzhan ? 'tuzhan' : 'neutral'
  // 菟菚沿用现有温室实景图；其他自定义人格走渐变底，省显存也不容易撞图
  const wallpaperKind: WallpaperKind = isTuzhan ? 'scenery' : 'gradient'
  if (legacyTheme === 'light') {
    return build('classic-daylit', 'light', flavorPack, wallpaperKind)
  }
  return build('classic-moonlit', 'dark', flavorPack, wallpaperKind)
}
