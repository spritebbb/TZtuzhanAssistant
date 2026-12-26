<script setup lang="ts">
// Phase 3 · Slice 3.4 —— 她记住的事实（事实检索 / 改写 / 固定 / 呈现策略 / 冲突消解 / 忘掉）
// 只在本 Tab 激活时挂载 → 只发 getFacts 一个请求。
import { onMounted, ref } from 'vue'

import ConfirmDialog from '../ConfirmDialog.vue'
import {
  deleteFact,
  getFacts,
  resolveFactConflict,
  updateFact,
  updateFactPinned,
  updateFactSurfacePolicy,
  type FactItem,
} from '../../api/memory'
import { useConfirmAction } from '../../composables/useConfirmAction'

const props = defineProps<{ personaName?: string }>()

const facts = ref<FactItem[]>([])
const loading = ref(false)
const error = ref('')
const editingId = ref<number | null>(null)
const editingText = ref('')
const busyId = ref<number | null>(null)
const { confirmShow, confirmTitle, confirmBody, ask, settle } = useConfirmAction()

async function load() {
  loading.value = true
  error.value = ''
  try {
    facts.value = await getFacts()
  } catch {
    error.value = '记忆加载失败，请稍后再试'
  } finally {
    loading.value = false
  }
}

function sourceLabel(fact: FactItem) {
  if (fact.source_type === 'user_correction' || fact.verified_at) return '你已确认'
  if (fact.source_type === 'conversation_inference') return '对话提炼'
  return '历史记忆'
}

function startEdit(fact: FactItem) {
  editingId.value = fact.id
  editingText.value = fact.content
}

async function saveEdit(id: number) {
  const content = editingText.value.trim()
  if (!content) return
  busyId.value = id
  try {
    await updateFact(id, content)
    const target = facts.value.find((item) => item.id === id)
    if (target) {
      target.content = content
      target.source_type = 'user_correction'
      target.confidence = 1
      target.verified_at = new Date().toISOString()
    }
    editingId.value = null
  } catch {
    error.value = '改写失败，稍后再试'
  } finally {
    busyId.value = null
  }
}

async function remove(id: number) {
  if (!(await ask(`确定让${props.personaName || '助手'}忘掉这条？`, '删了就真的想不起来了。'))) return
  busyId.value = id
  try {
    await deleteFact(id)
    facts.value = facts.value.filter((item) => item.id !== id)
  } catch {
    error.value = '删除失败，稍后再试'
  } finally {
    busyId.value = null
  }
}

async function toggleProactive(fact: FactItem) {
  const previous = fact.surface_policy
  const next = previous === 'do_not_proactively_surface' ? 'normal' : 'do_not_proactively_surface'
  fact.surface_policy = next
  busyId.value = fact.id
  try {
    await updateFactSurfacePolicy(fact.id, next)
  } catch {
    fact.surface_policy = previous
    error.value = '呈现设置失败，稍后再试'
  } finally {
    busyId.value = null
  }
}

async function togglePinned(fact: FactItem) {
  const previous = fact.pinned
  const next = previous ? 0 : 1
  fact.pinned = next
  busyId.value = fact.id
  try {
    await updateFactPinned(fact.id, Boolean(next))
  } catch {
    fact.pinned = previous
    error.value = '固定设置失败，稍后再试'
  } finally {
    busyId.value = null
  }
}

async function resolveConflict(fact: FactItem, action: 'accept_new' | 'keep_existing') {
  busyId.value = fact.id
  error.value = ''
  try {
    await resolveFactConflict(fact.id, action)
    await load()
  } catch {
    error.value = '确认失败，稍后再试'
  } finally {
    busyId.value = null
  }
}

onMounted(() => { void load() })
</script>

<template>
  <div class="panel-tab">
    <div class="entries">
      <p v-if="loading" class="empty">正在翻看{{ props.personaName || '助手' }}的记忆…</p>
      <p v-else-if="error" class="empty" role="alert">{{ error }}</p>
      <template v-else>
        <article v-for="fact in facts" :key="fact.id" :class="{ conflict: fact.status === 'pending_confirmation' }">
          <template v-if="fact.status === 'pending_confirmation'">
            <span class="conflict-badge">等你确认</span>
            <p class="conflict-title">{{ props.personaName || '助手' }}发现两条记忆可能冲突</p>
            <div class="fact-choice old">
              <small>原来记得</small>
              <p>{{ fact.conflicting_content || '原记忆已不存在' }}</p>
            </div>
            <div class="fact-choice new">
              <small>这次听到</small>
              <p>{{ fact.content }}</p>
            </div>
            <div class="conflict-actions">
              <button :disabled="busyId === fact.id" @click="resolveConflict(fact, 'keep_existing')">保留原记忆</button>
              <button class="primary" :disabled="busyId === fact.id" @click="resolveConflict(fact, 'accept_new')">采用新记忆</button>
            </div>
          </template>
          <template v-if="editingId === fact.id">
            <textarea v-model="editingText" rows="2" maxlength="100" />
            <div class="actions">
              <button class="primary" :disabled="busyId === fact.id" @click="saveEdit(fact.id)">保存</button>
              <button @click="editingId = null">取消</button>
            </div>
          </template>
          <template v-else-if="fact.status === 'active'">
            <p>{{ fact.content }}</p>
            <div class="provenance">
              <span>{{ sourceLabel(fact) }}</span>
              <span>置信度 {{ Math.round(fact.confidence * 100) }}%</span>
              <time>{{ fact.verified_at ? `确认于 ${fact.verified_at.slice(0, 10)}` : fact.ts.slice(0, 10) }}</time>
              <span v-if="fact.pinned">长期保留</span>
              <span v-else-if="fact.expires_at">预计保留至 {{ fact.expires_at.slice(0, 10) }}</span>
            </div>
            <div class="meta">
              <span class="fact-toggles">
                <label class="pin-toggle" title="固定后不会随时间自动淡忘">
                  <input
                    type="checkbox" :checked="Boolean(fact.pinned)" :disabled="busyId === fact.id"
                    @change="togglePinned(fact)"
                  >
                  长期保留
                </label>
                <label class="surface-toggle">
                  <input
                    type="checkbox" :checked="fact.surface_policy === 'do_not_proactively_surface'"
                    :disabled="busyId === fact.id" @change="toggleProactive(fact)"
                  >
                  不主动提起
                </label>
              </span>
              <span class="actions">
                <button :disabled="busyId === fact.id" @click="startEdit(fact)">改写</button>
                <button class="danger" :disabled="busyId === fact.id" @click="remove(fact.id)">忘掉</button>
              </span>
            </div>
          </template>
        </article>
        <p v-if="!facts.length" class="empty">她还没记住什么。多聊聊，她会慢慢记下关于你的事</p>
      </template>
    </div>

    <ConfirmDialog
      :show="confirmShow" :title="confirmTitle" :body="confirmBody" danger
      @confirm="settle(true)" @cancel="settle(false)"
    />
  </div>
</template>
