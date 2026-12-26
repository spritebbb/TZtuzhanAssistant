<script setup lang="ts">
// Phase 3 · Slice 3.4 —— 观察日志 Tab（可选插件能力面）
// 只在本 Tab 激活时挂载 → 只发 listObservations 一个请求。
// 口径不变：只记真实看到的事，来源可追溯；没有来源的条目会如实标注。
import { onMounted, ref } from 'vue'

import {
  addObservationEntry,
  cancelObservation,
  completeObservation,
  listObservations,
  startObservation,
  type Observation,
} from '../../../api/observations'

const observations = ref<Observation[]>([])
const current = ref<Observation | null>(null)
const title = ref('')
const entry = ref('')
const loading = ref(false)
const busy = ref(false)
const error = ref('')
const notice = ref('')

async function load() {
  loading.value = true
  error.value = ''
  try {
    observations.value = await listObservations()
  } catch {
    error.value = '观察日志加载失败，请稍后再试'
  } finally {
    loading.value = false
  }
}

async function createObservation() {
  const name = title.value.trim()
  if (!name || busy.value) return
  busy.value = true
  error.value = ''
  try {
    const created = await startObservation(name)
    observations.value = [created, ...observations.value]
    title.value = ''
    current.value = created
    notice.value = '这本日志开始了'
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '开始记录失败'
  } finally {
    busy.value = false
  }
}

function openObservation(item: Observation) {
  current.value = item
  entry.value = ''
}

async function addEntry() {
  const item = current.value
  if (!item || !entry.value.trim()) return
  busy.value = true
  try {
    current.value = await addObservationEntry(item.id, entry.value.trim())
    entry.value = ''
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '记录失败'
  } finally {
    busy.value = false
  }
}

async function finishObservation() {
  const item = current.value
  if (!item) return
  busy.value = true
  try {
    current.value = await completeObservation(item.id)
    notice.value = '这本日志收好了'
    observations.value = await listObservations()
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '收尾失败'
  } finally {
    busy.value = false
  }
}

async function dropObservation() {
  const item = current.value
  if (!item) return
  busy.value = true
  try {
    await cancelObservation(item.id)
    current.value = null
    observations.value = await listObservations()
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '放下失败'
  } finally {
    busy.value = false
  }
}

onMounted(() => { void load() })
</script>

<template>
  <div class="panel-tab">
    <p v-if="loading" class="empty">正在翻观察日志…</p>
    <p v-else-if="error && !current" class="empty error" role="alert">{{ error }}</p>

    <section class="shelf-section goal-section writing-section">
      <div class="section-title"><span>OBSERVATION</span><h3>观察日志</h3></div>
      <p class="hint">只记真实看到的事，来源可追溯；没有来源的条目会如实标注</p>
      <div class="goal-create">
        <label><span>日志名</span><input v-model="title" maxlength="60" placeholder="例如：楼下那棵树"></label>
        <div class="goal-create-actions">
          <button class="talk" :disabled="busy || !title.trim()" @click="createObservation">开始记录</button>
        </div>
      </div>

      <div v-if="observations.length" class="activity-list goal-list">
        <button v-for="item in observations" :key="item.id" @click="openObservation(item)">
          <span class="format">LOG</span>
          <span>
            <strong>{{ item.title }}</strong>
            <small>{{ item.status === 'completed' ? '已收好' : item.status === 'cancelled' ? '已放下' : '在记' }}</small>
          </span>
          <em>查看</em>
        </button>
      </div>

      <div v-if="current" class="observation-detail">
        <h4>{{ current.title }}</h4>
        <ul v-if="current.entries && current.entries.length">
          <li v-for="row in current.entries" :key="row.id">
            <small>{{ row.observed_at.slice(0, 10) }} · {{ row.observer === 'user' ? '我' : '她' }}</small>
            <span>{{ row.content }}</span>
            <em v-if="row.source_type">来源 {{ row.source_type }}#{{ row.source_id }}</em>
          </li>
        </ul>
        <p v-else class="hint">还没记下任何观察</p>
        <template v-if="current.status === 'active'">
          <textarea v-model="entry" rows="2" maxlength="400" placeholder="今天观察到什么" />
          <div class="goal-create-actions">
            <button class="plain-action" :disabled="busy || !entry.trim()" @click="addEntry">记一条</button>
            <button class="talk" :disabled="busy" @click="finishObservation">收好这本</button>
            <button class="plain-action" :disabled="busy" @click="dropObservation">放下</button>
          </div>
        </template>
        <pre v-else-if="current.log" class="observation-log">{{ current.log }}</pre>
        <p v-if="error || notice" class="hint small">{{ error || notice }}</p>
      </div>
    </section>
  </div>
</template>
