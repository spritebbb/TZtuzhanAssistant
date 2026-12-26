<script setup lang="ts">
// Phase 3 · Slice 3.3 —— 单条气泡（668 行 → 只管「长什么样」）
// 视觉口径：她的气泡 = 丝绒微透底 + 1px 内高光描边 + 按分组位置的左侧撞色边条；
// 用户气泡 = 纯色撞色。「不挂逐条 backdrop-filter」是硬性能约定（glass.css 模块头）。
// 委托：操作条 → MessageActions；「为什么这么回」溯源区与活动草稿卡 → MessageExplainDrawer。
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'

import { resolveImageSrc } from '../utils/images'
import { renderMarkdown } from '../utils/markdown'
import type { Message } from '../api/sessions'
import type { GroupPos } from '../composables/useChatSession'
import MessageActions from './chat/MessageActions.vue'
import MessageExplainDrawer from './chat/MessageExplainDrawer.vue'

// 会话头像使用本地静态资源，避免每条消息都重复请求角色接口。
const assistantAvatar = `${import.meta.env.BASE_URL}avatars/tuzhan-avatar-v1.png`
const userAvatar = `${import.meta.env.BASE_URL}avatars/user-avatar-v1.png`

const props = withDefaults(defineProps<{
  message: Message
  isStreamingLast: boolean
  searchQuery?: string
  isMatch?: boolean
  isActiveMatch?: boolean
  toolStatus?: string
  /** 溯源面板 id 的稳定前缀（列表按 ts+序号生成，保证 aria-controls 唯一） */
  panelKey: string
  personaName?: string
  /** 同轮拆行组内的位置：single/lead 露角色名与 3.5px 边条，middle/tail 用 2px 弱边条 */
  groupPos?: GroupPos
}>(), { groupPos: 'single' })

const whyOpen = ref(false)
// 增强灯箱：预览 + 下载原图（Esc 关闭，关闭后焦点还给触发按钮）
const lightboxSrc = ref('')
const lightboxClose = ref<HTMLButtonElement | null>(null)
let lightboxTrigger: HTMLElement | null = null

function openLightbox(src: string): void {
  lightboxTrigger = document.activeElement instanceof HTMLElement ? document.activeElement : null
  lightboxSrc.value = src
  void nextTick(() => lightboxClose.value?.focus())
}
function closeLightbox(): void {
  lightboxSrc.value = ''
  void nextTick(() => lightboxTrigger?.focus())
}
function onKeydown(e: KeyboardEvent): void {
  if (e.key === 'Escape' && lightboxSrc.value) closeLightbox()
}
onMounted(() => document.addEventListener('keydown', onKeydown))
onBeforeUnmount(() => document.removeEventListener('keydown', onKeydown))

// 气泡 markdown 始终渲染 message.content（带 XSS 防护）；搜索高亮只由父组件传入的
// isMatch/isActiveMatch 驱动样式（不往已渲染 HTML 里注入 <mark>，避免破坏结构）。
const renderedContent = computed(() => (props.message.content ? renderMarkdown(props.message.content) : ''))
const isBot = computed(() => props.message.role === 'bot')
const showName = computed(() => isBot.value && (props.groupPos === 'single' || props.groupPos === 'lead'))
const showStreamCursor = computed(() => isBot.value && !props.message.content && props.isStreamingLast)
const imgSrc = computed(() => (props.message.image ? resolveImageSrc(props.message.image) : ''))
const whyPanelId = computed(() => `why-${props.panelKey.replace(/[^A-Za-z0-9_-]/g, '-')}`)
const whySummary = computed(() => {
  const explanation = props.message.explanation
  if (!explanation) return '原因与来源'
  const details = [explanation.state.stage, explanation.state.mood_label]
  if (explanation.memories.length) details.push(`参考 ${explanation.memories.length} 条记忆`)
  else if (explanation.behavior.length) details.push('结合当时语境')
  return `原因与来源 · ${details.slice(0, 3).join(' · ')}`
})
</script>

