<script setup lang="ts">
// Phase 3 · Slice 3.3 —— 气泡底部操作条（时间 / 不留痕标记 / 溯源开关 / 朗读 / 复制 / 整轮反馈）
// 从 MessageBubble 抽出的原因：668 行的巨石里这一条占了大半，且状态（朗读态、复制态、
// 反馈态）与气泡正文完全无关，独立后各自可读可测。
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

import { TTS_STATE_EVENT, playTts, stopTts, type TtsState, type TtsStatus } from '../../utils/tts'
import type { Message } from '../../api/sessions'

const props = defineProps<{
  message: Message
  ttsKey: string
  isStreamingLast: boolean
  whyOpen: boolean
  whySummary: string
  whyPanelId: string
  pinned: boolean
}>()

const emit = defineEmits<{
  (e: 'toggle-why'): void
}>()

const copied = ref(false)
const copyFailed = ref(false)
const ttsStatus = ref<TtsStatus>('idle')
const feedbackSent = ref(false)
const feedbackBusy = ref(false)
const feedbackFailed = ref(false)

const isBot = computed(() => props.message.role === 'bot')
// 复制/展开任一件事发生后都保持操作条常显（否则鼠标一移开按钮就消失，反馈看不到）
const alwaysVisible = computed(() => props.pinned || copied.value)
const canCopy = computed(() => isBot.value && !!props.message.content && !props.isStreamingLast)
const canExplain = computed(() => isBot.value && !!props.message.explanation && !props.isStreamingLast)
// 整轮反馈只在数据消息（拆行组组尾）上露出：逐行都带按钮会把「整轮评价」变成逐行评价
const canFeedback = computed(() => isBot.value && !!props.message.content && !props.isStreamingLast
  && !props.message.ephemeral && !props.message.continuation)

