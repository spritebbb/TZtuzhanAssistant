/** NP-11：迷你速聊窗入口（minichat.html）。独立小窗，直连后端流式接口。
 *
 *  样式：minichat.html 不加载 style.css（那是主窗的全局表，会把整套应用规则带进这扇小窗），
 *  所以三层设计系统必须在入口显式引入，顺序与 style.css 一致：原子层 → 语义层 → 本窗组件层。
 *  MiniChat.vue 自身零 <style>，全部 .mini* 规则在 styles/mini-chat.css（零裸色值）。
 */
import { createApp } from 'vue'

import './styles/primitives.css'
import './styles/themes.css'
import './styles/mini-chat.css'
import MiniChat from './components/MiniChat.vue'

const APPEARANCE_PREFIX = 'tztuzhan:appearance:v1:'
const LEGACY_THEME_KEY = 'tztuzhan-theme'

function applyMiniTheme(): void {
  if (typeof document === 'undefined') return
  let presetId = 'classic-moonlit'
  let colorMode: 'light' | 'dark' = 'dark'
  try {
    let raw = localStorage.getItem(`${APPEARANCE_PREFIX}default`)
    if (!raw) {
      for (let i = 0; i < localStorage.length; i += 1) {
        const key = localStorage.key(i)
        if (key && key.startsWith(APPEARANCE_PREFIX)) {
          raw = localStorage.getItem(key)
          if (raw) break
        }
      }
    }
    if (raw) {
      const parsed = JSON.parse(raw) as Record<string, unknown>
      if (typeof parsed.presetId === 'string' && parsed.presetId) presetId = parsed.presetId
      if (parsed.colorMode === 'light' || parsed.colorMode === 'dark') colorMode = parsed.colorMode
    } else {
      const legacy = localStorage.getItem(LEGACY_THEME_KEY)
      if (legacy === 'light' || legacy === 'dark') colorMode = legacy
    }
  } catch {
    // 存储或 JSON 解析异常时保持默认经典暗色主题
  }
  const root = document.documentElement
  root.dataset.theme = presetId
  root.dataset.colorMode = colorMode
  document.body?.classList.toggle('theme-light', colorMode === 'light')
}

applyMiniTheme()
if (typeof window !== 'undefined') {
  window.addEventListener('storage', applyMiniTheme)
}

createApp(MiniChat).mount('#minichat')