<template>
  <div class="msg" :class="[message.role, `gp-${groupPos}`, { 'match-hit': isMatch && !isActiveMatch, 'match-active': isActiveMatch }]">
    <div class="avatar" :class="message.role === 'user' ? 'user-avatar' : 'bot-avatar'">
      <img :src="message.role === 'user' ? userAvatar : assistantAvatar" :alt="message.role === 'user' ? '你的头像' : (personaName || '助手') + '头像'" />
    </div>
    <div class="col">
      <div v-if="showName" class="who">{{ personaName || '助手' }}</div>
      <div class="bubble" :class="message.role">
        <div v-if="message.content" class="md" v-html="renderedContent"></div>
        <div v-else-if="showStreamCursor" class="cursor-wrap">
          <span class="tendril-cursor" aria-hidden="true"><svg width="32" height="16" viewBox="0 0 60 30"><path d="M5 15 Q 15 5, 25 15 T 45 15 T 55 10" fill="none" stroke="var(--accent)" stroke-width="2.5" stroke-linecap="round" class="tendril-draw" /></svg></span>
          <span v-if="toolStatus" class="tool-status">{{ toolStatus }}</span>
        </div>
      </div>
      <button v-if="message.image" class="image-preview" :aria-label="`预览图片：${message.content ? message.content.slice(0, 40) : '图片'}`" @click="openLightbox(imgSrc)">
        <img class="mdimg" :src="imgSrc" :alt="message.content ? message.content.slice(0, 40) : '图片'" />
      </button>
      <MessageActions
        :message="message"
        :is-streaming-last="isStreamingLast"
        :why-open="whyOpen"
        :why-summary="whySummary"
        :why-panel-id="whyPanelId"
        :pinned="whyOpen"
        @toggle-why="whyOpen = !whyOpen"
      />
      <MessageExplainDrawer :message="message" :open="whyOpen" :panel-id="whyPanelId" />
    </div>
    <Teleport to="body">
      <div v-if="lightboxSrc" class="lb-mask" @click="closeLightbox">
        <div class="lb-box" role="dialog" aria-modal="true" aria-label="图片预览" @click.stop>
          <img :src="lightboxSrc" :alt="message.content ? message.content.slice(0, 40) : '图片'" class="lb-img" />
          <div class="lb-bar">
            <a class="lb-dl" :href="lightboxSrc" target="_blank" rel="noopener" download>下载原图</a>
            <button ref="lightboxClose" class="lb-x" aria-label="关闭图片预览" @click="closeLightbox">✕</button>
          </div>
        </div>
      </div>
    </Teleport>
  </div>
</template>

