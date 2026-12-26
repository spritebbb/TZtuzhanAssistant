<script setup lang="ts">
// Phase 3 · Slice 3.4 —— 未来信件 Tab（投递 / 封存展示不泄正文 / 拆封 / 删除）
// 只在本 Tab 激活时挂载 → 只发 listFutureLetters 一个请求；后端关掉 feature flag 时
// 本区块独立降级（隐藏自己），不影响共同产物与其它区块。
import { computed, onMounted, ref } from 'vue'

import {
  createFutureLetter,
  deleteFutureLetter,
  listFutureLetters,
  openFutureLetter,
  type EventTypeOption,
  type FutureLetter,
  type GoalOption,
  type UnlockType,
} from '../../api/futureLetters'

const props = defineProps<{ personaName?: string }>()

const letters = ref<FutureLetter[]>([])
const goalOptions = ref<GoalOption[]>([])
const eventTypes = ref<EventTypeOption[]>([])
const available = ref(true)
const loading = ref(false)
const error = ref('')
const composing = ref(false)
const busy = ref(false)
const formError = ref('')
const confirmDeleteId = ref<number | null>(null)

const draftTitle = ref('')
const draftBody = ref('')
const draftType = ref<UnlockType>('date')
const draftDate = ref('')
const draftGoalId = ref<number | ''>('')
const draftEventType = ref('')

const hasActiveGoal = computed(() => goalOptions.value.length > 0)

function resetDraft() {
  draftTitle.value = ''
  draftBody.value = ''
  draftType.value = 'date'
  draftDate.value = ''
  draftGoalId.value = ''
  draftEventType.value = ''
  formError.value = ''
}

function toggleCompose() {
  composing.value = !composing.value
  if (!composing.value) resetDraft()
}

function statusLabel(status: FutureLetter['status']) {
  if (status === 'ready') return '可拆'
  if (status === 'opened') return '已拆'
  return '封存中'
}

function eventLabel(type: string | null) {
  if (!type) return '一件真实的事'
  return eventTypes.value.find((item) => item.type === type)?.label || '一件真实的事'
}

function conditionText(letter: FutureLetter) {
  if (letter.unlock_type === 'date' && letter.unlock_at) {
    return `到 ${letter.unlock_at.slice(0, 16).replace('T', ' ')} 就能拆`
  }
  if (letter.unlock_type === 'goal') {
    return letter.goal_title ? `等「${letter.goal_title}」完成的那天` : '等一个共同目标完成的那天'
  }
  return `等「${eventLabel(letter.event_type)}」发生之后`
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const board = await listFutureLetters()
    available.value = true
    letters.value = board.letters
    goalOptions.value = board.goal_options
    eventTypes.value = board.event_types
  } catch {
    // 后端关闭 feature flag 或尚未升级：只隐藏未来信件，不影响其他区块
    available.value = false
    letters.value = []
    goalOptions.value = []
    eventTypes.value = []
  } finally {
    loading.value = false
  }
}

async function submitLetter() {
  if (busy.value) return
  formError.value = ''
  const body = draftBody.value.trim()
  if (!body) {
    formError.value = '信总要写点什么吧'
    return
  }
  const payload: Parameters<typeof createFutureLetter>[0] = {
    body,
    unlock_type: draftType.value,
    title: draftTitle.value.trim(),
  }
  if (draftType.value === 'date') {
    if (!draftDate.value) {
      formError.value = '选一个拆信的时刻'
      return
    }
    payload.unlock_at = draftDate.value
  } else if (draftType.value === 'goal') {
    if (!draftGoalId.value) {
      formError.value = '选一个共同目标'
      return
    }
    payload.goal_id = draftGoalId.value
  } else {
    if (!draftEventType.value) {
      formError.value = '选一件等它发生的事'
      return
    }
    payload.event_type = draftEventType.value
  }
  busy.value = true
  try {
    await createFutureLetter(payload)
    composing.value = false
    resetDraft()
    await load()
  } catch (exc) {
    formError.value = exc instanceof Error ? exc.message : '信没有寄出去，再试一次'
  } finally {
    busy.value = false
  }
}

