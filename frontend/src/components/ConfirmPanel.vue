<script setup lang="ts">
import { nextTick, ref, watch, onBeforeUnmount } from 'vue'
import { apiFetch } from '../api'

const props = defineProps<{
  pending: PendingRequest[]
}>()

const emit = defineEmits<{
  (e: 'resolve', requestId: string, allow: boolean, remember: boolean): void
}>()

export interface PendingRequest {
  request_id: string
  tool: string
  args: Record<string, string>
  danger: string
  message: string
  timeout: number
}

const responding = ref<Set<string>>(new Set())
const remain = ref<Record<string, number>>({})
const timers = new Map<string, ReturnType<typeof setInterval>>()

// 高危操作不提供「限时免确认」选项（§24.3-3：high/critical 永不豁免）
const GRACE_MINUTES = 30
function graceable(danger: string): boolean {
  return danger !== 'high' && danger !== 'critical'
}

async function respond(requestId: string, allow: boolean, graceMinutes = 0) {
  responding.value.add(requestId)
  try {
    const body: Record<string, string> = { request_id: requestId, allow: String(allow) }
    if (allow && graceMinutes > 0) body.grace_minutes = String(graceMinutes)
    const r = await apiFetch('/api/confirm', {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams(body).toString(),
    })
    const data = await r.json()
    if (data.ok) {
      emit('resolve', requestId, allow, graceMinutes > 0)
    }
  } catch {
    emit('resolve', requestId, false, false)
  } finally {
    responding.value.delete(requestId)
  }
}

watch(() => props.pending.map(p => p.request_id), (ids) => {
  for (const [rid, timer] of timers) {
    if (!ids.includes(rid)) {
      clearInterval(timer)
      timers.delete(rid)
    }
  }
  for (const p of props.pending) {
    if (timers.has(p.request_id)) continue
    remain.value[p.request_id] = p.timeout || 60
    timers.set(p.request_id, setInterval(() => {
      const cur = (remain.value[p.request_id] ?? 1) - 1
      if (cur <= 0) {
        clearInterval(timers.get(p.request_id))
        timers.delete(p.request_id)
        delete remain.value[p.request_id]
        emit('resolve', p.request_id, false, false)
      } else {
        remain.value[p.request_id] = cur
      }
    }, 1000))
  }
  if (ids.length) {
    void nextTick(() => Array.from(document.querySelectorAll<HTMLButtonElement>('.confirm-panel .reject')).at(-1)?.focus())
  }
}, { immediate: true })

onBeforeUnmount(() => {
  for (const timer of timers.values()) clearInterval(timer)
  timers.clear()
})

function dangerColor(d: string): string {
  if (d === 'high' || d === 'critical') return 'var(--status-danger)'
  if (d === 'normal') return 'var(--accent)'
  return 'var(--brand-solid)'
}

function dangerLabel(d: string): string {
  if (d === 'critical') return '⚠️ 危险'
  if (d === 'high') return '⚠️ 高风险'
  if (d === 'normal') return '⚡ 常规'
  return 'ℹ️ 信息'
}
</script>

<template>
  <div v-if="props.pending.length > 0" class="confirm-overlay confirm-stack">
    <div class="confirm-panel glass" v-for="pr in props.pending" :key="pr.request_id" role="alertdialog" aria-modal="false" :aria-label="`确认 ${pr.tool} 操作`">
      <div class="confirm-header">
        <span class="danger-badge" :style="{ background: dangerColor(pr.danger) }">{{ dangerLabel(pr.danger) }}</span>
        <span class="confirm-tool"><code>{{ pr.tool }}</code></span>
        <span class="confirm-countdown" aria-live="polite" v-if="remain[pr.request_id] !== undefined">⏳ {{ remain[pr.request_id] }}s 后自动拒绝</span>
      </div>
      <div class="confirm-msg">{{ pr.message }}</div>
      <div class="confirm-args" v-if="Object.keys(pr.args).length > 0">
        <div class="arg-row" v-for="(v, k) in pr.args" :key="k">
          <span class="arg-key">{{ k }}:</span>
          <span class="arg-val">{{ v }}</span>
        </div>
      </div>
      <div class="confirm-actions">
        <button
          class="cf-btn reject"
          :disabled="responding.has(pr.request_id)"
          @click="respond(pr.request_id, false)"
        >拒绝</button>
        <button
          class="cf-btn allow"
          :disabled="responding.has(pr.request_id)"
          @click="respond(pr.request_id, true)"
        >允许</button>
        <button
          v-if="graceable(pr.danger)"
          class="cf-btn grace"
          :disabled="responding.has(pr.request_id)"
          :title="`本会话内 ${pr.tool} 接下来 ${GRACE_MINUTES} 分钟不再询问（可在设置撤销）`"
          @click="respond(pr.request_id, true, GRACE_MINUTES)"
        >允许并 {{ GRACE_MINUTES }} 分钟免问</button>
      </div>
    </div>
  </div>
</template>

