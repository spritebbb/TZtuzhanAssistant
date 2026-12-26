// Phase 3 · Slice 3.1 · 原子 UI 组件库 + 主题元数据 + 性格化微文案门禁
import { mount } from '@vue/test-utils'
import { afterEach, describe, expect, it } from 'vitest'
import { nextTick } from 'vue'
import BaseBadge from '../BaseBadge.vue'
import BaseButton from '../BaseButton.vue'
import BaseDrawer from '../BaseDrawer.vue'
import BaseEmpty from '../BaseEmpty.vue'
import BaseModal from '../BaseModal.vue'
import BaseSwitch from '../BaseSwitch.vue'
import BaseTabs from '../BaseTabs.vue'
import CommandPalette from '../CommandPalette.vue'
import { FLAVOR_PACKS, PERSONA_PLACEHOLDER, getFlavorPack, renderFlavorPack } from '../../../themes/flavorPacks'
import { THEME_PRESETS, isThemePresetId, resolveDefaultAppearanceForPersona } from '../../../themes/themeTypes'

afterEach(() => {
  document.body.innerHTML = ''
})

const flush = async () => {
  await nextTick()
  await nextTick()
}

/* ────────────────────────── BaseButton ────────────────────────── */

describe('BaseButton', () => {
  it('点击触发 click，禁用后不再触发', async () => {
    const wrapper = mount(BaseButton, { props: { variant: 'solid-block', size: 'md' }, slots: { default: '保存' } })
    expect(wrapper.text()).toContain('保存')
    await wrapper.trigger('click')
    expect(wrapper.emitted('click')).toHaveLength(1)

    await wrapper.setProps({ disabled: true })
    await wrapper.trigger('click')
    expect(wrapper.emitted('click')).toHaveLength(1)
  })

  it('loading 时禁用并标记 aria-busy', async () => {
    const wrapper = mount(BaseButton, { props: { loading: true } })
    expect(wrapper.attributes('aria-busy')).toBe('true')
    expect(wrapper.attributes('disabled')).toBeDefined()
  })

  it('四种形态各自带出对应 class', () => {
    for (const variant of ['solid-block', 'glass', 'ghost', 'danger'] as const) {
      const wrapper = mount(BaseButton, { props: { variant, size: 'lg' } })
      expect(wrapper.classes()).toContain(`is-${variant}`)
      expect(wrapper.classes()).toContain('size-lg')
      expect(wrapper.attributes('type')).toBe('button')
    }
  })
})

/* ────────────────────────── BaseDrawer ────────────────────────── */

describe('BaseDrawer', () => {
  it('打开后自动聚焦、Tab 焦点陷阱、Esc 关闭并归还焦点', async () => {
    const trigger = document.createElement('button')
    trigger.textContent = '打开抽屉'
    document.body.appendChild(trigger)
    trigger.focus()
    expect(document.activeElement).toBe(trigger)

    const wrapper = mount(BaseDrawer, {
      props: { open: false, title: '观察手记', subtitle: '最近 7 天', width: 380 },
      slots: {
        default: '<button class="inner">内层按钮</button>',
        footer: '<button class="foot-a">甲</button><button class="foot-b">乙</button>',
      },
      attachTo: document.body,
    })

    await wrapper.setProps({ open: true })
    await flush()

    const dialog = wrapper.find('[role="dialog"]')
    expect(dialog.exists()).toBe(true)
    expect(dialog.attributes('aria-modal')).toBe('true')
    expect(dialog.attributes('aria-label')).toBe('观察手记')
    expect((dialog.element as HTMLElement).style.width).toBe('380px')
    // data-autofocus 的关闭键先拿到焦点
    expect(document.activeElement?.getAttribute('aria-label')).toBe('关闭')

    // Tab 从最后一个可聚焦元素回卷到第一个
    const last = wrapper.find('.foot-b').element as HTMLElement
    last.focus()
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true }))
    expect(document.activeElement).toBe(wrapper.find('[aria-label="关闭"]').element)

    // Esc 请求关闭
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    expect(wrapper.emitted('close')).toHaveLength(1)

    // 真正关闭后焦点回到触发元素
    await wrapper.setProps({ open: false })
    await flush()
    expect(document.activeElement).toBe(trigger)

    wrapper.unmount()
  })
})

/* ────────────────────────── BaseModal ────────────────────────── */

