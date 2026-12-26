<script setup lang="ts">
// Phase 3 · Slice 3.4 —— 了解她（她的画像 / 共同语言 / 表达习惯观察 / 互动偏好 / 共同审美）
// 与「反馈记录」（reply_quality 学习候选的确认与撤销）同属一个子组件，用 section 分流：
// 两个 Tab 各自只拉自己那一路接口，互相不牵连。
import { onMounted, ref } from 'vue'

import ConfirmDialog from '../ConfirmDialog.vue'
import RoomPanel from '../RoomPanel.vue'
import {
  confirmLearningCandidate,
  deleteStyleMapEntry,
  deleteUserTerm,
  dismissPendingThought,
  getHerProfile,
  getInteractionStyle,
  getLearningCandidates,
  getPendingThoughts,
  resetInteractionStyle,
  revokeLearningCandidate,
  type HerProfileSection,
  type LearningCandidate,
  type PendingThought,
  type StyleMapEntry,
  type UserTerm,
} from '../../api/memory'
import { useConfirmAction } from '../../composables/useConfirmAction'

const props = defineProps<{ section: 'profile' | 'feedback'; personaName?: string }>()

const error = ref('')
const { confirmShow, confirmTitle, confirmBody, ask, settle } = useConfirmAction()

// ---- 她的画像 / 互动偏好 ----
const profileSections = ref<HerProfileSection[]>([])
const userStyle = ref('')
const userTerms = ref<UserTerm[]>([])
const styleMapEntries = ref<StyleMapEntry[]>([])

// ---- 她惦记的事 ----
const pendingThoughts = ref<PendingThought[]>([])
const thoughtStats = ref<{ total: number; pending: number; expressed: number; dismissed: number } | null>(null)
const thoughtsLoading = ref(false)
const THOUGHT_KIND_LABEL: Record<string, string> = {
  resume_reading: '想跟进一起读的书',
  confirm_memory: '想确认一条记忆',
  goal_checkin: '想问问目标的进展',
  chain_aftermath: '想回望完成的事',
  memory_fading: '想趁还记得聊一次',
  open_question_result: '想告诉你查的结果',
}

// ---- 反馈记录（38项#32）----
const feedbackItems = ref<LearningCandidate[]>([])
const feedbackLoading = ref(false)
const feedbackBusyId = ref<number | null>(null)

async function loadProfile() {
  try {
    profileSections.value = await getHerProfile()
  } catch {
    // 展示性内容，失败静默
  }
}

async function loadStyle() {
  try {
    const data = await getInteractionStyle()
    userStyle.value = data.style
    userTerms.value = data.terms
    styleMapEntries.value = data.styleMap
  } catch {
    // 互动偏好读取失败不打扰主列表
  }
}

async function loadThoughts() {
  thoughtsLoading.value = true
  try {
    const data = await getPendingThoughts()
    pendingThoughts.value = data.thoughts
    thoughtStats.value = data.stats
  } catch {
    // 心事读取失败不打扰主列表
  } finally {
    thoughtsLoading.value = false
  }
}

async function loadFeedback() {
  feedbackLoading.value = true
  try {
    const items = await getLearningCandidates()
    feedbackItems.value = items.filter((item) => item.type === 'reply_quality')
  } catch {
    error.value = '反馈记录读取失败，稍后再试'
  } finally {
    feedbackLoading.value = false
  }
}

async function confirmFeedback(item: LearningCandidate) {
  feedbackBusyId.value = item.id
  try {
    await confirmLearningCandidate(item.id)
    item.status = 'active'
  } catch {
    error.value = '确认失败，稍后再试'
  } finally {
    feedbackBusyId.value = null
  }
}

async function removeFeedback(item: LearningCandidate) {
  if (!(await ask('删除这条反馈记录？', '删掉后她就当这次反馈没发生过。'))) return
  feedbackBusyId.value = item.id
  try {
    await revokeLearningCandidate(item.id)
    feedbackItems.value = feedbackItems.value.filter((entry) => entry.id !== item.id)
  } catch {
    error.value = '删除失败，稍后再试'
  } finally {
    feedbackBusyId.value = null
  }
}

async function dismissThought(thought: PendingThought) {
  try {
    await dismissPendingThought(thought.id)
    pendingThoughts.value = pendingThoughts.value.filter((item) => item.id !== thought.id)
    if (thoughtStats.value) {
      thoughtStats.value.dismissed += 1
      thoughtStats.value.pending = Math.max(0, thoughtStats.value.pending - 1)
    }
  } catch {
    error.value = '没放下，稍后再试'
  }
}

async function resetStyle() {
  if (!(await ask('重置自动形成的说话偏好？', '重置后会随聊天重新慢慢形成。'))) return
  try {
    await resetInteractionStyle()
    userStyle.value = ''
  } catch {
    error.value = '重置失败，稍后再试'
  }
}

