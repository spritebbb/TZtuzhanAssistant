<script setup lang="ts">
// Phase 3 · Slice 3.4 —— 共同目标 Tab（原 ActivityPanel 的共同目标链路）
// 只在本 Tab 激活时挂载 → 只发 listGoals 一个请求。
import { computed, onMounted, ref } from 'vue'

import {
  addGoalProgress,
  cancelGoal,
  completeGoal,
  exportGoalUrl,
  listGoals,
  pauseGoal,
  resumeGoal,
  startGoal,
  type GoalSupportMode,
  type SharedGoal,
} from '../../api/goals'
import ViewpointBlock from '../ViewpointBlock.vue'
import { useRecordAction } from '../../composables/useRecordAction'

const props = defineProps<{ personaName?: string }>()

const goals = ref<SharedGoal[]>([])
const current = ref<SharedGoal | null>(null)
const showForm = ref(false)
const title = ref('')
const motivation = ref('')
const nextStep = ref('')
const support = ref<GoalSupportMode>('companion')
const reminderAt = ref('')
const progressDraft = ref('')
const progressPercent = ref<number | null>(null)
const progressNextStep = ref('')
const keepReview = ref(true)
const loading = ref(false)
const { busy, error, notice, run: runGoal } = useRecordAction()

const openGoals = computed(() => goals.value.filter(
  item => item.status === 'active' || item.status === 'paused',
))
const completedGoals = computed(() => goals.value.filter(
  item => item.status === 'completed',
).slice(0, 4))

async function load() {
  loading.value = true
  error.value = ''
  try {
    goals.value = await listGoals()
  } catch {
    error.value = '目标加载失败，请稍后再试'
  } finally {
    loading.value = false
  }
}

function apply(value: SharedGoal) {
  current.value = value
  goals.value = [value, ...goals.value.filter(item => item.id !== value.id)]
  progressNextStep.value = value.next_step
}

async function createGoal() {
  await runGoal(() => startGoal({
    title: title.value,
    motivation: motivation.value,
    next_step: nextStep.value,
    support_mode: support.value,
    reminder_at: support.value === 'reminder' ? reminderAt.value || null : null,
  }), '目标放在这里了，先走眼前这一小步', apply)
  if (!error.value) { showForm.value = false; title.value = ''; motivation.value = ''; nextStep.value = ''; reminderAt.value = '' }
}

function openGoal(item: SharedGoal) {
  current.value = item
  progressNextStep.value = item.next_step
  progressDraft.value = ''
  progressPercent.value = null
  notice.value = ''
  error.value = ''
}

async function saveProgress() {
  const item = current.value
  if (!item) return
  await runGoal(() => addGoalProgress(item.id, {
    content: progressDraft.value,
    percent: progressPercent.value,
    next_step: progressNextStep.value,
  }), '这一步确实发生过，记下了', apply)
  if (!error.value) { progressDraft.value = ''; progressPercent.value = null }
}

function leaveGoal() {
  current.value = null
  progressDraft.value = ''
  notice.value = ''
  error.value = ''
}

function pauseCurrent() {
  const item = current.value
  if (item) void runGoal(() => pauseGoal(item.id), '先放在这里，回来还能继续', apply)
}

function resumeCurrent() {
  const item = current.value
  if (item) void runGoal(() => resumeGoal(item.id), '继续走这一步', apply)
}

function finishCurrent() {
  const item = current.value
  if (item) void runGoal(() => completeGoal(item.id, keepReview.value), '做成了，过程也如实收好了', apply)
}

function cancelCurrent() {
  const item = current.value
  if (item) void runGoal(() => cancelGoal(item.id), '这个目标已经放下', apply)
}

onMounted(() => { void load() })
</script>

