/**
 * Phase 3 · Slice 3.3 —— 立绘情绪读数（右下角挂件与聊天舞台共用）
 * 只读 `/api/meta` 的心情/关系阶段，映射成 5 档透明立绘 + 4 档关系音色；
 * 不写库、不改人格，失败就保留上一帧（不是用户操作失败，不占错误位）。
 */
import { ref, type Ref } from 'vue'

import { apiFetch, ensureBaseUrl } from '../api'
import { portraitBondFor, portraitMoodFor, type PortraitBond, type PortraitMood } from '../utils/portrait'

export interface PortraitState {
  mood: Ref<PortraitMood>
  moodLabel: Ref<string>
  bond: Ref<PortraitBond>
  refresh: () => Promise<void>
  /** 立即读一次 + 1.8s 后再读一次（情绪在回复旁路结算，稍后才落账） */
  schedule: () => void
  dispose: () => void
}

export function usePortraitState(): PortraitState {
  const mood = ref<PortraitMood>('lazy')
  const moodLabel = ref('慵懒')
  const bond = ref<PortraitBond>('initial')
  let timer: ReturnType<typeof setTimeout> | null = null

  async function refresh(): Promise<void> {
    try {
      await ensureBaseUrl()
      const response = await apiFetch('/api/meta')
      const data = await response.json()
      if (data.mood) {
        mood.value = portraitMoodFor(Number(data.mood.value ?? 60))
        moodLabel.value = String(data.mood.label || '平淡')
      }
      if (data.affection) bond.value = portraitBondFor(String(data.affection.stage || '初识'))
    } catch {
      // 状态刷新失败时保留上一帧：她还在，只是读数暂时没更新
    }
  }

  function schedule(): void {
    void refresh()
    if (timer) clearTimeout(timer)
    timer = setTimeout(() => { void refresh() }, 1800)
  }

  function dispose(): void {
    if (timer) clearTimeout(timer)
    timer = null
  }

  return { mood, moodLabel, bond, refresh, schedule, dispose }
}
