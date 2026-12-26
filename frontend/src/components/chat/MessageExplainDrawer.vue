<script setup lang="ts">
// Phase 3 · Slice 3.3 —— 「为什么这么回」溯源抽屉 + 活动草稿卡（从 MessageBubble.vue 抽出）
// 硬护栏：
// 1) 无数字露出——关系/心情/精力只给叙事标签，绝不显示分值（MessageBubble.test 断言）；
// 2) 记忆生命周期操作必须带版本号（固定/忘掉都走权威接口，删除后正文立刻收起）；
// 3) 活动草稿确认走 /api/activity_drafts 权威创建接口，给出幂等回执。
import { computed, ref } from 'vue'
import type { MemoryLifecycle, Message } from '../../api/sessions'

const props = defineProps<{
  message: Message
  /** open：溯源区是否展开（.whybtn 的 aria-expanded 由 MessageBubble 维护） */
  open: boolean
  /** panelId：溯源区 DOM id，由 MessageBubble 生成，保证 aria-controls 唯一 */
  panelId: string
}>()
const lifecycleBusy = ref(false)
const lifecycleGoneIds = ref<number[]>([])
const lifecycleDeleteError = ref('')
const draftBusy = ref(false)
const draftNotice = ref('')

function lifecycleGone(item: { lifecycle?: { fact_id?: number } }): boolean {
  return !!item.lifecycle?.fact_id && lifecycleGoneIds.value.includes(item.lifecycle.fact_id)
}

async function togglePin(item: { lifecycle?: MemoryLifecycle }): Promise<void> {
  const meta = item.lifecycle
  if (!meta?.fact_id || lifecycleBusy.value) return
  lifecycleBusy.value = true
  try {
    const { updateFactPinned } = await import('../../api/memory')
    await updateFactPinned(meta.fact_id, !meta.pinned)
    meta.pinned = !meta.pinned
    meta.retention = meta.pinned
      ? '长期保留'
      : (meta.expires_at ? `保留到 ${meta.expires_at.slice(0, 10)}` : meta.retention)
  } finally {
    lifecycleBusy.value = false
  }
}

async function forgetFact(item: { lifecycle?: MemoryLifecycle; text?: string }): Promise<void> {
  const meta = item.lifecycle
  if (!meta?.fact_id || lifecycleBusy.value) return
  lifecycleBusy.value = true
  lifecycleDeleteError.value = ''
  try {
    const { deleteFact } = await import('../../api/memory')
    await deleteFact(meta.fact_id, meta.version)
    lifecycleGoneIds.value = [...lifecycleGoneIds.value, meta.fact_id]
  } catch (e) {
    // 404/410：事实已不在，按「已删除」处理，不再展示正文
    const text = e instanceof Error ? e.message : ''
    if (text.includes('不存在') || text.includes('404')) {
      lifecycleGoneIds.value = [...lifecycleGoneIds.value, meta.fact_id]
    } else {
      // P3-50：其余失败（网络/500）此前被静默吞掉，按钮像没反应
      lifecycleDeleteError.value = text || '删除失败，请重试'
    }
  } finally {
    lifecycleBusy.value = false
  }
}

async function confirmDraft(): Promise<void> {
  const draft = props.message.draft
  if (!draft || draftBusy.value) return
  draftBusy.value = true
  try {
    const { confirmActivityDraft } = await import('../../api/activityDrafts')
    const result = await confirmActivityDraft(draft.draft_id)
    draftNotice.value = result.idempotent ? '已经建好了' : '好，这就开始'
  } catch (e) {
    draftNotice.value = e instanceof Error ? e.message : '这次没建成，稍后再试'
  } finally {
    draftBusy.value = false
  }
}
// 精力只给叙事标签，不给分值（无数字露出规则）
const energyLabel = computed(() => {
  const energy = Number(props.message.explanation?.state.energy ?? 50)
  return energy < 30 ? '精力偏低' : energy < 70 ? '精力平稳' : '精力充足'
})
</script>

