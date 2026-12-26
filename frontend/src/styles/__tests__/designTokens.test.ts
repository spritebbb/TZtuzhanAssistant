// Phase 3 · Slice 3.1 · 设计系统门禁测试
// 四道硬门：
//  1) src 下所有 .vue/.css 里的 var(--*) 引用必须都有定义（零未定义变量）；
//  2) themes.css 的 10 套预设 × 亮/暗 = 20 组合，语义 Key 集合并入基线后必须 100% 对称且完整（45 个）；
//  3) 全部 20 组合按 WCAG 2.1 相对亮度算法，品牌色/正文/次级/弱化文字对比度 >= 4.5；
//  4) components/ui/*.vue 每文件 <= 280 行，<style> 块内零裸 #hex / rgba() 字面量。
import { readFileSync, readdirSync } from 'node:fs'
import { join, relative, resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import { THEME_PRESETS } from '../../themes/themeTypes'

const SRC = resolve(process.cwd(), 'src')

/* ────────────────────────── 通用工具 ────────────────────────── */

function walk(dir: string, out: string[] = []): string[] {
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name)
    if (entry.isDirectory()) walk(full, out)
    else if (/\.(vue|css)$/.test(entry.name)) out.push(full)
  }
  return out
}

function stripComments(css: string): string {
  return css.replace(/\/\*[\s\S]*?\*\//g, '')
}

function styleOnly(source: string): string {
  return [...source.matchAll(/<style[^>]*>([\s\S]*?)<\/style>/g)].map(match => match[1]).join('\n')
}

/** 取"样式部分"：.vue 只看 <style>，.css 看全文；两者都先剔注释 */
function stylesheet(absolutePath: string): string {
  const raw = readFileSync(absolutePath, 'utf8')
  return stripComments(absolutePath.endsWith('.vue') ? styleOnly(raw) : raw)
}

function parseRules(css: string): { selector: string; body: string }[] {
  const rules: { selector: string; body: string }[] = []
  let cursor = 0
  while (cursor < css.length) {
    const open = css.indexOf('{', cursor)
    if (open < 0) break
    const close = css.indexOf('}', open)
    if (close < 0) break
    rules.push({ selector: css.slice(cursor, open).trim(), body: css.slice(open + 1, close) })
    cursor = close + 1
  }
  return rules
}

function declarations(body: string): Map<string, string> {
  const map = new Map<string, string>()
  for (const match of body.matchAll(/(--[A-Za-z0-9_-]+)\s*:\s*([^;]+);/g)) {
    map.set(match[1], match[2].trim())
  }
  return map
}

/* ────────────────────────── 45 个语义 Token 名录 ────────────────────────── */

const SEMANTIC_KEYS = [
  '--wallpaper-image',
  '--wallpaper-fallback-mesh',
  '--wallpaper-focus',
  '--wallpaper-blur',
  '--wallpaper-scrim-alpha',
  '--wallpaper-scrim-color',
  '--wallpaper-vignette',
  '--surface-canvas',
  '--surface-glass-rail',
  '--surface-glass-island',
  '--surface-glass-bubble',
  '--surface-glass-drawer',
  '--surface-elevated',
  '--surface-subtle',
  '--surface-hover',
  '--surface-active',
  '--glass-blur',
  '--glass-saturate',
  '--glass-inner-highlight',
  '--text-primary',
  '--text-secondary',
  '--text-muted',
  '--text-on-brand',
  '--text-brand',
  '--brand-solid',
  '--brand-solid-hover',
  '--brand-solid-active',
  '--brand-soft',
  '--accent',
  '--accent-light',
  '--accent-deep',
  '--border-subtle',
  '--border-strong',
  '--border-glass',
  '--ring-focus',
  '--shadow-glass-sm',
  '--shadow-glass-md',
  '--shadow-glass-lg',
  '--widget-drop-shadow',
  '--status-ok',
  '--status-ok-soft',
  '--status-warn',
  '--status-warn-soft',
  '--status-danger',
  '--status-danger-soft',
] as const

const MODES = ['light', 'dark'] as const

const themesCss = stripComments(readFileSync(join(SRC, 'styles', 'themes.css'), 'utf8'))
const themeRules = parseRules(themesCss)

function mergeInto(target: Map<string, string>, source: Map<string, string>): void {
  for (const [key, value] of source) target.set(key, value)
}

const baseline: Record<'light' | 'dark', Map<string, string>> = {
  light: new Map(),
  dark: new Map(),
}
const presetBlocks = new Map<string, Map<string, string>>()

for (const rule of themeRules) {
  const parts = rule.selector.split(',').map(part => part.trim())
  const decls = declarations(rule.body)
  for (const part of parts) {
    if (part === '[data-color-mode="dark"]' || part === ':root') {
      mergeInto(baseline.dark, decls)
      continue
    }
    if (part === '[data-color-mode="light"]') {
      mergeInto(baseline.light, decls)
      continue
    }
    const themeMatch = part.match(/^\[data-theme="([^"]+)"\]\[data-color-mode="(light|dark)"\]$/)
    if (themeMatch) presetBlocks.set(`${themeMatch[1]}|${themeMatch[2]}`, decls)
  }
}

interface Combo {
  id: string
  mode: 'light' | 'dark'
  tokens: Map<string, string>
}

const combos: Combo[] = []
for (const preset of THEME_PRESETS) {
  for (const mode of MODES) {
    const tokens = new Map(baseline[mode])
    mergeInto(tokens, presetBlocks.get(`${preset.id}|${mode}`) ?? new Map())
    combos.push({ id: preset.id, mode, tokens })
  }
}

/* ────────────────────────── WCAG 2.1 对比度 ────────────────────────── */

function luminance(hex: string): number {
  const channels = [1, 3, 5]
    .map(offset => Number.parseInt(hex.slice(offset, offset + 2), 16) / 255)
    .map(value => (value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4))
  return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]
}

