import { createApp } from 'vue'
import { createPinia } from 'pinia'
import App from './App.vue'
import './style.css'

// Phase 3 · Slice 3.2：状态层统一走 Pinia（壳层/人格/能力三个 store；Prune-2 已移除专注计时）
createApp(App).use(createPinia()).mount('#app')
