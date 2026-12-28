<script setup lang="ts">
// Phase 3 · Slice 3.3 —— 对话工作区（消息流 + 归档提示 + 重发操作条 + 贴底滚动宿主）
// 分组渲染：`groupPos` 由 useChatSession.computeMessageGroupPositions 统一派生后传进来，
// 本组件不重新推导（一份口径，避免渲染与单测各算一套）。
// 性能：气泡本身不挂 backdrop-filter，滚动时只有消息流一个合成层（glass.css 的规矩）。
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

import MessageBubble from '../MessageBubble.vue'
import type { GroupPos } from '../../composables/useChatSession'
import type { Message } from '../../api/sessions'

const props = defineProps<{
  messages: Message[]
  groupPos: GroupPos[]
  streaming: boolean
  toolStatus: string
  personaName?: string
  searchQuery: string
  canRegenerate: boolean
  canEditLastUser: boolean
  actionError: string
  showArchiveHint: boolean
  /** 生成中：归档按钮禁用（流式中归档会把对话拆成两半） */
  generating: boolean
  isMatch: (index: number) => boolean
  isActiveMatch: (index: number) => boolean
  /** 把滚动容器交给会话层（搜索定位与自动贴底都要用它） */
  onReady?: (el: HTMLElement | null) => void
  /** 把每条气泡的根节点交给会话层（Ctrl+F 命中的滚动定位） */
  onMeasure?: (index: number, el: unknown) => void
}>()

const emit = defineEmits<{
  (e: 'archive'): void
  (e: 'dismiss-archive'): void
  (e: 'regenerate'): void
  (e: 'edit-last'): void
}>()

const scroller = ref<HTMLElement | null>(null)
onMounted(() => props.onReady?.(scroller.value))
onBeforeUnmount(() => props.onReady?.(null))

const lastIndex = computed(() => props.messages.length - 1)
// 组尾已有内容时，气泡内的「正在调用…」提示不再出现（cursor 只在空内容时渲染），
// 这里补一条流式工具进度行，避免工具循环期间界面看起来卡住。
const showStreamRow = computed(() => (
  props.streaming && !!props.toolStatus && lastIndex.value >= 0
  && !!props.messages[lastIndex.value]?.content
))
</script>

<template>
  <div ref="scroller" class="chat">
    <div v-if="showArchiveHint" class="archive-hint">
      <span class="ah-text">这段对话已经挺长了，要不要先归档存档？</span>
      <button
        class="ah-btn"
        :disabled="generating"
        :title="generating ? '正在生成回复，暂不能归档' : ''"
        @click="emit('archive')"
      >归档当前对话</button>
      <button class="ah-x" aria-label="关闭归档提示" @click="emit('dismiss-archive')">✕</button>
    </div>

    <div
      v-for="(message, index) in messages"
      :key="index"
      class="row"
      :class="[`gp-${groupPos[index] || 'single'}`, { 'is-user': message.role === 'user' }]"
    >
      <MessageBubble
        :ref="(el: any) => props.onMeasure?.(index, el?.$el ?? el)"
        :message="message"
        :group-pos="groupPos[index] || 'single'"
        :is-streaming-last="streaming && index === lastIndex"
        :tool-status="streaming && index === lastIndex ? toolStatus : ''"
        :panel-key="`${message.ts}:${index}`"
        :persona-name="personaName"
        :search-query="searchQuery"
        :is-match="isMatch(index)"
        :is-active-match="isActiveMatch(index)"
      />
    </div>

    <div v-if="showStreamRow" class="stream-status" role="status">{{ toolStatus }}</div>

    <!-- NP-08 重发切片：只对最后一条消息出的操作条（临时消息不显示） -->
    <div v-if="canRegenerate || canEditLastUser" class="msg-actions">
      <button v-if="canRegenerate" class="msg-action" @click="emit('regenerate')">
        ↻ {{ messages[lastIndex]?.retryRequestId ? '重试原请求' : '重新生成' }}
      </button>
      <button v-if="canEditLastUser" class="msg-action" @click="emit('edit-last')">✎ 编辑重发</button>
    </div>
    <div v-if="actionError" class="msg-action-error" role="alert">{{ actionError }}</div>
  </div>
</template>

<style scoped>
.chat {
  flex: 1;
  overflow-y: auto;
  padding: var(--space-5) var(--space-5) var(--space-3);
  display: flex;
  flex-direction: column;
  gap: 0;
  scroll-behavior: smooth;
  position: relative;
  z-index: 2;
}
.row { display: flex; margin-top: 18px; min-width: 0; }
.row.is-user { justify-content: flex-end; }
/* 同一轮拆行组内部收紧到 4px：读起来是「一句一截」，不是一堆独立消息 */
.row.gp-middle,
.row.gp-tail { margin-top: 4px; }
.row:first-child { margin-top: 0; }
.archive-hint {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: var(--space-2);
  padding: var(--space-2) 14px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border-strong);
  background: var(--brand-soft);
  color: var(--text-brand);
  font-size: var(--font-sm);
  flex-shrink: 0;
  animation: rowIn 240ms var(--ease-out-expo) both;
}
.ah-text { flex: 1; min-width: 0; }
.ah-btn {
  font: inherit;
  font-size: var(--font-xs);
  font-weight: 600;
  padding: 4px 12px;
  border: 1px solid var(--brand-solid);
  border-radius: var(--radius-full);
  background: var(--brand-solid);
  color: var(--text-on-brand);
  cursor: pointer;
  white-space: nowrap;
}
.ah-btn:hover { background: var(--brand-solid-hover); }
.ah-btn:disabled { opacity: 0.5; cursor: not-allowed; }
.ah-x {
  border: none;
  background: none;
  color: var(--text-secondary);
  cursor: pointer;
  font-size: var(--font-sm);
  padding: 2px 6px;
  border-radius: var(--radius-xs);
}
.ah-x:hover { background: var(--surface-hover); color: var(--text-primary); }
.stream-status {
  align-self: flex-start;
  margin-top: var(--space-2);
  font-size: var(--font-xs);
  color: var(--text-secondary);
  font-variant-numeric: tabular-nums;
}
.msg-actions { display: flex; gap: var(--space-2); justify-content: flex-end; margin: var(--space-2) 4px; }
.msg-action {
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-full);
  background: none;
  color: var(--text-muted);
  font: inherit;
  font-size: var(--font-xs);
  padding: 3px 12px;
  cursor: pointer;
  transition: color 160ms var(--ease-out-expo), border-color 160ms var(--ease-out-expo);
}
.msg-action:hover { color: var(--text-brand); border-color: var(--ring-focus); background: var(--brand-soft); }
.msg-action-error { text-align: right; font-size: var(--font-xs); color: var(--status-danger); margin: 0 6px var(--space-2); }
@keyframes rowIn {
  from { opacity: 0; transform: translateY(6px); }
  to { opacity: 1; transform: none; }
}
</style>
