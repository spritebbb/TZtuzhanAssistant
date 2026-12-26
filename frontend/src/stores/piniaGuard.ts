// Phase 3 · Slice 3.3 —— Pinia 守卫
// 单测（ChatView.test.ts 就没给 global.plugins 注入 Pinia）与独立挂载场景下，
// 组件不许因为没有 store 而抛错；同时必须避免「拿到别的 Pinia 实例上创建的 store」。
// 实现说明：不要用 getActivePinia() 判空——它在 dev 构建里内部会 inject(piniaSymbol)
// 且不带默认值，没注入时每次都会打一条 "injection not found" 警告（脏日志）。
// 这里直接用带默认值的 inject 探测当前组件树有没有注入过 Pinia。
import { hasInjectionContext, inject } from 'vue'
import { piniaSymbol } from 'pinia'

/** 当前组件树是否注入了 Pinia（只在 setup 里调用；非 setup 环境一律返回 false） */
export function hasAppPinia(): boolean {
  if (!hasInjectionContext()) return false
  return inject(piniaSymbol, null) !== null
}
