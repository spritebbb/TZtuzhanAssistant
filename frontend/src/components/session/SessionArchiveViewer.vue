<script setup lang="ts">
// Phase 3 · Slice 3.6 —— 归档详情浮层：纪念册导出 + 图片渲染 + Escape 关闭与焦点归还
import { nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { getApiUrl } from '../../api'
import { resolveImageSrc } from '../../utils/images'
import type { ArchiveInfo, Message } from '../../api/sessions'

const props = defineProps<{
  viewing: ArchiveInfo | null
  messages: Message[]
  personaName?: string
}>()

const emit = defineEmits<{ (e: 'close'): void }>()

const closeBtn = ref<HTMLButtonElement | null>(null)
let trigger: HTMLElement | null = null

// 打开时记住触发元素并把焦点移进浮层，关闭后归还（键盘用户不丢位置）
watch(
  () => props.viewing,
  async (next, prev) => {
    if (!next || prev) return
    trigger = document.activeElement instanceof HTMLElement ? document.activeElement : null
    await nextTick()
    closeBtn.value?.focus()
  },
  { immediate: true },
)

function fmtTime(ts: number): string {
  const d = new Date(ts * 1000)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

function close() {
  emit('close')
  void nextTick(() => trigger?.focus())
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && props.viewing) close()
}

onMounted(() => document.addEventListener('keydown', onKeydown))
onUnmounted(() => document.removeEventListener('keydown', onKeydown))
</script>

<template>
  <div v-if="viewing" class="viewer-mask" @click.self="close">
    <div class="viewer glass" role="dialog" aria-modal="true" :aria-label="`归档对话：${viewing.title}`">
      <div class="viewer-head">
        <span class="viewer-title">{{ viewing.title }}</span>
        <span class="viewer-time">{{ fmtTime(viewing.created_at) }}</span>
        <!-- P1-10/P2-20：绝对地址 + query token（<a> 导航不带 Authorization；Electron 内链 _blank 由主进程转下载） -->
        <a class="viewer-export" :href="getApiUrl(`/api/keepsake/${viewing.id}`, true)" target="_blank" rel="noopener" title="导出纪念册（可打印为 PDF）">纪念册</a>
        <button ref="closeBtn" class="viewer-close" aria-label="关闭归档对话" @click="close">✕</button>
      </div>
      <div class="viewer-body">
        <div v-if="!messages.length" class="viewer-empty">（无内容）</div>
        <div v-for="(m, i) in messages" :key="i" class="vmsg" :class="m.role">
          <div class="vwho">{{ m.role === 'user' ? '你' : (personaName || '助手') }}</div>
          <div class="vcontent">{{ m.content || '（图片）' }}</div>
          <img v-if="m.image" class="vimg" :src="resolveImageSrc(m.image)" :alt="m.content || '图片'" />
        </div>
      </div>
    </div>
  </div>
</template>
