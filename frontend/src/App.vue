<script setup lang="ts">
// Phase 3 · Slice 3.2 —— 应用外壳（1017 行 → 180 行以内）
// 这里的职责只剩三件：启动/卸载生命周期、全局快捷键、应用锁与全局 toast 通道。
// 浮层、面板、主题、壁纸全部下沉到 stores/* 与 components/shell/*。
import { onMounted, onUnmounted } from 'vue'

import ChatView from './components/ChatView.vue'
import WallpaperStage from './components/shell/WallpaperStage.vue'
import SessionGlassRail from './components/shell/SessionGlassRail.vue'
import ModalHost from './components/shell/ModalHost.vue'
import { apiFetch, ensureBaseUrl } from './api'
import { useShellStore, type CommandEntry } from './stores/shell'
import { usePersonaStore } from './stores/persona'
import { useCapabilitiesStore } from './stores/capabilities'
import { useFocusStore } from './stores/focus'
import { NOTIFY_EVENT, type NotifyPayload } from './utils/notify'
import { FIRST_RUN_FLAG, shouldShowFirstRun } from './utils/firstRun'
import { activeDialog, trapDialogTab } from './utils/dialogFocus'
import { startVisualState, stopVisualState, visualQuiet } from './state/visualState'

const shell = useShellStore()
const persona = usePersonaStore()
const caps = useCapabilitiesStore()
const focus = useFocusStore()

/** 命令台入口目录（App 级导航配置）：标签里的人话括注由 NP-05 黑话翻译门禁约束 */
const COMMANDS: CommandEntry[] = [
  { id: 'activity', label: '共处时光', hint: '一起做点什么' },
  { id: 'dashboard', label: '成长总览', hint: '关系与记忆的总体变化' },
  { id: 'diary', label: '日记', hint: '她写下的日常' },
  { id: 'memory', label: '记忆与了解她', hint: '她记住的事，可改写' },
  { id: 'corner', label: '我们的角落', hint: '一起留下的东西' },
  { id: 'knowledge', label: '书架', hint: '投喂文档给她读' },
  { id: 'agent', label: '任务代理（对她说「帮我分几步做X」就能派活）', hint: '分步骤的活儿交给她' },
  { id: 'usage', label: '用量账本', hint: 'AI 消耗统计' },
  { id: 'tavern', label: '酒馆同玩', hint: '扩展点名她一起玩故事', feature: 'tavern_enabled' },
  { id: 'archive', label: '归档当前对话', hint: '收进侧栏历史' },
  { id: 'theme', label: '切换主题', hint: '明暗模式快切' },
  { id: 'motion', label: '切换动效', hint: '关掉她的呼吸感动作' },
  { id: 'settings', label: '设置', hint: '模型、语音与开关' },
  { id: 'reset', label: '重新开始', hint: '让她忘记你' },
]

function toggleColorMode(): void {
  shell.toggleColorMode()
  void persona.syncColorModeToPersona()
}

function onNotify(event: Event): void {
  shell.pushToast((event as CustomEvent<NotifyPayload>).detail)
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key === 'Tab' && trapDialogTab(event, activeDialog())) return
  const withCommandKey = event.ctrlKey || event.metaKey
  if (withCommandKey && event.key.toLowerCase() === 'k') {
    event.preventDefault()
    shell.toggleDrawer('command')
    return
  }
  if (withCommandKey && event.shiftKey && event.key.toLowerCase() === 't') {
    event.preventDefault()
    toggleColorMode()
    return
  }
  // Esc 逐层退：先关当前浮层，再收窄屏侧栏（与 CommandPalette 自己的 Esc 幂等）
  if (event.key === 'Escape') shell.dismissTop()
}

async function firstRunNeeded(): Promise<boolean> {
  try {
    const config = await (await apiFetch('/api/config')).json()
    return shouldShowFirstRun(localStorage.getItem(FIRST_RUN_FLAG), config)
  } catch {
    // 后端未就绪时不打扰：首次向导留到下次启动再判定（非用户操作失败）
    return false
  }
}