function contrast(foreground: string, background: string): number {
  const values = [luminance(foreground), luminance(background)].sort((a, b) => b - a)
  return (values[0] + 0.05) / (values[1] + 0.05)
}

function hexOf(tokens: Map<string, string>, key: string, label: string): string {
  const value = tokens.get(key)
  if (!value) throw new Error(`${label} 缺少语义 Token ${key}`)
  const trimmed = value.trim()
  if (!/^#[0-9a-fA-F]{6}$/.test(trimmed)) {
    throw new Error(`${label} 的 ${key} 必须是 6 位裸 hex，实际为 ${trimmed}`)
  }
  return trimmed
}

/* ────────────────────────── 4 道门 ────────────────────────── */

describe('Phase 3 · 设计系统 Token 门禁', () => {
  it('src 下所有 var(--*) 引用都有定义（零未定义变量）', () => {
    const files = walk(SRC)
    const sheets = files.map(file => ({ file, css: stylesheet(file) }))

    const defined = new Set<string>()
    for (const { css } of sheets) {
      for (const match of css.matchAll(/(--[A-Za-z0-9_-]+)\s*:/g)) defined.add(match[1])
    }

    const missing: string[] = []
    for (const { file, css } of sheets) {
      for (const match of css.matchAll(/var\(\s*(--[A-Za-z0-9_-]+)/g)) {
        if (!defined.has(match[1])) missing.push(`${relative(SRC, file)} → var(${match[1]})`)
      }
    }

    expect([...new Set(missing)], '存在未定义的 CSS 变量引用').toEqual([])
  })

  it('20 个预设组合的语义 Key 集合 100% 对称且完整（45 个）', () => {
    expect(combos).toHaveLength(20)
    const expected = [...SEMANTIC_KEYS].sort()

    for (const combo of combos) {
      const label = `${combo.id} · ${combo.mode}`
      const keys = [...combo.tokens.keys()].sort()
      expect(keys, `${label} 的语义 Key 集合不完整`).toEqual(expected)
    }

    // 20 个组合必须两两集合一致（对称性 = 任何一套主题都能完整覆盖全部语义位）
    const signatures = new Set(combos.map(combo => [...combo.tokens.keys()].sort().join('|')))
    expect(signatures.size, '20 个组合的 Key 集合必须完全一致').toBe(1)

    // 预设名录与 themes.css 的 data-theme 必须逐一对应（不能有孤儿主题块）
    const cssPresetIds = [...new Set([...presetBlocks.keys()].map(key => key.split('|')[0]))].sort()
    const declaredIds = THEME_PRESETS.map(preset => preset.id).sort()
    expect(cssPresetIds, 'themes.css 的预设 ID 与 THEME_PRESETS 不一致').toEqual(declaredIds)
    expect(presetBlocks.size, '每套预设都必须给出亮/暗两份定义').toBe(20)
  })

  it('全部 20 组合满足 WCAG 2.1 AA（品牌色与正文类文字 ≥ 4.5）', () => {
    const failures: string[] = []

    for (const combo of combos) {
      const label = `${combo.id} · ${combo.mode}`
      const brand = hexOf(combo.tokens, '--brand-solid', label)
      const onBrand = hexOf(combo.tokens, '--text-on-brand', label)
      const elevated = hexOf(combo.tokens, '--surface-elevated', label)
      const canvas = hexOf(combo.tokens, '--surface-canvas', label)

      const pairs: [string, string, string][] = [
        ['--brand-solid', brand, onBrand],
        ['--text-primary@elevated', hexOf(combo.tokens, '--text-primary', label), elevated],
        ['--text-secondary@elevated', hexOf(combo.tokens, '--text-secondary', label), elevated],
        ['--text-muted@elevated', hexOf(combo.tokens, '--text-muted', label), elevated],
        ['--text-primary@canvas', hexOf(combo.tokens, '--text-primary', label), canvas],
        ['--text-secondary@canvas', hexOf(combo.tokens, '--text-secondary', label), canvas],
        ['--text-muted@canvas', hexOf(combo.tokens, '--text-muted', label), canvas],
      ]

      for (const [name, foreground, background] of pairs) {
        const ratio = contrast(foreground, background)
        if (ratio < 4.5) failures.push(`${label} ${name} = ${ratio.toFixed(2)} < 4.5`)
      }
    }

    expect(failures, '对比度未达 WCAG 2.1 AA').toEqual([])
  })

  it('THEME_PRESETS 的关键色与 themes.css 保持一致', () => {
    for (const preset of THEME_PRESETS) {
      for (const mode of MODES) {
        const tokens = new Map([
          ...baseline[mode],
          ...(presetBlocks.get(`${preset.id}|${mode}`) ?? new Map()),
        ])
        const label = `${preset.id} · ${mode}`
        expect(tokens.get('--brand-solid'), `${label} brand-solid`).toBe(preset[mode].brandSolid)
        expect(tokens.get('--surface-canvas'), `${label} surface-canvas`).toBe(preset[mode].canvas)
        expect(tokens.get('--text-on-brand'), `${label} text-on-brand`).toBe(preset[mode].textOnBrand)
      }
    }
  })

  it('components/ui/*.vue 行数 <= 280 且样式块零裸 hex / rgba()', () => {
    const uiDir = join(SRC, 'components', 'ui')
    const vueFiles = readdirSync(uiDir).filter(name => name.endsWith('.vue'))
    expect(vueFiles.length, '原子组件库至少要包含 8 个组件').toBeGreaterThanOrEqual(8)

    for (const name of vueFiles) {
      const source = readFileSync(join(uiDir, name), 'utf8')
      const lines = source.split(/\r?\n/).length
      // 绝对上限 280 行（本片门禁），同时卡住 Brief 对原子组件更严的 200 行口径
      expect(lines, `${name} 行数 ${lines} 超过 280 行上限`).toBeLessThanOrEqual(280)
      expect(lines, `${name} 行数 ${lines} 超过原子组件 200 行口径`).toBeLessThanOrEqual(200)

      const style = stripComments(styleOnly(source))
      expect(style.match(/#[0-9a-fA-F]{3,8}\b/)?.[0], `${name} <style> 出现裸 hex 色值`).toBeUndefined()
      expect(style.match(/rgba?\(/)?.[0], `${name} <style> 出现 rgba() 字面量`).toBeUndefined()
    }
  })

  // Phase 3 · Slice 3.2：壳层（四层景深）与根组件纳入同一道门禁——
  // 行数 <= 280（App.vue 更严的 180 单独卡），<style> 零裸 #hex / rgba()。
  it('components/shell/*.vue 与 App.vue 行数 <= 280 且样式块零裸 hex / rgba()', () => {
    const shellDir = join(SRC, 'components', 'shell')
    const shellFiles = readdirSync(shellDir).filter(name => name.endsWith('.vue'))
    expect(shellFiles.sort(), '壳层必须包含四个文件').toEqual([
      'ModalHost.vue',
      'ResetAccountModal.vue',
      'SessionGlassRail.vue',
      'WallpaperStage.vue',
    ])

    const targets = [...shellFiles.map(name => join(shellDir, name)), join(SRC, 'App.vue')]
    for (const file of targets) {
      const label = relative(SRC, file)
      const source = readFileSync(file, 'utf8')
      const lines = source.split(/\r?\n/).length
      expect(lines, `${label} 行数 ${lines} 超过 280 行上限`).toBeLessThanOrEqual(280)

      const style = stripComments(styleOnly(source))
      expect(style.match(/#[0-9a-fA-F]{3,8}\b/)?.[0], `${label} <style> 出现裸 hex 色值`).toBeUndefined()
      expect(style.match(/rgba?\(/)?.[0], `${label} <style> 出现 rgba() 字面量`).toBeUndefined()
    }

    // 拆瘦后的 App.vue 必须 <= 180 行（Slice 3.2 的硬指标：1017 -> 180）
    const appLines = readFileSync(join(SRC, 'App.vue'), 'utf8').split(/\r?\n/).length
    expect(appLines, `App.vue 行数 ${appLines} 超过 180 行上限`).toBeLessThanOrEqual(180)
  })

  // Phase 3 · Slice 3.3：对话巨石拆解后的门禁——components/chat/*.vue 与三个原入口组件
  // 一起卡「行数上限 + <style> 零裸 #hex / rgba()」。裸色值一旦混进气泡，20 套主题就有的跟有的不跟。
  it('components/chat/*.vue 与 ChatView/MessageBubble/ChatInput 行数达标且样式零裸色值', () => {
    const chatDir = join(SRC, 'components', 'chat')
    const chatFiles = readdirSync(chatDir).filter(name => name.endsWith('.vue'))
    for (const required of [
      'ChatMessageList.vue',
      'ChatSearchBar.vue',
      'ChatWelcomeHero.vue',
      'MessageExplainDrawer.vue',
      'PersonaCornerWidget.vue',
    ]) {
      expect(chatFiles, `缺少对话子组件 ${required}`).toContain(required)
    }

    const targets = [
      ...chatFiles.map(name => join(chatDir, name)),
      join(SRC, 'components', 'ChatView.vue'),
      join(SRC, 'components', 'MessageBubble.vue'),
      join(SRC, 'components', 'ChatInput.vue'),
      // 高危操作确认卡片栈也挂在对话流里（内联 alertdialog 卡片，不走 BaseModal），
      // 样式已全部搬到 styles/confirm-panel.css，组件文件本身零 <style>。
      join(SRC, 'components', 'ConfirmPanel.vue'),
    ]

    // Brief 的逐文件上限（比通用 280 更严，写进门禁防回归）
    const caps: Record<string, number> = {
      'ChatSearchBar.vue': 110,
      'ChatWelcomeHero.vue': 100,
      'ChatMessageList.vue': 190,
      'MessageExplainDrawer.vue': 180,
      'PersonaCornerWidget.vue': 190,
      'MessageBubble.vue': 230,
      'ChatInput.vue': 240,
      'ChatView.vue': 220,
      // 清理遗留样式后：只留结构 + 行为，卡片样式在 styles/confirm-panel.css
      'ConfirmPanel.vue': 160,
    }

    for (const file of targets) {
      const label = relative(SRC, file)
      const source = readFileSync(file, 'utf8')
      const lines = source.split(/\r?\n/).length
      expect(lines, `${label} 行数 ${lines} 超过 280 行上限`).toBeLessThanOrEqual(280)
      const cap = caps[file.split(/[\\/]/).pop() as string]
      if (cap) expect(lines, `${label} 行数 ${lines} 超过本片 ${cap} 行口径`).toBeLessThanOrEqual(cap)

      const style = stripComments(styleOnly(source))
      expect(style.match(/#[0-9a-fA-F]{3,8}\b/)?.[0], `${label} <style> 出现裸 hex 色值`).toBeUndefined()
      expect(style.match(/rgba?\(/)?.[0], `${label} <style> 出现 rgba() 字面量`).toBeUndefined()
    }

    // 确认卡片栈清空内联样式后必须零 <style> 块（样式全部在 styles/confirm-panel.css）
    expect(
      styleOnly(readFileSync(join(SRC, 'components', 'ConfirmPanel.vue'), 'utf8')).trim(),
      'ConfirmPanel.vue 不应再自带 <style>',
    ).toBe('')

    // 搬出去的样式表一起验，避免「把色值挪到别的文件」绕过门禁：
    // 零裸 #hex / rgba()，且零 Phase-2 遗留变量（--danger / --primary / --text-invert 等）
    const confirmSheet = stripComments(readFileSync(join(SRC, 'styles', 'confirm-panel.css'), 'utf8'))
    expect(confirmSheet.match(/#[0-9a-fA-F]{3,8}\b/)?.[0], 'confirm-panel.css 出现裸 hex 色值').toBeUndefined()
    expect(confirmSheet.match(/rgba?\(/)?.[0], 'confirm-panel.css 出现 rgba() 字面量').toBeUndefined()
    const legacy = confirmSheet.match(
      /--(danger-soft|primary-soft|primary-text|text-invert|text-faint|text-dim|border-light|edge-active|shadow-md|bg-hover|danger|primary|text)(?![\w-])/,
    )
    expect(legacy?.[0], 'confirm-panel.css 出现 Phase-2 遗留变量').toBeUndefined()
  })

  // Phase 3 · Slice 3.4（Prune-2 收敛）：业务巨石抽屉只剩「记住的事」一个，书架面板随后
  // 也拆成 BaseDrawer 壳 + styles/panel-content.css 内容层——面板壳 + memory 子组件一起卡
  // 「行数上限」与「<style> 零裸 #hex / rgba()」。
  // 抽屉内容样式统一收在 styles/panel-content.css（.panel-tab 前缀 + 全是语义 Token），
  // 所以这里连那份样式表一起验，避免「把色值挪到别的文件」绕过门禁。
  it('记忆抽屉、书架面板与 memory 子组件行数达标且样式零裸色值', () => {
    const panels = ['MemoryPanel.vue', 'KnowledgePanel.vue'].map(name => join(SRC, 'components', name))

    const groups: { label: string; required: string[] }[] = [
      {
        label: 'memory',
        required: ['FactsTableTab.vue', 'HerUnderstandingTab.vue', 'RelationshipBundleTab.vue'],
      },
    ]

    const groupFiles: string[] = []
    for (const group of groups) {
      const dir = join(SRC, 'components', group.label)
      const found = walk(dir).filter(file => file.endsWith('.vue'))
      const names = found.map(file => relative(dir, file).split(/[\\/]/).join('/'))
      for (const required of group.required) {
        expect(names, `${group.label} 缺少子组件 ${required}`).toContain(required)
      }
      groupFiles.push(...found)
    }

    // Brief 的逐文件口径：记忆面板壳 <= 200，书架面板 <= 250，子组件 <= 260（通用上限 280）
    const caps: Record<string, number> = {
      'MemoryPanel.vue': 200,
      'KnowledgePanel.vue': 250,
    }

    for (const file of [...panels, ...groupFiles]) {
      const label = relative(SRC, file)
      const source = readFileSync(file, 'utf8')
      const lines = source.split(/\r?\n/).length
      expect(lines, `${label} 行数 ${lines} 超过 280 行上限`).toBeLessThanOrEqual(280)
      const cap = caps[file.split(/[\\/]/).pop() as string]
      if (cap) expect(lines, `${label} 行数 ${lines} 超过面板壳 ${cap} 行口径`).toBeLessThanOrEqual(cap)
      else expect(lines, `${label} 行数 ${lines} 超过子组件 260 行口径`).toBeLessThanOrEqual(260)

      const style = stripComments(styleOnly(source))
      expect(style.match(/#[0-9a-fA-F]{3,8}\b/)?.[0], `${label} <style> 出现裸 hex 色值`).toBeUndefined()
      expect(style.match(/rgba?\(/)?.[0], `${label} <style> 出现 rgba() 字面量`).toBeUndefined()
    }

    const sheet = stripComments(readFileSync(join(SRC, 'styles', 'panel-content.css'), 'utf8'))
    expect(sheet.match(/#[0-9a-fA-F]{3,8}\b/)?.[0], 'panel-content.css 出现裸 hex 色值').toBeUndefined()
    expect(sheet.match(/rgba?\(/)?.[0], 'panel-content.css 出现 rgba() 字面量').toBeUndefined()
  })

  // Phase 3 · Slice 3.5：设置巨石（1,128 行）拆成「双栏 5 分类壳 + settings/*.vue 面板」后的门禁——
  // 壳与全部面板一起卡「行数上限 + <style> 零裸 #hex / rgba()」。
  // 面板的内容样式统一收在 styles/settings-content.css（.settings 前缀，全是语义 Token），
  // 所以那份样式表也一起验，避免「把色值挪到别的文件」绕过门禁。
  it('SettingsPanel 与 components/settings/*.vue 行数达标且样式零裸色值', () => {
    const settingsDir = join(SRC, 'components', 'settings')
    expect(readdirSync(settingsDir).length, '设置面板目录应存在').toBeGreaterThan(0)
    const panelFiles = readdirSync(settingsDir).filter(name => name.endsWith('.vue'))
    for (const required of [
      'ModelConfigPane.vue',
      'CompanionPrefsPane.vue',
      'AppearanceWorkshop.vue',
      'DataSecurityPane.vue',
      'ExtensionsPane.vue',
      'McpServersSection.vue',
      'DiagnosticsPane.vue',
      'DiagnosticsAuditLog.vue',
    ]) {
      expect(panelFiles, `缺少设置分类面板 ${required}`).toContain(required)
    }

    const targets = [
      join(SRC, 'components', 'SettingsPanel.vue'),
      ...panelFiles.map(name => join(settingsDir, name)),
    ]

    // Brief 的逐文件口径：壳 <= 180，五个分类面板 <= 250/260/250/250/240（通用上限 280）
    const caps: Record<string, number> = {
      'SettingsPanel.vue': 180,
      'ModelConfigPane.vue': 250,
      'CompanionPrefsPane.vue': 260,
      'DataSecurityPane.vue': 250,
      'ExtensionsPane.vue': 250,
      'DiagnosticsPane.vue': 240,
      'AppearanceWorkshop.vue': 240,
      'McpServersSection.vue': 200,
      'DiagnosticsAuditLog.vue': 170,
      // Part 2B：通用插件面板槽位（三种 kind 一个渲染口，超出 160 行说明它在长第二个职责）
      'PluginPanelView.vue': 160,
    }

    for (const file of targets) {
      const label = relative(SRC, file)
      const source = readFileSync(file, 'utf8')
      const lines = source.split(/\r?\n/).length
      expect(lines, `${label} 行数 ${lines} 超过 280 行上限`).toBeLessThanOrEqual(280)
      const cap = caps[file.split(/[\\/]/).pop() as string]
      if (cap) expect(lines, `${label} 行数 ${lines} 超过本片 ${cap} 行口径`).toBeLessThanOrEqual(cap)

      const style = stripComments(styleOnly(source))
      expect(style.match(/#[0-9a-fA-F]{3,8}\b/)?.[0], `${label} <style> 出现裸 hex 色值`).toBeUndefined()
      expect(style.match(/rgba?\(/)?.[0], `${label} <style> 出现 rgba() 字面量`).toBeUndefined()
    }

    const sheet = stripComments(readFileSync(join(SRC, 'styles', 'settings-content.css'), 'utf8'))
    expect(sheet.match(/#[0-9a-fA-F]{3,8}\b/)?.[0], 'settings-content.css 出现裸 hex 色值').toBeUndefined()
    expect(sheet.match(/rgba?\(/)?.[0], 'settings-content.css 出现 rgba() 字面量').toBeUndefined()
  })

  // Phase 3 · Slice 3.6：归档侧栏巨石（806 行）拆成「1 壳 + components/session/*.vue 三个子组件」后
  // 的门禁——四个组件文件一起卡「行数上限 + <style> 零裸 #hex / rgba()」。
  // 侧栏样式全部收在 styles/session-list.css（.sidebar / .viewer-mask 前缀 + 语义 Token），
  // 所以那份样式表也一起验，避免「把色值挪到别的文件」绕过门禁。
  it('SessionList 壳、components/session/*.vue 与 session-list.css 行数达标且样式零裸色值', () => {
    const sessionDir = join(SRC, 'components', 'session')
    const subFiles = readdirSync(sessionDir).filter(name => name.endsWith('.vue'))
    for (const required of [
      'SessionArchiveList.vue',
      'SessionMoodCard.vue',
      'SessionArchiveViewer.vue',
    ]) {
      expect(subFiles, `缺少会话侧栏子组件 ${required}`).toContain(required)
    }

    // Brief 的逐文件口径（比通用 280 更严，写进门禁防回归）
    const caps: Record<string, number> = {
      'SessionList.vue': 180,
      'SessionArchiveList.vue': 180,
      'SessionMoodCard.vue': 100,
      'SessionArchiveViewer.vue': 100,
    }

    const shell = join(SRC, 'components', 'SessionList.vue')
    const targets = [shell, ...subFiles.map(name => join(sessionDir, name))]

    for (const file of targets) {
      const label = relative(SRC, file)
      const source = readFileSync(file, 'utf8')
      const lines = source.split(/\r?\n/).length
      expect(lines, `${label} 行数 ${lines} 超过 280 行上限`).toBeLessThanOrEqual(280)
      const name = file.split(/[\\/]/).pop() as string
      // 子组件通用口径 260 行；壳另有更严的 200 硬上限
      if (file !== shell) expect(lines, `${label} 行数 ${lines} 超过子组件 260 行口径`).toBeLessThanOrEqual(260)
      else expect(lines, `${label} 行数 ${lines} 超过壳 200 行上限`).toBeLessThanOrEqual(200)
      const cap = caps[name]
      if (cap) expect(lines, `${label} 行数 ${lines} 超过本片 ${cap} 行口径`).toBeLessThanOrEqual(cap)

      const style = stripComments(styleOnly(source))
      expect(style.match(/#[0-9a-fA-F]{3,8}\b/)?.[0], `${label} <style> 出现裸 hex 色值`).toBeUndefined()
      expect(style.match(/rgba?\(/)?.[0], `${label} <style> 出现 rgba() 字面量`).toBeUndefined()
    }

    // 拆瘦后的壳必须零 <style> 块（样式全在 styles/session-list.css）
    expect(styleOnly(readFileSync(shell, 'utf8')).trim(), 'SessionList.vue 不应再自带 <style>').toBe('')

    const sheet = stripComments(readFileSync(join(SRC, 'styles', 'session-list.css'), 'utf8'))
    expect(sheet.match(/#[0-9a-fA-F]{3,8}\b/)?.[0], 'session-list.css 出现裸 hex 色值').toBeUndefined()
    expect(sheet.match(/rgba?\(/)?.[0], 'session-list.css 出现 rgba() 字面量').toBeUndefined()
  })

  // Phase 3 · Slice 3.7（NP-11 迷你速聊窗）：这扇窗是独立入口（minichat.html → mini-main.ts），
  // 不加载 style.css，所以它的样式必须自己走语义层——否则 20 套主题在这扇窗里一张都不跟。
  // 门禁：MiniChat.vue <= 180 行且零 <style> 块；styles/mini-chat.css 零裸 #hex / rgba()；
  // 入口必须显式引入 primitives → themes → mini-chat 三张表（漏一张就是裸样式窗口）。
  it('MiniChat.vue 与 styles/mini-chat.css 行数达标、零 <style>、零裸色值', () => {
    const vueFile = join(SRC, 'components', 'MiniChat.vue')
    const source = readFileSync(vueFile, 'utf8')
    const lines = source.split(/\r?\n/).length
    expect(lines, `MiniChat.vue 行数 ${lines} 超过 180 行上限`).toBeLessThanOrEqual(180)
    expect(
      styleOnly(source).trim(),
      'MiniChat.vue 不应再自带 <style>（样式全部在 styles/mini-chat.css）',
    ).toBe('')

    const sheet = stripComments(readFileSync(join(SRC, 'styles', 'mini-chat.css'), 'utf8'))
    expect(sheet.match(/#[0-9a-fA-F]{3,8}\b/)?.[0], 'mini-chat.css 出现裸 hex 色值').toBeUndefined()
    expect(sheet.match(/rgba?\(/)?.[0], 'mini-chat.css 出现 rgba() 字面量').toBeUndefined()

    // 独立入口必须显式引入三层设计系统（顺序：原子层 → 语义层 → 本窗组件层）
    const entry = readFileSync(join(SRC, 'mini-main.ts'), 'utf8')
    for (const css of ['primitives.css', 'themes.css', 'mini-chat.css']) {
      expect(entry, `mini-main.ts 缺少对 styles/${css} 的引入`).toContain(`./styles/${css}`)
    }
  })
})