describe('BaseModal', () => {
  it('渲染对话框语义、最大宽度与 Esc 关闭', async () => {
    const wrapper = mount(BaseModal, {
      props: { open: false, title: '确认重置', maxWidth: 420 },
      slots: { default: '<p>会把数据清空</p>', footer: '<button class="ok">确定</button>' },
      attachTo: document.body,
    })

    await wrapper.setProps({ open: true })
    await flush()

    const dialog = wrapper.find('[role="dialog"]')
    expect(dialog.exists()).toBe(true)
    expect(dialog.attributes('aria-modal')).toBe('true')
    expect(dialog.attributes('aria-label')).toBe('确认重置')
    expect((dialog.element as HTMLElement).style.maxWidth).toBe('420px')
    expect(wrapper.text()).toContain('会把数据清空')
    expect(document.activeElement?.getAttribute('aria-label')).toBe('关闭')

    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    expect(wrapper.emitted('close')).toHaveLength(1)

    wrapper.unmount()
  })
})

/* ────────────────────────── BaseTabs ────────────────────────── */

describe('BaseTabs', () => {
  const tabs = [
    { id: 'memory', label: '记忆' },
    { id: 'diary', label: '日记', badge: 3 },
    { id: 'secret', label: '机密', disabled: true },
    { id: 'usage', label: '用量' },
  ]

  it('渲染 tablist/tab 语义与徽标', () => {
    const wrapper = mount(BaseTabs, { props: { tabs, modelValue: 'memory' } })
    expect(wrapper.attributes('role')).toBe('tablist')
    const buttons = wrapper.findAll('[role="tab"]')
    expect(buttons).toHaveLength(4)
    expect(buttons[0].attributes('aria-selected')).toBe('true')
    expect(buttons[0].attributes('tabindex')).toBe('0')
    expect(buttons[1].attributes('tabindex')).toBe('-1')
    expect(buttons[1].text()).toContain('3')
    expect(buttons[2].attributes('disabled')).toBeDefined()
  })

  it('方向键 / Home / End 切换并跳过 disabled', async () => {
    const wrapper = mount(BaseTabs, { props: { tabs, modelValue: 'memory' } })
    const tablist = wrapper.find('[role="tablist"]')

    await tablist.trigger('keydown', { key: 'ArrowRight' })
    expect(wrapper.emitted('update:modelValue')?.at(-1)).toEqual(['diary'])

    // 从 diary 继续右移必须跳过 disabled 的「机密」
    await wrapper.setProps({ modelValue: 'diary' })
    await tablist.trigger('keydown', { key: 'ArrowRight' })
    expect(wrapper.emitted('update:modelValue')?.at(-1)).toEqual(['usage'])

    await tablist.trigger('keydown', { key: 'Home' })
    expect(wrapper.emitted('update:modelValue')?.at(-1)).toEqual(['memory'])

    await tablist.trigger('keydown', { key: 'End' })
    expect(wrapper.emitted('update:modelValue')?.at(-1)).toEqual(['usage'])

    // 左移从 memory 环绕到最后一个可用项
    await wrapper.setProps({ modelValue: 'memory' })
    await tablist.trigger('keydown', { key: 'ArrowLeft' })
    expect(wrapper.emitted('update:modelValue')?.at(-1)).toEqual(['usage'])
  })
})

/* ────────────────────────── BaseSwitch / Badge / Empty ────────────────────────── */

describe('轻量原子组件', () => {
  it('BaseSwitch 用 role=switch 表达状态并双向通知', async () => {
    const wrapper = mount(BaseSwitch, { props: { modelValue: false, label: '夜间提醒' } })
    expect(wrapper.find('[role="switch"]').attributes('aria-checked')).toBe('false')
    await wrapper.find('[role="switch"]').trigger('click')
    expect(wrapper.emitted('update:modelValue')?.[0]).toEqual([true])
    expect(wrapper.emitted('change')?.[0]).toEqual([true])

    await wrapper.setProps({ modelValue: true })
    expect(wrapper.find('[role="switch"]').attributes('aria-checked')).toBe('true')
  })

  it('BaseBadge 按语义色调出对应 class', () => {
    const wrapper = mount(BaseBadge, { props: { tone: 'warn', dot: true }, slots: { default: '待确认' } })
    expect(wrapper.classes()).toContain('tone-warn')
    expect(wrapper.text()).toContain('待确认')
  })

  it('BaseEmpty 显示标题/说明并可插入操作', () => {
    const wrapper = mount(BaseEmpty, {
      props: { title: '书架还空着', description: '等你放第一本' },
      slots: { default: '<button>去添加</button>' },
    })
    expect(wrapper.text()).toContain('书架还空着')
    expect(wrapper.text()).toContain('等你放第一本')
    expect(wrapper.find('.empty-actions').exists()).toBe(true)
  })
})

/* ────────────────────────── CommandPalette ────────────────────────── */

