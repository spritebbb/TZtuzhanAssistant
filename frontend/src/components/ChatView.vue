<script setup lang="ts">
// Phase 3 · Slice 3.3 —— 对话舞台编排容器（1,516 行 → 只负责布局与接线）
// 状态机在 composables/useChatSession（无 Pinia 也能跑），立绘读数在 usePortraitState，
// 这里只做三件事：把状态分发给子组件、把事件接回状态机、按挂件形态让出右侧安全区。
import { computed, onMounted, onUnmounted } from 'vue'

import ToolBar from './ToolBar.vue'
import ConfirmPanel from './ConfirmPanel.vue'
import ChatInput from './ChatInput.vue'
import ChatSearchBar from './chat/ChatSearchBar.vue'
import ChatWelcomeHero from './chat/ChatWelcomeHero.vue'
import ChatMessageList from './chat/ChatMessageList.vue'
import PersonaCornerWidget from './chat/PersonaCornerWidget.vue'
import { useChatSession } from '../composables/useChatSession'
import { usePortraitState } from '../composables/usePortraitState'
import { useShellStore } from '../stores/shell'
import { hasAppPinia } from '../stores/piniaGuard'
import { visualQuiet } from '../state/visualState'

const props = defineProps<{
  sessionId: string | null
  reloadKey?: number
  personaName?: string
  personaId?: string
  externalDraft?: string
  externalDraftKey?: number
}>()
const emit = defineEmits<{
  (e: 'open-settings'): void
  (e: 'archived'): void
  (e: 'request-archive'): void
  (e: 'streaming-change', value: boolean): void
}>()

const { mood: portraitMood, moodLabel: portraitMoodLabel, schedule: schedulePortrait, refresh: refreshPortrait, dispose: disposePortrait } = usePortraitState()

const session = useChatSession({
  sessionId: () => props.sessionId,
  reloadKey: () => props.reloadKey,
  personaId: () => props.personaId,
  personaName: () => props.personaName,
  externalDraft: () => props.externalDraft,
  externalDraftKey: () => props.externalDraftKey,
  onStreamingChange: value => emit('streaming-change', value),
  onTurnSettled: () => schedulePortrait(),
})
const {
  messages, input, ephemeralMode, busy, initializing, streaming, toolStatus, pendingConfirm,
  actionError, recapReplaying, searchOpen, searchQuery, groupPositions, canRegenerate,
  canEditLastUser, showArchiveHint, matchSummary, dismissArchiveHint, isGenerating,
} = session

// Pinia 守卫：单测/独立挂载时没有壳层，外观退到默认值而不是抛错
const shell = hasAppPinia() ? useShellStore() : null
const widgetMode = computed(() => shell?.appearance.widgetMode ?? 'cutout')
const wallpaperKind = computed(() => shell?.appearance.wallpaperKind ?? 'scenery')
const flavorPackId = computed(() => shell?.appearance.flavorPack)

/** 桌面端右侧安全区：挂件形态 × 壁纸类型决定让出多少（绝不让挂件压住发送键/气泡） */
const safeArea = computed(() => {
  if (widgetMode.value === 'minimized') return 'safe-min'
  if (widgetMode.value === 'chibi' || wallpaperKind.value === 'character') return 'safe-mid'
  return 'safe-max'
})

function prefill(draft: string): void {
  input.value = draft
}
function dismissArchive(): void {
  dismissArchiveHint.value = true
}
function openActivity(): void {
  shell?.openDrawer('activity')
}

onMounted(() => {
  void session.mount()
  void refreshPortrait()
})
onUnmounted(() => {
  session.dispose()
  disposePortrait()
})
</script>

