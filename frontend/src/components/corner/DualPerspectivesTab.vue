<script setup lang="ts">
// Phase 3 · Slice 3.4 —— 双视角 Tab（同一件事的两种记忆：创建 / AI 草稿 / 编辑 / 删除）
// 只在本 Tab 激活时挂载 → 只发 listDualPerspectives 一个请求；锚点候选等点「新建一页」才拉。
import { onMounted, ref } from 'vue'

import {
  createDualPerspective,
  deleteDualPerspective,
  generateTuzhanDraft,
  listDualAnchorCandidates,
  listDualPerspectives,
  saveDualPerspectiveView,
  type DualAnchorCandidates,
  type DualPerspective,
} from '../../api/dualPerspectives'

const duals = ref<DualPerspective[]>([])
const available = ref(true)
const loading = ref(false)
const error = ref('')
const composing = ref(false)
const busy = ref(false)

const title = ref('')
const anchorType = ref<'free' | 'event' | 'diary' | 'goal' | 'artifact'>('free')
const anchorId = ref<number | ''>('')
const userView = ref('')
const anchorCandidates = ref<DualAnchorCandidates | null>(null)

const saveBusyId = ref<number | null>(null)
const draftBusyId = ref<number | null>(null)
const draftTargetId = ref<number | null>(null)
const confirmDeleteId = ref<number | null>(null)
const tuzhanDrafts = ref<Record<number, string>>({})
const draftOrigin = ref<Record<number, 'llm' | 'user'>>({})

function originLabel(page: DualPerspective) {
  return page.tuzhan_view_origin === 'llm' ? '她想' : '代填'
}

function anchorOptions() {
  const candidates = anchorCandidates.value
  if (!candidates) return []
  if (anchorType.value === 'event') return candidates.events
  if (anchorType.value === 'diary') return candidates.diary
  if (anchorType.value === 'goal') return candidates.goals
  if (anchorType.value === 'artifact') return candidates.artifacts
  return []
}

async function load() {
  loading.value = true
  try {
    duals.value = await listDualPerspectives()
    available.value = true
  } catch {
    // 双视角叙事独立降级：flag 关闭或接口不可用时静默隐藏
    available.value = false
    duals.value = []
  } finally {
    loading.value = false
  }
}

function toggleCompose() {
  composing.value = !composing.value
  if (!composing.value) {
    title.value = ''
    anchorType.value = 'free'
    anchorId.value = ''
    userView.value = ''
    error.value = ''
    return
  }
  if (!anchorCandidates.value) {
    listDualAnchorCandidates()
      .then((candidates) => { anchorCandidates.value = candidates })
      .catch(() => { anchorCandidates.value = { events: [], diary: [], goals: [], artifacts: [] } })
  }
}

async function submitDual() {
  if (busy.value) return
  error.value = ''
  const name = title.value.trim()
  if (!name) {
    error.value = '给这段经历起个名字'
    return
  }
  const payload: Parameters<typeof createDualPerspective>[0] = { title: name, source_type: anchorType.value }
  if (anchorType.value !== 'free') {
    if (!anchorId.value) {
      error.value = '选一段真实经历，或改回自由主题'
      return
    }
    payload.source_id = anchorId.value
  }
  if (userView.value.trim()) payload.user_view = userView.value.trim()
  busy.value = true
  try {
    await createDualPerspective(payload)
    composing.value = false
    title.value = ''
    anchorType.value = 'free'
    anchorId.value = ''
    userView.value = ''
    await load()
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '这一页没有建成，再试一次'
  } finally {
    busy.value = false
  }
}

function toggleTuzhanEditor(page: DualPerspective) {
  if (draftTargetId.value === page.id) {
    draftTargetId.value = null
    return
  }
  draftTargetId.value = page.id
  if (tuzhanDrafts.value[page.id] === undefined) tuzhanDrafts.value[page.id] = page.tuzhan_view
  draftOrigin.value[page.id] = 'user'
}

async function saveTuzhanView(page: DualPerspective, origin: 'llm' | 'user') {
  if (saveBusyId.value !== null) return
  const content = (tuzhanDrafts.value[page.id] ?? page.tuzhan_view).trim()
  if (!content && origin !== 'llm') {
    error.value = '要写点什么才能保存'
    return
  }
  saveBusyId.value = page.id
  error.value = ''
  try {
    await saveDualPerspectiveView(page.id, 'tuzhan', content, origin)
    draftTargetId.value = null
    tuzhanDrafts.value[page.id] = ''
    await load()
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '保存没有成功'
  } finally {
    saveBusyId.value = null
  }
}

