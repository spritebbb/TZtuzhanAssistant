// Phase 3 · Slice 3.2 —— 能力协商（界面入口的开关来源）
// 数据源：`GET /api/flags`（功能开关）+ `GET /api/plugins`（插件声明的 ui_capabilities）。
// 降级口径：读不到就保持「简洁布局 + 不额外隐藏入口」，宁可多露一个入口也不误伤主流程。
import { computed, ref } from 'vue'
import { defineStore } from 'pinia'

import { apiFetch } from '../api'

/** 把 'tavern_enabled' 归一成 'tavern'，让调用方不必记住后缀 */
function baseId(id: string): string {
  return id.replace(/_enabled$/, '')
}

export const useCapabilitiesStore = defineStore('capabilities', () => {
  const compactUi = ref(true)
  const flags = ref<Record<string, boolean>>({})
  const pluginCapabilities = ref<string[]>([])
  const loaded = ref(false)

  /** 已点亮的能力 = 为 true 的功能开关 ∪ 已加载插件的 ui_capabilities */
  const enabledCapabilities = computed<string[]>(() => {
    const fromFlags = Object.entries(flags.value)
      .filter(([, value]) => value === true)
      .map(([key]) => key)
    return [...new Set([...fromFlags, ...pluginCapabilities.value])]
  })

  function hasFeature(id: string): boolean {
    const target = baseId(id)
    return enabledCapabilities.value.some(capability => capability === id || baseId(capability) === target)
  }

  async function load(): Promise<void> {
    try {
      const payload = await (await apiFetch('/api/flags')).json()
      const raw = payload?.flags
      if (raw && typeof raw === 'object') {
        const next: Record<string, boolean> = {}
        for (const [key, value] of Object.entries(raw as Record<string, unknown>)) {
          next[key] = value === true
        }
        flags.value = next
        compactUi.value = next.compact_ui_enabled !== false
      }
    } catch {
      // 开关接口不可用（后端未就绪/旧版本）：保持简洁布局与全部入口，主流程不受影响
    }
    try {
      const payload = await (await apiFetch('/api/plugins')).json()
      const list: unknown = payload?.ui_capabilities
      if (Array.isArray(list)) {
        pluginCapabilities.value = list.filter((item): item is string => typeof item === 'string')
      }
    } catch {
      // 插件清单读不到：能力门控退化为「不额外隐藏」，不会挡住既有入口
    } finally {
      loaded.value = true
    }
  }

  return { compactUi, flags, pluginCapabilities, enabledCapabilities, loaded, hasFeature, load }
})
