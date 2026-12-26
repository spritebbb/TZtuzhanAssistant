<script setup lang="ts">
// Phase 3 · Slice 3.4 —— 纪念页 Tab（里程碑快照：创建 / 展示 / 删除）
// 只在本 Tab 激活时挂载 → 只发 listRelationshipSnapshots 一个请求；接口不可用时整块隐藏。
import { computed, onMounted, ref } from 'vue'

import {
  createRelationshipSnapshot,
  deleteRelationshipSnapshot,
  listRelationshipSnapshots,
  type RelationshipSnapshot,
  type SnapshotMilestone,
} from '../../api/relationshipSnapshots'

const snapshots = ref<RelationshipSnapshot[]>([])
const milestones = ref<SnapshotMilestone[]>([])
const available = ref(true)
const loading = ref(false)
const busy = ref(false)
const error = ref('')
const confirmDeleteDays = ref<number | null>(null)

const SOURCE_LABELS: Record<string, string> = {
  relationship_events: '真实发生的事',
  artifacts: '共同产物',
  diary: '日记',
  user_terms: '口头禅',
  activity_viewpoints: '各自的想法',
}

const savedPages = computed(() => [...snapshots.value].sort((a, b) => a.snapshot_days - b.snapshot_days))
const creatablePages = computed(() =>
  milestones.value.filter((item) => item.eligible && !item.has_snapshot),
)
// 没到日子的里程碑不展示空占位；有可整理的或已有的才出现这一节
const showPages = computed(() => available.value && (savedPages.value.length > 0 || creatablePages.value.length > 0))

function sourceCountText(page: RelationshipSnapshot) {
  const entries = Object.entries(page.source_counts || {})
  if (!entries.length) return ''
  return entries
    .map(([key, meta]) => {
      const label = SOURCE_LABELS[key] || key
      const omitted = meta && meta.omitted > 0 ? `（另有 ${meta.omitted} 条未列入）` : ''
      return `${label} ${meta ? meta.count : 0}${omitted}`
    })
    .join(' · ')
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const board = await listRelationshipSnapshots()
    available.value = true
    snapshots.value = board.snapshots
    milestones.value = board.milestones
  } catch {
    // 纪念页独立降级，不牵连其他区块
    available.value = false
    snapshots.value = []
    milestones.value = []
  } finally {
    loading.value = false
  }
}

async function createPage(days: number) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    await createRelationshipSnapshot(days)
    await load()
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '这一页没有整理好，再试一次'
  } finally {
    busy.value = false
  }
}

async function removePage(page: RelationshipSnapshot) {
  if (confirmDeleteDays.value !== page.snapshot_days) {
    confirmDeleteDays.value = page.snapshot_days
    return
  }
  confirmDeleteDays.value = null
  try {
    await deleteRelationshipSnapshot(page.snapshot_days)
    await load()
  } catch {
    error.value = '删除失败，请稍后再试'
  }
}

onMounted(() => { void load() })
</script>

<template>
  <div class="panel-tab">
    <p v-if="loading" class="empty">正在整理纪念页…</p>
    <section v-if="showPages" class="pages" aria-label="我们的纪念页">
      <div class="section-head"><h3>我们的纪念页</h3></div>
      <p v-if="error" class="form-error" role="alert">{{ error }}</p>
      <article v-for="page in savedPages" :key="`snap-${page.id}`" class="page-card">
        <div class="card-head">
          <span class="type">第 {{ page.snapshot_days }} 天</span>
          <button class="delete" @click="removePage(page)">
            {{ confirmDeleteDays === page.snapshot_days ? '确认删除' : '删除' }}
          </button>
        </div>
        <h4>{{ page.start_date }} → {{ page.cutoff_date }}</h4>
        <p v-if="sourceCountText(page)" class="counts">{{ sourceCountText(page) }}</p>
        <pre class="page-body">{{ page.rendered_markdown }}</pre>
        <small class="generated">整理于 {{ page.generated_at.slice(0, 10) }}</small>
      </article>
      <article v-for="milestone in creatablePages" :key="`create-${milestone.days}`" class="page-card">
        <div class="card-head"><span class="type">第 {{ milestone.days }} 天</span></div>
        <p class="page-invite">
          这一页到日子了。要把它整理出来吗？只收集真实发生过的事，随时可以删掉。
        </p>
        <button class="primary" :disabled="busy" @click="createPage(milestone.days)">整理这一页</button>
      </article>
    </section>
  </div>
</template>