describe('CommandPalette', () => {
  const items = [
    { id: 'settings', label: '打开设置', keywords: ['setting', '偏好'] },
    { id: 'focus', label: '开始专注', hint: '25 分钟' },
    { id: 'lock', label: '锁定屏幕' },
  ]

  it('渲染命令面板 dialog 与最近使用分组', async () => {
    const wrapper = mount(CommandPalette, {
      props: { open: true, items, recentIds: ['lock'] },
      attachTo: document.body,
    })
    await flush()

    const dialog = wrapper.find('[role="dialog"]')
    expect(dialog.exists()).toBe(true)
    expect(dialog.attributes('aria-label')).toBe('命令面板')

    const options = wrapper.findAll('[role="option"]')
    expect(options).toHaveLength(3)
    // 最近使用的排在第一位
    expect(options[0].text()).toContain('锁定屏幕')
    expect(options[0].classes()).toContain('is-recent')
    wrapper.unmount()
  })

  it('支持自定义 ariaLabel（兼容旧 E2E）', async () => {
    const wrapper = mount(CommandPalette, { props: { open: true, items, ariaLabel: '快捷命令' } })
    expect(wrapper.find('[role="dialog"]').attributes('aria-label')).toBe('快捷命令')
  })

  it('输入实时过滤 / ↑↓ 选择 / Enter 执行 / Esc 关闭', async () => {
    const wrapper = mount(CommandPalette, {
      props: { open: true, items, recentIds: ['lock'] },
      attachTo: document.body,
    })
    await flush()

    const input = wrapper.find('input')
    await input.setValue('专注')
    const filtered = wrapper.findAll('[role="option"]')
    expect(filtered).toHaveLength(1)
    expect(filtered[0].text()).toContain('开始专注')

    // 关键词也能命中
    await input.setValue('偏好')
    expect(wrapper.findAll('[role="option"]')).toHaveLength(1)

    await input.setValue('')
    await nextTick()
    expect(wrapper.findAll('[role="option"]')).toHaveLength(3)

    // 最近使用的 lock 在首位，ArrowDown 一次 → settings
    await input.trigger('keydown', { key: 'ArrowDown' })
    expect(wrapper.findAll('[role="option"]')[1].classes()).toContain('is-active')

    await input.trigger('keydown', { key: 'Enter' })
    expect(wrapper.emitted('select')?.[0]?.[0]).toBe('settings')
    expect(wrapper.emitted('close')).toHaveLength(1)

    await input.trigger('keydown', { key: 'Escape' })
    expect(wrapper.emitted('close')).toHaveLength(2)
    wrapper.unmount()
  })
})

/* ────────────────────────── 主题元数据 ────────────────────────── */