<template>
  <div class="panel-tab">
    <p v-if="loading" class="empty">正在翻共同目标…</p>
    <p v-else-if="error && !current" class="empty error" role="alert">{{ error }}</p>

    <template v-else-if="current">
      <button class="back" @click="leaveGoal">← 所有目标</button>
      <div class="goal-head">
        <div>
          <span class="status" :class="current.status">
            {{ current.status === 'completed' ? '已完成'
              : current.status === 'paused' ? '暂放一下'
              : current.status === 'cancelled' ? '已放下' : '一起进行中' }}
          </span>
          <h3>{{ current.title }}</h3>
          <p v-if="current.motivation">为什么想做：{{ current.motivation }}</p>
        </div>
      </div>
      <article class="next-step-card">
        <span>NEXT SMALL STEP</span>
        <strong>{{ current.next_step }}</strong>
        <small>
          {{ current.support_mode === 'companion'
            ? '陪做模式 · 你提起时她才跟进'
            : `轻提醒一次${current.reminder_at ? ` · ${current.reminder_at.slice(0, 16).replace('T', ' ')}` : ''}` }}
        </small>
      </article>

      <template v-if="current.status === 'active' || current.status === 'paused'">
        <div class="goal-progress-form">
          <label>
            <span>这次实际做了什么</span>
            <textarea
              v-model="progressDraft" rows="3" maxlength="1000"
              placeholder="只记真实发生的进展，不用写得漂亮"
            />
          </label>
          <div class="goal-progress-row">
            <label><span>大约进度（可选）</span><input v-model.number="progressPercent" type="number" min="0" max="100" placeholder="%"></label>
            <label><span>接下来最小一步</span><input v-model="progressNextStep" maxlength="500"></label>
          </div>
          <button class="talk" :disabled="busy || !progressDraft.trim()" @click="saveProgress">记下这次进展</button>
        </div>
        <div class="notice-line"><span :class="{ error: !!error }">{{ error || notice }}</span></div>
        <div class="goal-actions">
          <button v-if="current.status === 'active'" :disabled="busy" @click="pauseCurrent">暂停</button>
          <button v-else :disabled="busy" @click="resumeCurrent">继续</button>
          <label class="keepsake-choice"><input v-model="keepReview" type="checkbox">完成后留下过程回顾</label>
          <button class="finish" :disabled="busy" @click="finishCurrent">完成目标</button>
          <button class="plain-action" :disabled="busy" @click="cancelCurrent">放下目标</button>
        </div>
      </template>

      <section v-if="current.progress_entries.length" class="goal-timeline">
        <div class="section-title"><span>REAL PROGRESS</span><h3>实际进展</h3></div>
        <article v-for="entry in [...current.progress_entries].reverse()" :key="entry.id">
          <span>{{ entry.ts.slice(0, 10) }}<template v-if="entry.percent !== null"> · {{ entry.percent }}%</template></span>
          <p>{{ entry.content }}</p>
          <small v-if="entry.next_step">下一步：{{ entry.next_step }}</small>
        </article>
      </section>
      <article v-if="current.review" class="summary-box"><span>过程回顾</span><p>{{ current.review }}</p></article>
      <a class="goal-export" :href="exportGoalUrl(current.id)" download>导出 Markdown</a>
      <ViewpointBlock :activity-id="current.id" :persona-name="props.personaName" />
    </template>

    <template v-else>
      <section class="shelf-section goal-section">
        <div class="section-title"><span>SHARED GOALS</span><h3>共同目标</h3></div>
        <p class="hint">把动机和下一小步放清楚；她可以陪你做，也可以只轻轻提醒一次</p>
        <button v-if="!showForm" class="open-bookshelf" @click="showForm = true">立一个共同目标</button>
        <div v-else class="goal-create">
          <label><span>想做成什么</span><input v-model="title" maxlength="120" placeholder="例如：整理出第一版作品集"></label>
          <label><span>为什么想做（可选）</span><textarea v-model="motivation" rows="2" maxlength="1000" /></label>
          <label><span>现在能走的最小一步</span><input v-model="nextStep" maxlength="500" placeholder="例如：先挑出 3 个项目"></label>
          <div class="support-choice">
            <label><input v-model="support" type="radio" value="companion">我提起时陪我做</label>
            <label><input v-model="support" type="radio" value="reminder">到点轻提醒一次</label>
          </div>
          <label v-if="support === 'reminder'">
            <span>提醒时间（留空默认 3 天后）</span>
            <input v-model="reminderAt" type="datetime-local">
          </label>
          <div class="goal-create-actions">
            <button class="plain-action" @click="showForm = false">取消</button>
            <button class="talk" :disabled="busy || !title.trim() || !nextStep.trim()" @click="createGoal">开始</button>
          </div>
        </div>
        <div v-if="openGoals.length" class="activity-list goal-list">
          <button v-for="item in openGoals" :key="item.id" @click="openGoal(item)">
            <span class="format">GOAL</span>
            <span><strong>{{ item.title }}</strong><small>下一步：{{ item.next_step }}</small></span>
            <em>{{ item.status === 'paused' ? '继续' : '查看' }}</em>
          </button>
        </div>
        <div v-if="completedGoals.length" class="activity-list goal-list completed-goals">
          <button v-for="item in completedGoals" :key="item.id" @click="openGoal(item)">
            <span>✓</span>
            <span><strong>{{ item.title }}</strong><small>{{ item.progress_entries.length }} 条真实进展</small></span>
            <em>回看</em>
          </button>
        </div>
      </section>
    </template>
  </div>
</template>