function formatTime(ts: number): string {
  const d = new Date(ts * 1000)
  const hm = `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
  return d.toDateString() === new Date().toDateString() ? hm : `${d.getMonth() + 1}/${d.getDate()} ${hm}`
}

function onTtsState(event: Event): void {
  const state = (event as CustomEvent<TtsState>).detail
  if (!state) return
  if (state.key === props.ttsKey) ttsStatus.value = state.status
  else if (state.status === 'loading' || state.status === 'playing') ttsStatus.value = 'idle'
}
function toggleSpeech(): void {
  if (ttsStatus.value === 'loading' || ttsStatus.value === 'playing') stopTts()
  else void playTts(props.message.content, props.ttsKey)
}
async function copyText(text: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(text)
    copied.value = true
    setTimeout(() => { copied.value = false }, 1500)
  } catch {
    // 剪贴板权限被拒/不可用：给可见反馈而不是让按钮毫无反应
    copyFailed.value = true
    setTimeout(() => { copyFailed.value = false }, 1800)
  }
}
// 38项#32 整轮反馈：「这轮回答不好」→ reply_quality 学习候选（后端自己定位最近一轮）
async function markBadReply(): Promise<void> {
  if (feedbackSent.value || feedbackBusy.value) return
  feedbackBusy.value = true
  feedbackFailed.value = false
  try {
    const { sendReplyFeedback } = await import('../../api/chat')
    await sendReplyFeedback()
    feedbackSent.value = true
  } catch {
    feedbackFailed.value = true
    setTimeout(() => { feedbackFailed.value = false }, 1800)
  } finally {
    feedbackBusy.value = false
  }
}

onMounted(() => window.addEventListener(TTS_STATE_EVENT, onTtsState))
onBeforeUnmount(() => window.removeEventListener(TTS_STATE_EVENT, onTtsState))
</script>

<template>
  <div class="meta" :class="{ pinned: alwaysVisible }">
    <span class="time">{{ formatTime(message.ts) }}</span>
    <span v-if="message.ephemeral" class="ephemeral-mark" title="刷新后消失，不进入记忆或关系状态">不留痕</span>
    <button v-if="canExplain" class="whybtn" :class="{ active: whyOpen }" :aria-expanded="whyOpen" :aria-controls="whyPanelId" :title="whySummary" @click="emit('toggle-why')">{{ whySummary }}</button>
    <button v-if="canCopy" class="ttsbtn" :class="{ active: ttsStatus === 'playing', loading: ttsStatus === 'loading', error: ttsStatus === 'error' }" :title="ttsStatus === 'playing' ? '停止朗读' : ttsStatus === 'error' ? '朗读失败，点击重试' : '朗读'" :aria-label="ttsStatus === 'playing' ? '停止朗读' : '朗读这条消息'" @click="toggleSpeech">
      <svg v-if="ttsStatus === 'playing'" width="13" height="13" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><rect x="6" y="6" width="12" height="12" rx="2" /></svg>
      <svg v-else width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5" /><path d="M15.5 8.5a5 5 0 0 1 0 7" /><path d="M18 6a8.5 8.5 0 0 1 0 12" /></svg>
    </button>
    <button v-if="canCopy" class="copybtn" :class="{ ok: copied, fail: copyFailed }" :title="copyFailed ? '复制失败：浏览器未授权剪贴板' : '复制'" :aria-label="copied ? '已复制这条消息' : copyFailed ? '复制失败' : '复制这条消息'" @click="copyText(message.content)">
      <svg v-if="!copied" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2" /><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" /></svg>
      <svg v-else width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" aria-hidden="true"><polyline points="20 6 9 17 4 12" /></svg>
    </button>
    <button v-if="canFeedback" class="fbbtn" :class="{ sent: feedbackSent, fail: feedbackFailed }" :disabled="feedbackSent || feedbackBusy" :title="feedbackSent ? '已记录，可在记忆管理「反馈记录」里查看或删除' : feedbackFailed ? '反馈失败，点击重试' : '这轮回答不好'" :aria-label="feedbackSent ? '已标记这轮回答不好' : '标记这轮回答不好'" @click="markBadReply">
      <svg v-if="!feedbackSent" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10 15v4a3 3 0 0 0-3 3l1.9-5.8" /><path d="M13.9 3H5a2 2 0 0 0-2 2v4a2 2 0 0 0 2 2h2.5l3.4 5.8a2 2 0 0 0 3.7-1l-.9-4.8H19a2 2 0 0 0 2-2.3l-.7-5A2 2 0 0 0 18.3 3z" /></svg>
      <svg v-else width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" aria-hidden="true"><polyline points="20 6 9 17 4 12" /></svg>
    </button>
  </div>
</template>

<style scoped>
.meta {
  display: flex; align-items: center; gap: 8px; padding: 0 4px; opacity: 0; min-height: 16px;
  transition: opacity 180ms var(--ease-out-expo);
}
.meta.pinned { opacity: 1; }
.time { font-size: var(--font-xs); color: var(--text-muted); font-variant-numeric: tabular-nums; }
.ephemeral-mark {
  padding: 1px 6px; border: 1px solid var(--ring-focus); border-radius: var(--radius-full);
  color: var(--text-brand); background-color: var(--brand-soft); font-size: var(--font-xs);
}
.copybtn, .ttsbtn, .fbbtn {
  display: flex; align-items: center; background: none; border: none; color: var(--text-muted);
  cursor: pointer; padding: 1px 4px; border-radius: var(--radius-xs);
  transition: color 150ms var(--ease-out-expo), background-color 150ms var(--ease-out-expo);
}
.copybtn:hover, .ttsbtn:hover, .fbbtn:hover:not(.sent) { color: var(--text-brand); background-color: var(--brand-soft); }
.ttsbtn.active, .copybtn.ok { color: var(--text-brand); background-color: var(--brand-soft); }
.ttsbtn.loading { color: var(--text-brand); animation: dotPulse 0.9s ease-in-out infinite; }
.ttsbtn.error, .copybtn.fail, .fbbtn.fail { color: var(--status-danger); }
.fbbtn.sent { color: var(--text-muted); cursor: default; }
.whybtn {
  border: none; background: none; color: var(--text-muted); cursor: pointer; padding: 1px 5px;
  border-radius: var(--radius-xs); font: inherit; font-size: var(--font-xs); line-height: 1.35;
  max-width: min(360px, 62vw); overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.whybtn:hover, .whybtn.active { color: var(--text-brand); background-color: var(--brand-soft); }
@keyframes dotPulse { 50% { opacity: 0.42; } }
@media (prefers-reduced-motion: reduce) {
  .ttsbtn.loading { animation: none; }
  .meta { transition: none; }
}
</style>