async function draftTuzhanView(page: DualPerspective) {
  if (draftBusyId.value !== null) return
  draftBusyId.value = page.id
  error.value = ''
  draftTargetId.value = page.id
  try {
    tuzhanDrafts.value[page.id] = await generateTuzhanDraft(page.id)
    draftOrigin.value[page.id] = 'llm'
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '草稿没有生成'
  } finally {
    draftBusyId.value = null
  }
}

async function removeDual(page: DualPerspective) {
  if (confirmDeleteId.value !== page.id) {
    confirmDeleteId.value = page.id
    return
  }
  confirmDeleteId.value = null
  try {
    await deleteDualPerspective(page.id)
    await load()
  } catch {
    error.value = '删除失败，请稍后再试'
  }
}

onMounted(() => { void load() })
</script>

<template>
  <div class="panel-tab">
    <section v-if="available" class="duals" aria-label="双视角">
      <div class="section-head">
        <h3>双视角 · 同一件事的两种记忆</h3>
        <button class="ghost" @click="toggleCompose()">{{ composing ? '不写了' : '新建一页' }}</button>
      </div>

      <form v-if="composing" class="compose" @submit.prevent="submitDual">
        <input v-model="title" class="line" maxlength="60" placeholder="这段经历叫什么">
        <div class="unlock-picker" role="radiogroup" aria-label="锚点类型">
          <label><input v-model="anchorType" type="radio" value="free">自由主题</label>
          <label><input v-model="anchorType" type="radio" value="event">真实事件</label>
          <label><input v-model="anchorType" type="radio" value="diary">某天的日记</label>
          <label><input v-model="anchorType" type="radio" value="goal">共同目标</label>
          <label><input v-model="anchorType" type="radio" value="artifact">共同产物</label>
        </div>
        <select v-if="anchorType !== 'free'" v-model="anchorId" aria-label="选择经历">
          <option disabled value="">选一段真实经历</option>
          <option v-for="item in anchorOptions()" :key="item.id" :value="item.id">{{ item.label }}</option>
        </select>
        <textarea v-model="userView" rows="2" maxlength="2000" placeholder="你记得的版本（现在写或之后补都可以）" />
        <p v-if="error" class="form-error" role="alert">{{ error }}</p>
        <button class="primary" type="submit" :disabled="busy">留下这一页</button>
      </form>

      <p v-if="loading" class="empty">正在翻双视角…</p>
      <p v-if="!duals.length && !loading" class="empty letters-empty">
        同一件事，你和她记得的可能不一样——这里把两个版本都留着
      </p>
      <article v-for="page in duals" :key="`dual-${page.id}`" class="letter-card dual-card">
        <div class="card-head">
          <span class="type">{{ page.source_type === 'free' ? '自由主题' : (page.source_date || '') }}</span>
          <button class="delete" @click="removeDual(page)">
            {{ confirmDeleteId === page.id ? '确认删除' : '删除' }}
          </button>
        </div>
        <h4>{{ page.title }}</h4>
        <div class="dual-cols">
          <div class="view-block">
            <small>你记得的</small>
            <p>{{ page.user_view || '（还没写）' }}</p>
          </div>
          <div class="view-block">
            <small>她记得的 <span v-if="page.tuzhan_view" class="origin">{{ originLabel(page) }}</span></small>
            <p>{{ page.tuzhan_view || '（她还没说）' }}</p>
          </div>
        </div>
        <div class="dual-actions">
          <button class="ghost" @click="toggleTuzhanEditor(page)">
            {{ draftTargetId === page.id ? '收起' : '写她的版本' }}
          </button>
          <button class="ghost" :disabled="draftBusyId === page.id" @click="draftTuzhanView(page)">
            {{ draftBusyId === page.id ? '她在想…' : '请她想一想' }}
          </button>
        </div>
        <template v-if="draftTargetId === page.id">
          <textarea
            v-model="tuzhanDrafts[page.id]" rows="3" maxlength="2000"
            aria-label="她的版本编辑" @input="draftOrigin[page.id] = 'user'"
          />
          <button
            class="primary" :disabled="saveBusyId === page.id"
            @click="saveTuzhanView(page, draftOrigin[page.id] === 'llm' ? 'llm' : 'user')"
          >保存她的版本</button>
        </template>
      </article>
      <p v-if="error && !composing" class="form-error" role="alert">{{ error }}</p>
    </section>
  </div>
</template>