async function openLetter(letter: FutureLetter) {
  try {
    await openFutureLetter(letter.id)
    await load()
  } catch {
    error.value = '信件解锁失败，请稍后再试'
  }
}

async function removeLetter(letter: FutureLetter) {
  if (confirmDeleteId.value !== letter.id) {
    confirmDeleteId.value = letter.id
    return
  }
  confirmDeleteId.value = null
  try {
    await deleteFutureLetter(letter.id)
    await load()
  } catch {
    error.value = '删除失败，请稍后再试'
  }
}

onMounted(() => { void load() })
</script>

<template>
  <div class="panel-tab">
    <section v-if="available" class="letters" aria-label="写给未来的我们">
      <div class="section-head">
        <h3>写给未来的我们</h3>
        <button class="ghost" @click="toggleCompose()">{{ composing ? '不写了' : '写一封' }}</button>
      </div>

      <form v-if="composing" class="compose" @submit.prevent="submitLetter">
        <input v-model="draftTitle" class="line" maxlength="60" placeholder="给这封信起个名字（可不填）">
        <textarea
          v-model="draftBody" rows="4" maxlength="4000"
          placeholder="写给未来双方的信。只写你自己想说的话，菟菚不会代笔。"
        />
        <div class="unlock-picker" role="radiogroup" aria-label="解锁条件">
          <label><input v-model="draftType" type="radio" value="date">到日子拆</label>
          <label><input v-model="draftType" type="radio" value="goal">等目标完成</label>
          <label><input v-model="draftType" type="radio" value="event">等一件事发生</label>
        </div>
        <input v-if="draftType === 'date'" v-model="draftDate" type="datetime-local" aria-label="拆信时间">
        <select v-else-if="draftType === 'goal'" v-model="draftGoalId" aria-label="选择共同目标">
          <option disabled value="">{{ hasActiveGoal ? '选一个还在进行的共同目标' : '还没有进行中的共同目标' }}</option>
          <option v-for="goal in goalOptions" :key="goal.id" :value="goal.id">{{ goal.title }}</option>
        </select>
        <select v-else v-model="draftEventType" aria-label="选择等待的事件">
          <option disabled value="">选一件等它发生的事</option>
          <option v-for="item in eventTypes" :key="item.type" :value="item.type">{{ item.label }}</option>
        </select>
        <p v-if="formError" class="form-error" role="alert">{{ formError }}</p>
        <button class="primary" type="submit" :disabled="busy">封存这封信</button>
      </form>

      <p v-if="loading" class="empty">正在整理信箱…</p>
      <p v-if="error" class="form-error" role="alert">{{ error }}</p>
      <p v-if="!letters.length && !loading" class="empty letters-empty">
        还没有写给未来的信——想对以后{{ props.personaName || '她' }}和你说的话，可以先封存在这里
      </p>
      <article
        v-for="letter in letters" :key="letter.id" class="letter-card"
        :data-status="letter.status"
      >
        <div class="card-head">
          <span class="state">{{ statusLabel(letter.status) }}</span>
          <button class="delete" @click="removeLetter(letter)">
            {{ confirmDeleteId === letter.id ? '确认删除' : '删除' }}
          </button>
        </div>
        <h4>{{ letter.title || '一封写给未来的信' }}</h4>
        <p class="condition">{{ conditionText(letter) }}</p>
        <template v-if="letter.status === 'opened'">
          <p class="letter-body">{{ letter.body }}</p>
          <small v-if="letter.opened_at" class="opened-at">拆于 {{ letter.opened_at.slice(0, 10) }}</small>
        </template>
        <button v-else-if="letter.status === 'ready'" class="primary open" @click="openLetter(letter)">拆信</button>
      </article>
    </section>
  </div>
</template>
