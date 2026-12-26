<script setup lang="ts">
// Phase 3 · Slice 3.4 —— 不同版本 Tab（关系检查点：捕获 / 对比 / 删除）
// 只在本 Tab 激活时挂载 → 只发 listRelationshipVersions 一个请求；接口不可用时整块隐藏。
import { onMounted, ref } from 'vue'

import {
  captureRelationshipVersion,
  compareRelationshipVersions,
  deleteRelationshipVersion,
  listRelationshipVersions,
  type RelationshipVersion,
  type RelationshipVersionComparison,
} from '../../api/relationshipVersions'

const versions = ref<RelationshipVersion[]>([])
const available = ref(true)
const loading = ref(false)
const label = ref('')
const busy = ref(false)
const error = ref('')
const confirmDeleteId = ref<number | null>(null)

const compareBeforeId = ref<number | ''>('')
const compareAfterId = ref<number | ''>('')
const compareBusy = ref(false)
const compareError = ref('')
const comparison = ref<RelationshipVersionComparison | null>(null)

const STATE_DELTA_LABELS: Record<string, string> = {
  'state.affection': '好感',
  'state.mood': '心情',
  'state.energy': '精力',
  'state.tension': '张力',
}
const COUNT_DELTA_LABELS: Record<string, string> = {
  messages: '消息记录',
  facts_active: '有效事实',
  long_memory: '长期记忆',
  events_active: '真实事件',
  artifacts_real: '真实产物',
  artifacts_fiction: '虚构收藏',
  activities_active: '进行中的活动',
  activities_completed: '完成的活动',
  promises_pending: '待跟进的约定',
  promises_completed: '完成的约定',
  diary: '日记',
  future_letters: '未来信件',
  dual_perspectives: '双视角',
  relationship_snapshots: '纪念页',
}
const CHANGE_KEY_LABELS: Record<string, string> = {
  'state.stage': '关系阶段',
  'state.mood_label': '心情档',
  'state.resting': '休息状态',
  'season.code': '季节',
  'season.label': '季节',
  'behavior.mood_line': '语气基调',
  'behavior.stage_line': '关系分寸',
  'behavior.texture_line': '语言质地',
  'behavior.initiative': '主动性',
  'behavior.rest_line': '休息状态',
  'behavior.season_line': '季节氛围',
}

function deltaLabel(key: string) {
  if (STATE_DELTA_LABELS[key]) return STATE_DELTA_LABELS[key]
  if (key.startsWith('counts.')) return COUNT_DELTA_LABELS[key.slice(7)] || key.slice(7)
  return key
}

// 数值增减固定带符号展示：+3 / -2 / 0
function formatDelta(delta: number) {
  return delta > 0 ? `+${delta}` : `${delta}`
}

function changeLabel(key: string) {
  return CHANGE_KEY_LABELS[key] || key
}

function showText(value: RelationshipVersionComparison['changes'][number]['before']) {
  if (value === null || value === undefined || value === '') return '（空）'
  if (typeof value === 'boolean') return value ? '是' : '否'
  return String(value)
}

function versionLine(version: RelationshipVersion) {
  const state = version.snapshot.state
  return `${version.captured_at.slice(0, 10)} · ${state.stage} · 好感 ${state.affection} · 心情 ${state.mood_label} ${state.mood} · 精力 ${state.energy} · 张力 ${state.tension} · 真实记录 ${version.snapshot.counts.messages} 条`
}

function resetCompare() {
  compareBeforeId.value = ''
  compareAfterId.value = ''
  comparison.value = null
  compareError.value = ''
}

async function load() {
  loading.value = true
  try {
    versions.value = await listRelationshipVersions()
    available.value = true
  } catch {
    // flag 关闭或旧后端：静默隐藏，不影响其他区块
    available.value = false
    versions.value = []
  } finally {
    loading.value = false
  }
}

async function capture() {
  if (busy.value) return
  error.value = ''
  const name = label.value.trim()
  if (!name) {
    error.value = '先给这个版本起个名字'
    return
  }
  busy.value = true
  try {
    await captureRelationshipVersion(name)
    label.value = ''
    resetCompare()
    await load()
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '版本没有留下，再试一次'
  } finally {
    busy.value = false
  }
}

