// 抽屉 / 模态框共用的"对话框壳"行为：打开自动聚焦、Tab 焦点陷阱、Esc 关闭、
// 关闭后把焦点还给触发元素。底层仍用 src/utils/dialogFocus.ts 的既有实现，
// 这样新的原子组件和旧弹窗（overlay + activeDialog）共用同一套焦点口径。
import { nextTick, onBeforeUnmount, onMounted, watch, type Ref } from 'vue'
import { focusFirst, trapDialogTab } from '../../utils/dialogFocus'

export interface DialogShellOptions {
  /** 当前是否打开（用 getter，避免父子间 props 引用过期） */
  open: () => boolean
  /** 对话框根元素 */
  panel: Ref<HTMLElement | null>
  /** 请求关闭（Esc / 点遮罩 / 点关闭键） */
  close: () => void
}

export function useDialogShell(options: DialogShellOptions): void {
  let restoreTarget: HTMLElement | null = null
  let listening = false

  function onKeydown(event: KeyboardEvent) {
    if (!options.open()) return
    if (event.key === 'Escape') {
      event.preventDefault()
      options.close()
      return
    }
    trapDialogTab(event, options.panel.value)
  }

  async function activate() {
    restoreTarget = document.activeElement instanceof HTMLElement ? document.activeElement : null
    if (!listening) {
      document.addEventListener('keydown', onKeydown)
      listening = true
    }
    await nextTick()
    focusFirst(options.panel.value)
  }

  function deactivate() {
    if (listening) {
      document.removeEventListener('keydown', onKeydown)
      listening = false
    }
    const target = restoreTarget
    restoreTarget = null
    target?.focus()
  }

  onMounted(() => {
    if (options.open()) void activate()
  })

  watch(options.open, open => {
    if (open) void activate()
    else deactivate()
  })

  onBeforeUnmount(() => {
    if (listening) document.removeEventListener('keydown', onKeydown)
    listening = false
  })
}
