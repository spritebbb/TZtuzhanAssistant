<script setup lang="ts">
// Phase 3 · Slice 3.5 —— 工具安全审计日志（诊断页的第二块）
// 记录每次工具调用：谁、什么时候、什么参数、用户是允许还是拒绝、结果成功还是失败。
// 只在本页签被激活时挂载 → 打开设置不会顺带拉 200 条审计日志。
import { onMounted, ref } from 'vue'

import { apiFetch } from '../../api'

interface AuditRow {
  ts: string
  tool: string
  args: Record<string, string>
  confirmed: string
  ok: boolean
  elapsed_ms: number
  result: string
  error: string
}

const rows = ref<AuditRow[]>([])
const filter = ref('')
const busy = ref(false)
const loadError = ref('')

async function load(): Promise<void> {
  busy.value = true
  loadError.value = ''
  try {
    const params = new URLSearchParams()
    if (filter.value) params.set('q', filter.value)
    params.set('limit', '200')
    const r = await apiFetch('/api/audit/log?' + params.toString())
    const d = await r.json()
    if (d.ok) rows.value = d.rows || []
  } catch {
    loadError.value = '审计日志加载失败（其余设置不受影响）'
  } finally {
    busy.value = false
  }
}

function fmtTime(ts: string): string {
  return ts ? ts.slice(5, 19) : ''
}

function confirmLabel(confirmed: string): string {
  if (confirmed === 'allow') return '已允许'
  if (confirmed === 'deny') return '已拒绝'
  if (confirmed === 'timeout') return '超时'
  if (confirmed === 'blocked') return '拦截'
  return '自动'
}

onMounted(() => { void load() })
</script>

<template>
  <div>
    <h3 class="settings-group">工具调用审计</h3>
    <p class="settings-hint">
      每次她调用工具都会留痕：参数、你当时允许还是拒绝、结果成败。用于事后核对「她到底动了什么」。
    </p>
    <div class="settings-row">
      <input
        v-model="filter" type="text" aria-label="操作审计筛选"
        placeholder="按工具/结果关键词过滤…" @keyup.enter="load"
      >
      <button type="button" class="settings-btn" :disabled="busy" @click="load">刷新</button>
    </div>
    <p v-if="loadError" class="settings-hint" role="alert">{{ loadError }}</p>
    <p v-if="busy" class="settings-empty">加载中…</p>
    <p v-else-if="rows.length === 0" class="settings-empty">暂无工具调用记录</p>
    <div v-else class="settings-audit-list">
      <div v-for="(row, index) in rows" :key="index" class="settings-audit-row">
        <span class="settings-audit-time">{{ fmtTime(row.ts) }}</span>
        <span class="settings-audit-tool">{{ row.tool }}</span>
        <span class="settings-status">{{ confirmLabel(row.confirmed) }}</span>
        <span class="settings-status" :class="row.ok ? 'is-ok' : 'is-fail'">{{ row.ok ? '成功' : '失败' }}</span>
        <span v-if="row.elapsed_ms" class="settings-audit-time">· {{ row.elapsed_ms }}ms</span>
        <div v-if="Object.keys(row.args || {}).length" class="settings-chip-row">
          <span v-for="(value, key) in row.args" :key="key" class="settings-chip">{{ key }}={{ value }}</span>
        </div>
        <p v-if="row.result || row.error" class="settings-audit-result">{{ row.error || row.result }}</p>
      </div>
    </div>
  </div>
</template>
