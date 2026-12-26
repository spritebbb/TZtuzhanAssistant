// Phase 3 · Slice 3.2 —— 专注陪伴的壳层视图（对 utils/focusMode 单例的 Pinia 封装）
// 计时与对表逻辑仍在 utils/focusMode.ts（带 30s 轮询与每秒倒计时），
// 这里只把「当前会话 / 剩余秒数 / 暂停态 / 徽章文案」搬到 store，让底栏与面板共用同一份读数。
import { computed } from 'vue'
import { defineStore } from 'pinia'

import { useFocusMode } from '../utils/focusMode'

export const useFocusStore = defineStore('focus', () => {
  const mode = useFocusMode()

  const clockText = computed(() => {
    if (!mode.current.value) return ''
    const mm = String(Math.floor(mode.remainingSec.value / 60)).padStart(2, '0')
    const ss = String(mode.remainingSec.value % 60).padStart(2, '0')
    return mode.paused.value ? `已暂停 ${mm}:${ss}` : `${mm}:${ss}`
  })

  return {
    current: mode.current,
    remainingSec: mode.remainingSec,
    paused: mode.paused,
    clockText,
    start: mode.start,
    stop: mode.stop,
  }
})
