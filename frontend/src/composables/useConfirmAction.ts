// Phase 3 · Slice 3.4 —— 抽屉子 Tab 共用的「应用内确认」通道（NP-09 口径）
// MemoryPanel 拆成子 Tab 后，每个 Tab 都要能弹出 ConfirmDialog 做两段式确认，
// 但确认状态只属于当前挂载的那个 Tab；这里抽成一个薄组合式函数，避免四份重复。
import { ref } from 'vue'

export function useConfirmAction() {
  const confirmShow = ref(false)
  const confirmTitle = ref('')
  const confirmBody = ref('')
  let resolve: ((ok: boolean) => void) | null = null

  /** 弹出确认框并等待用户选择（确定 = true / 取消或 Esc = false） */
  function ask(title: string, body = ''): Promise<boolean> {
    confirmTitle.value = title
    confirmBody.value = body
    confirmShow.value = true
    return new Promise((done) => { resolve = done })
  }

  function settle(ok: boolean): void {
    confirmShow.value = false
    resolve?.(ok)
    resolve = null
  }

  return { confirmShow, confirmTitle, confirmBody, ask, settle }
}