async function removeVersion(version: RelationshipVersion) {
  if (confirmDeleteId.value !== version.id) {
    confirmDeleteId.value = version.id
    return
  }
  confirmDeleteId.value = null
  try {
    await deleteRelationshipVersion(version.id)
    resetCompare()
    await load()
  } catch {
    error.value = '删除失败，请稍后再试'
  }
}

async function runCompare() {
  if (compareBusy.value) return
  compareError.value = ''
  if (!compareBeforeId.value || !compareAfterId.value) {
    compareError.value = '先选好要比较的两个版本'
    return
  }
  // 同一个版本没有可比较的东西，前端直接拦下，不发请求
  if (compareBeforeId.value === compareAfterId.value) {
    compareError.value = '要选两个不同的版本才能比较'
    return
  }
  compareBusy.value = true
  try {
    comparison.value = await compareRelationshipVersions(
      Number(compareBeforeId.value),
      Number(compareAfterId.value),
    )
  } catch (exc) {
    compareError.value = exc instanceof Error ? exc.message : '比较没有成功'
  } finally {
    compareBusy.value = false
  }
}

onMounted(() => { void load() })
</script>

<template>
  <div class="panel-tab">
    <section v-if="available" class="versions" aria-label="不同版本的我们">
      <div class="section-head"><h3>不同版本的我们</h3></div>
      <p class="fiction-note">
        在重要时刻亲手留一页「当时的我们」。检查点留下后不能修改，只能删除；这里只存当时的数字与语气，不存聊天原文。
      </p>
      <div class="compose">
        <input
          v-model="label" class="line" maxlength="60"
          placeholder="给这个版本起个名字，比如「升级前」" @keyup.enter="capture"
        >
        <p v-if="error" class="form-error" role="alert">{{ error }}</p>
        <button class="primary" :disabled="busy" @click="capture">留下这个版本</button>
      </div>
      <p v-if="loading" class="empty">正在翻版本记录…</p>
      <article v-for="version in versions" :key="`rv-${version.id}`" class="page-card version-card">
        <div class="card-head">
          <span class="type">{{ version.label }}</span>
          <button class="delete" @click="removeVersion(version)">
            {{ confirmDeleteId === version.id ? '确认删除' : '删除' }}
          </button>
        </div>
        <p class="counts">{{ versionLine(version) }}</p>
      </article>
      <div v-if="versions.length >= 2" class="compose compare">
        <div class="compare-picks">
          <select v-model="compareBeforeId" aria-label="较早版本">
            <option disabled value="">选较早的版本</option>
            <option v-for="version in versions" :key="`cb-${version.id}`" :value="version.id">
              {{ version.label }}（{{ version.captured_at.slice(0, 10) }}）
            </option>
          </select>
          <span class="compare-arrow">→</span>
          <select v-model="compareAfterId" aria-label="较晚版本">
            <option disabled value="">选较晚的版本</option>
            <option v-for="version in versions" :key="`ca-${version.id}`" :value="version.id">
              {{ version.label }}（{{ version.captured_at.slice(0, 10) }}）
            </option>
          </select>
        </div>
        <p v-if="compareError" class="form-error" role="alert">{{ compareError }}</p>
        <button
          class="primary"
          :disabled="compareBusy || !compareBeforeId || !compareAfterId || compareBeforeId === compareAfterId"
          @click="runCompare"
        >比较这两个版本</button>
      </div>
      <article v-if="comparison" class="page-card compare-result">
        <p class="fiction-note">这里只列变化，不判断变好或变坏。</p>
        <div v-for="(delta, key) in comparison.numeric_deltas" :key="`delta-${key}`" class="delta-line">
          {{ deltaLabel(String(key)) }}：<span class="delta-value">{{ formatDelta(delta) }}</span>
        </div>
        <div v-for="change in comparison.changes" :key="`change-${change.key}`" class="delta-line">
          <details v-if="change.key.startsWith('behavior.')">
            <summary>{{ changeLabel(change.key) }} 变了</summary>
            <span class="behavior-diff">{{ showText(change.before) }} → {{ showText(change.after) }}</span>
          </details>
          <template v-else>{{ changeLabel(change.key) }}：{{ showText(change.before) }} → {{ showText(change.after) }}</template>
        </div>
      </article>
    </section>
  </div>
</template>
