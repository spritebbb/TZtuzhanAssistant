// Phase 3 · Slice 3.4 —— 活动类 Tab 共用的「一次记录动作」通道
// 共同目标 / 共同创作 / 共同清单三个 Tab 的写入链路完全同构：
// 置忙 → 清提示 → 调接口 → 用返回的记录替换当前项 → 落成功文案；
// 失败时把后端文案原样透出（没有文案就用中性兜底），绝不清掉用户刚写的内容。
// 抽到这里，三个 Tab 各自只留「怎么应用到列表」这一句差异。
import { ref, type Ref } from 'vue'

export interface RecordAction {
  busy: Ref<boolean>
  error: Ref<string>
  notice: Ref<string>
  /** 执行一次写入；返回是否成功（失败时 error 已填好） */
  run: <T>(action: () => Promise<T>, success: string, apply: (value: T) => void) => Promise<boolean>
  /** 只读动作（例如保存书签）直接写错误文案 */
  fail: (message: string) => void
}

export function useRecordAction(): RecordAction {
  const busy = ref(false)
  const error = ref('')
  const notice = ref('')

  async function run<T>(
    action: () => Promise<T>,
    success: string,
    apply: (value: T) => void,
  ): Promise<boolean> {
    if (busy.value) return false
    busy.value = true
    error.value = ''
    notice.value = ''
    try {
      apply(await action())
      notice.value = success
      return true
    } catch (reason) {
      error.value = reason instanceof Error ? reason.message : '这次没有记上，再试一次'
      return false
    } finally {
      busy.value = false
    }
  }

  function fail(message: string): void {
    error.value = message
  }

  return { busy, error, notice, run, fail }
}