<template>
  <div class="chat-view" :class="[safeArea, { 'quiet-view': visualQuiet }]">
    <ToolBar />
    <ChatSearchBar
      v-if="searchOpen"
      v-model:query="searchQuery"
      :summary="matchSummary"
      @search="session.runSearch"
      @jump="session.jumpMatch"
      @close="session.closeSearch"
    />
    <div class="stage">
      <ChatMessageList
        v-if="messages.length"
        :messages="messages"
        :group-pos="groupPositions"
        :streaming="streaming"
        :tool-status="toolStatus"
        :persona-name="personaName"
        :search-query="searchQuery"
        :can-regenerate="canRegenerate"
        :can-edit-last-user="canEditLastUser"
        :action-error="actionError"
        :show-archive-hint="showArchiveHint"
        :generating="isGenerating"
        :is-match="session.isMatch"
        :is-active-match="session.isActive"
        :on-ready="session.setScroller"
        :on-measure="session.setMessageEl"
        @archive="emit('request-archive')"
        @dismiss-archive="dismissArchive"
        @regenerate="session.regenerateLast"
        @edit-last="session.editLastUser"
      />
      <ChatWelcomeHero v-else :persona-name="personaName" :flavor-pack-id="flavorPackId" @prefill="prefill" />
    </div>
    <ConfirmPanel :pending="pendingConfirm" @resolve="session.resolveConfirm" />
    <ChatInput
      v-model:input="input"
      v-model:ephemeral="ephemeralMode"
      class="composer"
      :busy="busy || initializing"
      :streaming="streaming"
      :persona-name="personaName"
      @send="session.send"
      @stop="session.stop"
      @file="session.handleImageFile"
    />
    <transition name="fade">
      <div v-if="recapReplaying" class="recap-skip glass-island" role="status" aria-label="离线补算回放中">
        <span>她正在讲你不在的这段时间……</span>
        <button class="recap-btn" @click="session.skipRecap()">跳过</button>
      </div>
    </transition>
    <PersonaCornerWidget
      :mood="portraitMood"
      :mood-label="portraitMoodLabel"
      :persona-name="personaName"
      :quiet="visualQuiet"
      @open-activity="openActivity"
    />
  </div>
</template>

<style scoped>
.chat-view {
  flex: 1; display: flex; flex-direction: column; min-height: 0; position: relative;
  overflow: hidden; --corner-safe: 0px;
}
/* 舞台：消息流 + 欢迎区共用的滚动/居中区，右侧按挂件宽度让位 */
.stage {
  flex: 1; display: flex; flex-direction: column; min-height: 0;
  padding-right: var(--corner-safe);
  transition: padding-right 240ms var(--ease-out-expo);
}
/* 输入岛同样要让出安全区：发送键是她最不该被挡住的地方。选择器带 .chat-view 前缀，
   确保优先级压过 ChatInput 自身的 padding（同一层 scoped 样式，靠分数而不是靠顺序） */
.chat-view .composer { padding-right: calc(var(--corner-safe) + var(--space-5)); transition: padding-right 240ms var(--ease-out-expo); }
@media (min-width: 1080px) {
  .chat-view.safe-max { --corner-safe: var(--corner-safe-max); }
  .chat-view.safe-mid { --corner-safe: var(--corner-safe-mid); }
  .chat-view.safe-min { --corner-safe: var(--corner-safe-min); }
}
/* visualQuiet：跟手切换不许有过渡动画（0ms） */
.quiet-view .stage, .quiet-view .composer { transition: none; }
.recap-skip {
  position: absolute; top: var(--space-4); right: var(--space-5); z-index: var(--z-popover);
  display: inline-flex; align-items: center; gap: var(--space-2); padding: 7px 12px;
  border-radius: var(--radius-full); font-size: var(--font-xs); color: var(--text-secondary);
}
.recap-btn {
  border: 1px solid var(--border-glass); background: transparent; color: var(--text-secondary);
  border-radius: var(--radius-full); padding: 2px 10px; font: inherit; font-size: var(--font-xs); cursor: pointer;
}
.recap-btn:hover { color: var(--text-brand); border-color: var(--ring-focus); }
.fade-enter-active, .fade-leave-active { transition: opacity 250ms var(--ease-out-expo); }
.fade-enter-from, .fade-leave-to { opacity: 0; }
@media (prefers-reduced-motion: reduce) {
  .stage, .composer, .fade-enter-active, .fade-leave-active { transition: none; }
}
</style>
