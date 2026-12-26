<script setup lang="ts">
// Phase 3 · Slice 3.5 —— 诊断分类面板
// 三块：① 功能开关（Feature Flags，改动即时落盘并显示「已保存并立即生效」）；
// ② 工具安全审计日志（DiagnosticsAuditLog 子组件）；③ 本地诊断遥测清理。
// 开关与审计日志都只在本页签被激活时请求——旧实现打开设置就全量并发，这里不再这样。
import { computed, onMounted, ref } from 'vue'

import ConfirmDialog from '../ConfirmDialog.vue'
import DiagnosticsAuditLog from './DiagnosticsAuditLog.vue'
import { apiFetch } from '../../api'
import { useConfirmAction } from '../../composables/useConfirmAction'

interface FlagInfo { key: string; label: string }

const flags = ref<Record<string, boolean>>({})
const flagLabels = ref<Record<string, string>>({})
const flagBusy = ref('')
const flagMsg = ref('')
const telemetryClearBusy = ref(false)
const loadError = ref('')
const { confirmShow, confirmTitle, confirmBody, ask, settle } = useConfirmAction()

// 固定顺序：与用户心智一致，未知开关排在后面（按后端返回顺序）
const flagOrder: string[] = ['output_hygiene_enabled', 'context_registry_enabled', 'profile_enabled']
const flagList = computed<FlagInfo[]>(() =>
  Object.keys(flags.value)
    .sort((a, b) => {
      const ia = flagOrder.indexOf(a)
      const ib = flagOrder.indexOf(b)
      return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib)
    })
    .map(key => ({ key, label: flagLabels.value[key] || key })),
)

async function loadFlags(): Promise<void> {
  try {
    const r = await apiFetch('/api/flags')
    const d = await r.json()
    if (d.ok) {
      flags.value = d.flags || {}
      flagLabels.value = d.labels || {}
      loadError.value = ''
    }
  } catch {
    loadError.value = '功能开关读取失败：显示的是默认值'
  }
}

async function toggleFlag(key: string): Promise<void> {
  const previous = flags.value[key]
  flags.value[key] = !previous
  flagBusy.value = key
  flagMsg.value = ''
  try {
    const r = await apiFetch('/api/flags', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: key, value: flags.value[key] }),
    })
    const d = await r.json()
    if (!r.ok || !d.ok) throw new Error(d.error || '操作失败')
    flags.value[key] = d.value
    flagMsg.value = '✓ 已保存并立即生效'
    setTimeout(() => { flagMsg.value = '' }, 2000)
  } catch (e: unknown) {
    flags.value[key] = previous
    flagMsg.value = '✗ ' + ((e as Error).message || e)
  } finally {
    flagBusy.value = ''
  }
}

async function clearTelemetry(): Promise<void> {
  if (!(await ask('清除当前人格的本地诊断统计？', '只清本机的统计数字，不动记忆与对话。'))) return
  telemetryClearBusy.value = true
  flagMsg.value = ''
  try {
    const r = await apiFetch('/api/telemetry', { method: 'DELETE' })
    const d = await r.json()
    if (!r.ok || !d.ok) throw new Error(d.error || '清理失败')
    flagMsg.value = `✓ 已清除 ${d.removed || 0} 条本地诊断记录`
  } catch (e: unknown) {
    flagMsg.value = '✗ ' + ((e as Error).message || e)
  } finally {
    telemetryClearBusy.value = false
  }
}

onMounted(() => { void loadFlags() })
</script>

<template>
  <div class="settings-pane">
    <h3 class="settings-group">功能开关</h3>
    <p class="settings-hint">改动立即生效并落盘，无需点「保存」。</p>
    <p v-if="loadError" class="settings-hint" role="alert">{{ loadError }}</p>
    <div v-for="flag in flagList" :key="flag.key" class="settings-row is-wide">
      <label :title="flag.key">{{ flag.label }}</label>
      <input
        type="checkbox" :aria-label="flag.label" :checked="flags[flag.key]"
        :disabled="flagBusy === flag.key" @change="toggleFlag(flag.key)"
      >
    </div>

    <h3 class="settings-group">本地诊断数据</h3>
    <div class="settings-row is-wide">
      <label>诊断统计只保存在本机，可随时删除</label>
      <button type="button" class="settings-btn" :disabled="telemetryClearBusy" @click="clearTelemetry">
        {{ telemetryClearBusy ? '清理中…' : '清除统计' }}
      </button>
    </div>
    <p v-if="flagMsg" class="settings-msg" :class="{ 'is-error': flagMsg.startsWith('✗') }"
      :role="flagMsg.startsWith('✗') ? 'alert' : 'status'">{{ flagMsg }}</p>

    <DiagnosticsAuditLog />

    <ConfirmDialog
      :show="confirmShow" :title="confirmTitle" :body="confirmBody"
      @confirm="settle(true)" @cancel="settle(false)"
    />
  </div>
</template>