async function removeTerm(term: UserTerm) {
  try {
    await deleteUserTerm(term.id)
    userTerms.value = userTerms.value.filter((item) => item.id !== term.id)
  } catch {
    error.value = '删除失败，稍后再试'
  }
}

async function removeStyleEntry(entry: StyleMapEntry) {
  try {
    await deleteStyleMapEntry(entry.id)
    styleMapEntries.value = styleMapEntries.value.filter((item) => item.id !== entry.id)
  } catch {
    error.value = '删除失败，稍后再试'
  }
}

onMounted(() => {
  if (props.section === 'feedback') {
    void loadFeedback()
    return
  }
  void loadProfile()
  void loadStyle()
  void loadThoughts()
})
</script>

<template>
  <div class="panel-tab">
    <div class="entries">
      <template v-if="props.section === 'profile'">
        <p class="hint small">这些是{{ props.personaName || '她' }}稳定的一面，慢慢相处你会越来越熟</p>
        <article v-for="section in profileSections" :key="section.key" class="profile-card">
          <small>{{ section.label }}</small>
          <p v-for="item in section.items" :key="item">· {{ item }}</p>
        </article>
        <article class="profile-card">
          <RoomPanel preferences-only />
          <small>互动偏好（自动形成，可重置）</small>
          <p v-if="userStyle">· 她习惯对你的说话方式：{{ userStyle }}</p>
          <p v-else>· 说话偏好还没形成，多聊聊就有了</p>
          <p v-for="term in userTerms" :key="term.id">
            · 共同语言「{{ term.term }}」<template v-if="term.meaning">（{{ term.meaning }}）</template>
            <button class="term-del" @click="removeTerm(term)">删</button>
          </p>
          <template v-if="styleMapEntries.length">
            <p class="hint small">她观察到你说话的习惯（可以在不同场合不太一样）：</p>
            <p v-for="entry in styleMapEntries" :key="entry.id">
              · {{ entry.situation }}——{{ entry.style }}
              <button
                class="style-del" :aria-label="`删掉这条观察：${entry.situation}`"
                title="删掉这条观察，她不再参考" @click="removeStyleEntry(entry)"
              >删</button>
            </p>
          </template>
          <button v-if="userStyle || userTerms.length" class="reset-btn" @click="resetStyle">重置互动偏好</button>
        </article>
        <article class="profile-card">
          <small>她惦记的事</small>
          <p class="hint small">有些话她在等合适的时机才说；等不到的可以替她放下</p>
          <p v-if="thoughtsLoading">· 正在回想…</p>
          <p v-else-if="!pendingThoughts.length">· 现在没有惦记的事</p>
          <template v-else>
            <p v-for="thought in pendingThoughts" :key="thought.id" class="thought-row">
              · <b>{{ THOUGHT_KIND_LABEL[thought.kind] || '想聊点什么' }}</b>：{{ thought.content }}
              <button class="term-del" title="放下这条心事，她不会再提" @click="dismissThought(thought)">放下</button>
            </p>
          </template>
          <p v-if="thoughtStats" class="hint small">
            曾挂心 {{ thoughtStats.total }} 件 · 说过 {{ thoughtStats.expressed }} 件 · 放下 {{ thoughtStats.dismissed }} 件
          </p>
        </article>
        <p v-if="error" class="empty" role="alert">{{ error }}</p>
      </template>

      <template v-else>
        <p class="hint small">
          你点过「这轮回答不好」的轮次都在这里；确认后长期入档（先只记录，不自动改她的行为），不想要的可以删除。
        </p>
        <p v-if="feedbackLoading" class="empty">正在翻看反馈记录…</p>
        <p v-else-if="!feedbackItems.length" class="empty">还没有反馈记录。聊天气泡下方的「不好」可以标记不满意的一轮</p>
        <article v-for="item in feedbackItems" :key="item.id">
          <p class="feedback-turn">{{ item.value.turn || '（轮次摘要缺失）' }}</p>
          <p v-if="item.value.reason" class="feedback-reason">你当时说：{{ item.value.reason }}</p>
          <div class="provenance">
            <span>{{ item.status === 'candidate' ? '待你确认' : '已入档' }}</span>
            <time>{{ item.created_at.slice(0, 10) }}</time>
          </div>
          <div class="meta">
            <span class="actions">
              <button
                v-if="item.status === 'candidate'" class="primary"
                :disabled="feedbackBusyId === item.id" @click="confirmFeedback(item)"
              >确认</button>
              <button class="danger" :disabled="feedbackBusyId === item.id" @click="removeFeedback(item)">删除</button>
            </span>
          </div>
        </article>
        <p v-if="error" class="empty" role="alert">{{ error }}</p>
      </template>
    </div>

    <ConfirmDialog
      :show="confirmShow" :title="confirmTitle" :body="confirmBody" danger
      @confirm="settle(true)" @cancel="settle(false)"
    />
  </div>
</template>