<template>
  <div v-if="message.draft" class="draft-card">
    <span class="draft-tag">要一起做吗</span>
    <strong>{{ message.draft.title }}</strong>
    <span v-if="draftNotice" class="draft-note">{{ draftNotice }}</span>
    <button v-else :disabled="draftBusy" @click="confirmDraft">就这样开始</button>
  </div>
  <div v-if="open && message.explanation" :id="panelId" class="why-panel" role="region" aria-label="原因与来源详情">
    <div class="why-title">她为什么这样说</div>
    <div class="state-chips">
      <span>关系阶段：{{ message.explanation.state.stage }}</span>
      <span>心情：{{ message.explanation.state.mood_label }}</span>
      <span>{{ energyLabel }}</span>
      <span v-if="message.explanation.state.resting">休息中</span>
      <span v-if="message.explanation.state.tension">相处中有些紧绷</span>
    </div>
    <div v-if="message.explanation.behavior.length" class="why-section">
      <div class="why-label">当时的行为帧</div>
      <div v-for="item in message.explanation.behavior" :key="item.label" class="why-row">
        <b>{{ item.label }}</b><span>{{ item.text }}</span>
      </div>
    </div>
    <div v-if="message.explanation.memories.length" class="why-section">
      <div class="why-label">用到的记忆</div>
      <div v-for="(item, i) in message.explanation.memories" :key="i" class="why-row">
        <b>{{ item.kind }}</b>
        <span v-if="!lifecycleGone(item)">{{ item.text }}</span>
        <span v-else class="lc-gone-text">（这条已经删掉了）</span>
        <span v-if="item.lifecycle" class="why-lifecycle">
          {{ item.lifecycle.retention }}
          <template v-if="item.lifecycle.user_confirmed"> · 你确认过</template>
          <template v-if="item.lifecycle.can_edit && !lifecycleGone(item)">
            <button class="lc-btn" :disabled="lifecycleBusy" @click="togglePin(item)">
              {{ item.lifecycle.pinned ? '取消固定' : '固定' }}
            </button>
            <button class="lc-btn danger" :disabled="lifecycleBusy" @click="forgetFact(item)">删掉</button>
          </template>
          <em v-if="lifecycleGone(item)" class="lc-gone">已删除</em>
          <em v-if="lifecycleDeleteError" class="lc-gone" :title="lifecycleDeleteError">删除失败</em>
        </span>
      </div>
    </div>
    <div class="why-tools">
      <span v-if="message.explanation.tools.search">联网搜索</span>
      <span v-if="message.explanation.tools.media === 'generated_image'">生成图片</span>
      <span v-if="message.explanation.tools.media === 'sticker'">附带贴纸</span>
      <span v-if="!message.explanation.tools.search && message.explanation.tools.media === 'none'">未调用额外工具</span>
    </div>
  </div>
</template>

<style scoped>
.draft-card {
  display: flex; align-items: center; gap: var(--space-2); margin-top: 6px; padding: var(--space-2) 10px;
  border: 1px dashed var(--border-strong); border-radius: var(--radius-md);
  font-size: var(--font-sm); color: var(--text-secondary);
}
.draft-card strong { color: var(--text-primary); }
.draft-tag, .lc-gone, .lc-gone-text { color: var(--text-muted); font-size: var(--font-xs); }
.draft-note { color: var(--text-secondary); font-size: var(--font-sm); }
.draft-card button {
  font: inherit; font-size: var(--font-xs); padding: 3px 10px; cursor: pointer;
  border: 1px solid var(--border-strong); border-radius: var(--radius-full);
  background: transparent; color: var(--text-brand);
}
.draft-card button:hover { background: var(--brand-soft); }
.draft-card button:disabled { opacity: 0.55; cursor: default; }
.why-panel {
  width: min(520px, 72vw); margin-top: 3px; padding: var(--space-3); line-height: 1.55;
  border: 1px solid var(--border-subtle); border-radius: var(--radius-md);
  background: var(--surface-elevated); box-shadow: var(--shadow-glass-sm);
  color: var(--text-secondary); font-size: var(--font-xs);
}
.why-title { color: var(--text-primary); font-weight: 650; margin-bottom: var(--space-2); }
.state-chips, .why-tools { display: flex; flex-wrap: wrap; gap: 5px; }
.state-chips span, .why-tools span {
  padding: 2px 7px; border-radius: var(--radius-full); background: var(--brand-soft); color: var(--text-brand);
}
.why-section { margin-top: 10px; }
.why-label { margin-bottom: 4px; color: var(--text-muted); font-size: var(--font-xs); letter-spacing: 0.08em; }
.why-row { display: grid; grid-template-columns: 66px 1fr; gap: 7px; margin-top: 4px; }
.why-row b { color: var(--text-primary); font-weight: 600; }
.why-row span { min-width: 0; overflow-wrap: anywhere; }
.why-lifecycle { grid-column: 2; color: var(--text-secondary); font-size: var(--font-xs); }
.lc-btn {
  margin-left: 6px; padding: 0 6px; font-size: var(--font-xs); cursor: pointer;
  background: transparent; border: 1px solid var(--border-subtle);
  border-radius: var(--radius-xs); color: var(--text-muted);
}
.lc-btn.danger { color: var(--status-danger); }
.why-tools { margin-top: 10px; }
.why-tools span { background: var(--surface-hover); color: var(--text-secondary); }
</style>