describe('resolveDefaultAppearanceForPersona', () => {
  it('菟菚默认月夜，旧亮色偏好回落晨光', () => {
    const moonlit = resolveDefaultAppearanceForPersona('菟菚')
    expect(moonlit.presetId).toBe('classic-moonlit')
    expect(moonlit.colorMode).toBe('dark')
    expect(moonlit.flavorPack).toBe('tuzhan')
    expect(moonlit.wallpaperKind).toBe('scenery')

    const daylit = resolveDefaultAppearanceForPersona('菟菚', 'light')
    expect(daylit.presetId).toBe('classic-daylit')
    expect(daylit.colorMode).toBe('light')
  })

  it('四大 AI 拟人自动匹配到各自的专属皮肤', () => {
    const cases: [string, string, string, string][] = [
      ['大肥鱼', 'fatfish-whale', 'light', 'fatfish'],
      ['DeepSeek 鲸', 'fatfish-whale', 'light', 'fatfish'],
      ['双子猫娘', 'gemini-catgirl', 'dark', 'gemini'],
      ['Gemini', 'gemini-catgirl', 'dark', 'gemini'],
      ['小龙女', 'gpt-dragongirl', 'light', 'gpt'],
      ['GPT 助手', 'gpt-dragongirl', 'light', 'gpt'],
      ['文学少女', 'claude-literary', 'light', 'claude'],
      ['Claude', 'claude-literary', 'light', 'claude'],
    ]
    for (const [name, presetId, colorMode, flavorPack] of cases) {
      const prefs = resolveDefaultAppearanceForPersona(name)
      expect(prefs.presetId, name).toBe(presetId)
      expect(prefs.colorMode, name).toBe(colorMode)
      expect(prefs.flavorPack, name).toBe(flavorPack)
    }
  })

  it('陌生人格走中性包与渐变壁纸，角色壁纸默认收最小化挂件', () => {
    const prefs = resolveDefaultAppearanceForPersona('路人甲')
    expect(prefs.presetId).toBe('classic-moonlit')
    expect(prefs.flavorPack).toBe('neutral')
    expect(prefs.wallpaperKind).toBe('gradient')
    expect(prefs.widgetMode).toBe('cutout')
  })

  it('THEME_PRESETS 恰好 10 套且 ID 可校验', () => {
    expect(THEME_PRESETS).toHaveLength(10)
    expect(new Set(THEME_PRESETS.map(preset => preset.id)).size).toBe(10)
    expect(isThemePresetId('fatfish-whale')).toBe(true)
    expect(isThemePresetId('not-a-theme')).toBe(false)
    for (const preset of THEME_PRESETS) {
      expect(preset.light.brandSolid).toMatch(/^#[0-9a-f]{6}$/i)
      expect(preset.dark.brandSolid).toMatch(/^#[0-9a-f]{6}$/i)
    }
  })
})

/* ────────────────────────── 性格化微文案 ────────────────────────── */

const POKE_EMOTIONS = ['excited', 'happy', 'lazy', 'plain', 'low'] as const

function allStrings(pack: (typeof FLAVOR_PACKS)[keyof typeof FLAVOR_PACKS]): string[] {
  return [
    pack.welcomeTitle,
    ...pack.inspirationChips,
    pack.composerPlaceholder,
    pack.ephemeralPlaceholder,
    pack.thinkingLabel,
    pack.emptySearch,
    pack.emptyBookshelf,
    ...POKE_EMOTIONS.map(emotion => pack.pokeLines[emotion]),
    pack.toolLabel('search'),
    pack.toolLabel('memory'),
    pack.toolLabel('unknown_tool'),
  ]
}

describe('flavorPacks', () => {
  it('六个性格包结构完整（3 枚灵感芯片 + 5 档情绪）', () => {
    const ids = ['tuzhan', 'fatfish', 'gemini', 'gpt', 'claude', 'neutral'] as const
    for (const id of ids) {
      const pack = FLAVOR_PACKS[id]
      expect(pack.id, id).toBe(id)
      expect(pack.inspirationChips, id).toHaveLength(3)
      expect(Object.keys(pack.pokeLines).sort(), id).toEqual([...POKE_EMOTIONS].sort())
      for (const text of allStrings(pack)) expect(text.length, `${id} 文案不能为空`).toBeGreaterThan(0)
    }
  })

  it('菟菚包不出现「呢/呀/啦/嘛/哦」句尾语气词', () => {
    const offenders = allStrings(FLAVOR_PACKS.tuzhan).filter(text => /[呢呀啦嘛哦]/.test(text))
    expect(offenders, '菟菚是冷调书卷气，禁止软萌语气词').toEqual([])
  })

  it('中性包支持 ${personaName} 插值', () => {
    expect(FLAVOR_PACKS.neutral.welcomeTitle).toContain(PERSONA_PLACEHOLDER)
    const rendered = renderFlavorPack('neutral', '阿绫')
    expect(rendered.welcomeTitle).toContain('阿绫')
    expect(rendered.welcomeTitle).not.toContain(PERSONA_PLACEHOLDER)
    expect(rendered.composerPlaceholder).toContain('阿绫')
    expect(rendered.pokeLines.plain).toContain('阿绫')
    // 未提供人格名时退到中性称呼，不留下裸占位符
    expect(renderFlavorPack('neutral').welcomeTitle).not.toContain(PERSONA_PLACEHOLDER)
  })

  it('未知皮肤包回落到中性包，避免渲染空文案', () => {
    expect(getFlavorPack('does-not-exist' as never).id).toBe('neutral')
    expect(getFlavorPack(null).id).toBe('neutral')
    expect(getFlavorPack('fatfish').id).toBe('fatfish')
  })

  it('大肥鱼/猫娘/龙娘/文学少女各自的性格关键词到位', () => {
    expect(FLAVOR_PACKS.fatfish.welcomeTitle).toContain('白饭')
    expect(FLAVOR_PACKS.fatfish.thinkingLabel).toContain('DeepThink')
    expect(FLAVOR_PACKS.gemini.welcomeTitle).toContain('Surprise')
    expect(FLAVOR_PACKS.gpt.welcomeTitle).toContain('不必慌')
    expect(FLAVOR_PACKS.claude.welcomeTitle).toContain('茶刚沏好')
    expect(FLAVOR_PACKS.claude.pokeLines.lazy).toContain('摸鱼的蓝鲸')
    expect(FLAVOR_PACKS.tuzhan.welcomeTitle).toContain('咖啡')
  })
})