onMounted(async () => {
  document.addEventListener('keydown', onKeydown)
  window.addEventListener(NOTIFY_EVENT, onNotify)
  // 运行期任何 423（后台轮询/面板请求撞上锁定）都会唤起锁屏
  window.addEventListener('tztuzhan:app-locked', shell.onAppLocked)
  // 38项#25 截图热键兜底：ChatView 未挂载时先暂存全局，ChatView 挂载后消费
  window.electronAPI?.onHotkeyScreenshot((shot) => {
    ;(window as Window & { __pendingShot?: unknown }).__pendingShot = shot
  })
  await ensureBaseUrl()
  await persona.loadActivePersona()
  await shell.refreshLockStatus()
  await caps.load()
  shell.wizardOpen = await firstRunNeeded()
  startVisualState(() => persona.activePersona.id)
  focus.start()
})

onUnmounted(() => {
  document.removeEventListener('keydown', onKeydown)
  window.removeEventListener(NOTIFY_EVENT, onNotify)
  window.removeEventListener('tztuzhan:app-locked', shell.onAppLocked)
  focus.stop()
  stopVisualState()
})
</script>

<template>
  <div class="app-root" :class="{ 'visual-quiet': visualQuiet, 'rail-collapsed': shell.railCollapsed }">
    <WallpaperStage />

    <main class="app-main">
      <ChatView
        :session-id="persona.currentSessionId"
        :reload-key="persona.chatReloadKey"
        :persona-name="persona.activePersona.name"
        :persona-id="persona.activePersona.id"
        :external-draft="persona.chatDraft"
        :external-draft-key="persona.chatDraftKey"
        @open-settings="shell.openDrawer('settings')"
        @archived="persona.onArchived"
        @request-archive="persona.archiveNow"
        @streaming-change="persona.setStreaming"
      />
    </main>

    <SessionGlassRail />
    <ModalHost :commands="COMMANDS" />

    <!-- NP-09 全局 toast：聊天流外的失败/信息提示统一走这里 -->
    <transition name="fade">
      <div v-if="shell.toast" class="toast" :class="shell.toast.kind" role="status">{{ shell.toast.message }}</div>
    </transition>
  </div>
</template>

<style scoped>
.app-root { position: relative; display: flex; height: 100vh; overflow: hidden; isolation: isolate; }
/* 主区给左侧悬浮岛留出跑道（导轨是 fixed，靠 margin 让位；折叠/窄屏各一档） */
.app-main {
  position: relative; z-index: var(--z-canvas); flex: 1; min-width: 0;
  display: flex; flex-direction: column;
  margin-left: calc(268px + var(--space-2));
  transition: margin-left 220ms var(--ease-out-expo);
}
.app-root.rail-collapsed .app-main { margin-left: calc(64px + var(--space-2)); }
/* Slice 3.2：全视口壁纸统一由 WallpaperStage 铺设，聊天区不再自带一张实景图。
   Slice 3.3：ChatView 已重写为纯舞台容器（不再有 .chat-view::before 压暗层），
   临时覆盖规则随之删除，壁纸与遮罩只剩 WallpaperStage 一个权威来源。 */
.visual-quiet *, .visual-quiet *::before, .visual-quiet *::after {
  animation-duration: 0.001ms !important; animation-iteration-count: 1 !important; scroll-behavior: auto !important;
}
.toast {
  position: fixed; top: var(--space-4); left: 50%; transform: translateX(-50%); z-index: var(--z-toast);
  max-width: min(460px, 90vw); padding: var(--space-2) var(--space-4);
  border: 1px solid var(--border-strong); border-radius: var(--radius-md);
  background-color: var(--surface-elevated); color: var(--text-primary);
  box-shadow: var(--shadow-glass-lg); font-size: var(--font-sm); line-height: 1.6;
}
.toast.error { border-color: var(--status-danger); color: var(--status-danger); }
.toast.info { border-color: var(--border-glass); }
.fade-enter-active, .fade-leave-active { transition: opacity 180ms var(--ease-out-expo); }
.fade-enter-from, .fade-leave-to { opacity: 0; }
@media (max-width: 959px) {
  .app-main { margin-left: 0; margin-top: calc(52px + var(--space-2)); }
  .app-root.rail-collapsed .app-main { margin-left: 0; }
}
@media (prefers-reduced-motion: reduce) {
  .app-main, .fade-enter-active, .fade-leave-active { transition: none; }
}
</style>
