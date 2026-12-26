<script setup lang="ts">
// Phase 3 · Slice 3.4 —— 共同产物 Tab（一起做成的事 + 我们的房间）
// 只在本 Tab 激活时挂载 → 只发 listArtifacts 一个请求（外加架空想能力的轻探针）。
import { computed, onMounted, ref, watch } from 'vue'

import RoomPanel from '../RoomPanel.vue'
import { listArtifacts, type ArtifactItem } from '../../api/artifacts'
import { deletePossibility, probePossibilities } from '../../api/possibilities'

const props = defineProps<{ personaName?: string }>()

const artifacts = ref<ArtifactItem[]>([])
const possibilitiesAvailable = ref(true)
const loading = ref(false)
const error = ref('')
const busy = ref(false)
const confirmDeleteId = ref<number | null>(null)

const TYPE_LABELS: Record<string, string> = {
  book_summary: '共同书摘',
  goal_review: '目标回顾',
  co_story: '共同故事',
  future_letter: '未来信件',
  relationship_snapshot: '纪念页',
  dream_fragment: '梦境收藏',
  parallel_possibility: '平行可能',
}

function typeLabel(type: string) {
  return TYPE_LABELS[type] || '共同回忆'
}

// 快照内容以「纪念页」一节为准，这里不再重复陈列同一份东西
const visibleArtifacts = computed(() =>
  artifacts.value.filter((item) => item.artifact_type !== 'relationship_snapshot'),
)

function isFiction(item: ArtifactItem) {
  return item.source_type === 'fiction'
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    artifacts.value = await listArtifacts()
  } catch {
    error.value = '内容加载失败，请稍后再试'
  } finally {
    loading.value = false
  }
}

/** 轻探针：虚构创作接口可用时才允许删虚构片段，避免对着未启用的后端空点 */
async function probeFiction() {
  try {
    await probePossibilities()
    possibilitiesAvailable.value = true
  } catch {
    possibilitiesAvailable.value = false
  }
}

// 只有真的存在虚构片段时才去探针——常规角落打开只发 listArtifacts 一个请求
const hasFiction = computed(() => visibleArtifacts.value.some(isFiction))
watch(hasFiction, next => { if (next) void probeFiction() }, { immediate: true })

async function removeFiction(item: ArtifactItem) {
  if (confirmDeleteId.value !== item.id) {
    confirmDeleteId.value = item.id
    return
  }
  confirmDeleteId.value = null
  busy.value = true
  try {
    await deletePossibility(item.id)
    await load()
  } catch {
    error.value = '删除失败，请稍后再试'
  } finally {
    busy.value = false
  }
}

onMounted(() => { void load() })
</script>

<template>
  <div class="panel-tab">
    <RoomPanel />

    <section aria-label="一起做成的事">
      <div class="section-head"><h3>一起做成的事</h3></div>
      <p v-if="loading" class="empty">正在整理角落…</p>
      <p v-else-if="error" class="empty" role="alert">{{ error }}</p>
      <template v-else-if="visibleArtifacts.length">
        <article v-for="item in visibleArtifacts" :key="item.id" class="artifact-card">
          <div class="card-head">
            <span class="type">{{ typeLabel(item.artifact_type) }}</span>
            <span class="head-meta">
              <time>{{ item.updated_at.slice(0, 10) }}</time>
              <button
                v-if="possibilitiesAvailable && isFiction(item)"
                class="delete" :disabled="busy" @click="removeFiction(item)"
              >{{ confirmDeleteId === item.id ? '确认删除' : '删除' }}</button>
            </span>
          </div>
          <h4>{{ item.title }}</h4>
          <p>{{ item.content }}</p>
          <small v-if="item.version > 1" class="version">已更新 {{ item.version }} 版</small>
        </article>
      </template>
      <p v-else class="empty">
        这里还空着——和{{ props.personaName || '她' }}一起读完第一本书或完成第一个目标，就会留下第一件东西
      </p>
    </section>
  </div>
</template>