<style scoped>
.msg {
  display: flex; gap: 10px; max-width: min(780px, 78%); min-width: 0;
  animation: bubbleIn 200ms var(--ease-out-expo) both; border-radius: var(--radius-lg);
  transition: background-color 180ms var(--ease-out-expo);
}
.msg.user { flex-direction: row-reverse; }
.msg.match-hit { background-color: var(--brand-soft); }
.msg.match-active { background-color: var(--surface-active); box-shadow: inset 0 0 0 2px var(--border-strong); }
.avatar {
  width: 36px; height: 36px; border-radius: var(--radius-full); flex-shrink: 0; overflow: hidden;
  position: relative; isolation: isolate; box-shadow: inset 0 1px 0 var(--glass-inner-highlight);
}
.avatar img { display: block; width: 100%; height: 100%; object-fit: cover; object-position: center 24%; }
.msg.user .avatar { background-color: var(--brand-solid-active); border: 1px solid var(--border-strong); }
.msg.bot .avatar { background-color: var(--surface-elevated); border: 1px solid var(--border-glass); }
.col { display: flex; flex-direction: column; gap: 4px; min-width: 0; }
.who { font-size: var(--font-xs); color: var(--text-muted); padding-left: 2px; }
.bubble {
  padding: 11px 15px; line-height: 1.65; font-size: var(--font-md); white-space: pre-wrap;
  word-break: break-word; user-select: text; transition: box-shadow 180ms var(--ease-out-expo);
  --stripe-w: 3.5px; --stripe-c: var(--bubble-bot-stripe);
}
/* 她的气泡：丝绒微透底 + 1px 内高光描边 + 左侧撞色边条（不挂逐条 backdrop-filter） */
.bubble.bot {
  background-color: var(--bubble-bot-bg); color: var(--bubble-bot-text);
  border: 1px solid var(--border-subtle); border-left: var(--stripe-w) solid var(--stripe-c);
  border-radius: var(--radius-lg) var(--radius-lg) var(--radius-lg) var(--radius-xs);
  box-shadow: inset 0 1px 0 var(--glass-inner-highlight), var(--shadow-glass-sm);
}
.msg.gp-middle .bubble.bot, .msg.gp-tail .bubble.bot { --stripe-w: 2px; --stripe-c: var(--bubble-bot-stripe-muted); }
/* 用户气泡：纯色撞色 + 反向圆角 */
.bubble.user {
  background-image: var(--bubble-user-bg); color: var(--bubble-user-text);
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-lg) var(--radius-lg) var(--radius-xs) var(--radius-lg);
  box-shadow: var(--shadow-glass-sm), inset 0 1px 0 var(--glass-inner-highlight);
}
.cursor-wrap { display: flex; align-items: center; min-height: 26px; gap: 8px; }
.tool-status { font-size: var(--font-sm); color: var(--text-muted); display: inline-flex; align-items: center; gap: 6px; }
.tool-status::before {
  content: ''; width: 7px; height: 7px; border-radius: var(--radius-full);
  background-color: var(--accent); animation: dotPulse 1.1s ease-in-out infinite;
}
.tendril-draw { stroke-dasharray: 80; animation: tendrilDraw 1.5s ease-in-out infinite; }
/* 操作条是子组件根节点，这条 hover 规则由气泡（父）负责：不碰她就不露按钮 */
.msg:hover .meta { opacity: 1; }
.image-preview { display: block; max-width: 100%; padding: 0; border: 0; background: transparent; cursor: zoom-in; }
.mdimg {
  max-width: 340px; margin-top: 4px; display: block; cursor: zoom-in; border-radius: var(--radius-md);
  box-shadow: var(--shadow-glass-md); transition: transform 200ms var(--ease-out-expo);
}
.image-preview:hover .mdimg { transform: scale(1.01); }
.lb-mask {
  position: fixed; inset: 0; z-index: var(--z-overlay); display: flex;
  align-items: center; justify-content: center;
  background-color: color-mix(in srgb, var(--wallpaper-scrim-color) 92%, transparent);
}
.lb-box { max-width: 92vw; max-height: 90vh; display: flex; flex-direction: column; gap: 10px; }
.lb-img { max-width: 92vw; max-height: 84vh; border-radius: var(--radius-md); box-shadow: var(--shadow-glass-lg); object-fit: contain; }
.lb-bar { display: flex; align-items: center; justify-content: flex-end; gap: 8px; }
.lb-dl {
  font-size: var(--font-sm); color: var(--text-brand); background-color: var(--brand-soft);
  border: 1px solid var(--border-glass); border-radius: var(--radius-sm);
  padding: 5px 14px; text-decoration: none;
}
.lb-dl:hover { background-color: var(--brand-solid); color: var(--text-on-brand); }
.lb-x {
  width: 32px; height: 32px; border: none; background-color: var(--status-danger-soft);
  color: var(--status-danger); border-radius: var(--radius-sm); cursor: pointer; font-size: var(--font-sm);
}
@keyframes bubbleIn { from { opacity: 0; transform: translateY(4px); } to { opacity: 1; transform: none; } }
@keyframes dotPulse { 50% { opacity: 0.42; } }
@keyframes tendrilDraw { 0% { stroke-dashoffset: 80; } 50%, 100% { stroke-dashoffset: 0; } }
@media (prefers-reduced-motion: reduce) {
  .msg, .tool-status::before, .tendril-draw { animation: none; }
  .mdimg { transition: none; }
}
</style>
