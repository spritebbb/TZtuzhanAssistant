<script setup lang="ts">
// Phase 3 · Slice 3.4 —— 共读 Tab（原 ActivityPanel 的共读主链路）
// 只在本 Tab 激活时挂载，因此只发本 Tab 需要的两个请求：共读列表 + 书架文档。
// 阅读地图 / 三方观点 / 分段书签交给同级的 ReadingViewpointEditor。
import { computed, onMounted, ref } from 'vue'

import {
  cancelReading,
  completeReading,
  exportReadingUrl,
  listReadingActivities,
  pauseReading,
  proposeReadingQuestion,
  resumeReading,
  saveReadingNote,
  setReadingPosition,
  startReading,
  type ReadingActivity,
} from '../../api/activities'
import { listKnowledgeDocuments, type KnowledgeDocument } from '../../api/knowledge'
import ReadingViewpointEditor from './ReadingViewpointEditor.vue'

const props = defineProps<{ personaName?: string }>()
const emit = defineEmits<{ (e: 'open-bookshelf'): void; (e: 'discuss', draft: string): void }>()

const activities = ref<ReadingActivity[]>([])
const documents = ref<KnowledgeDocument[]>([])
const current = ref<ReadingActivity | null>(null)
const noteDraft = ref('')
// 「我的看法」由 ReadingViewpointEditor 回传，提问时带给后端（与旧行为一致）
const myTake = ref('')
const loading = ref(false)
const busy = ref(false)
const error = ref('')
const notice = ref('')

const unfinished = computed(() => activities.value.filter(
  item => item.status === 'active' || item.status === 'paused',
))
const completed = computed(() => activities.value.filter(
  item => item.status === 'completed' || item.status === 'cancelled',
).slice(0, 4))

function applyCurrent(value: ReadingActivity) {
  current.value = value
  noteDraft.value = value.note
  activities.value = [value, ...activities.value.filter(item => item.id !== value.id)]
}

async function load() {
  loading.value = true
  error.value = ''
  notice.value = ''
  try {
    const [activityRows, documentRows] = await Promise.all([
      listReadingActivities(),
      listKnowledgeDocuments(),
    ])
    activities.value = activityRows
    documents.value = documentRows
    const active = activityRows.find(item => item.status === 'active') ?? null
    current.value = active
    noteDraft.value = active?.note ?? ''
  } catch {
    error.value = '共读内容加载失败，请稍后再试'
  } finally {
    loading.value = false
  }
}

async function run(action: () => Promise<ReadingActivity>, success = '') {
  if (busy.value) return
  busy.value = true
  error.value = ''
  notice.value = ''
  try {
    applyCurrent(await action())
    notice.value = success
  } catch (reason) {
    error.value = reason instanceof Error ? reason.message : '这次没有记上，再试一次'
  } finally {
    busy.value = false
  }
}

function begin(documentId: number) { void run(() => startReading(documentId), '书翻开了，从这里一起读') }

function resume(item: ReadingActivity) { void run(() => resumeReading(item.id), '又回到上次停下的地方') }

function move(offset: number) {
  const item = current.value
  if (!item) return
  const next = item.position + offset
  if (next < 0 || next >= item.total) return
  void run(() => setReadingPosition(item.id, next))
}

function saveNote() {
  const item = current.value
  if (item) void run(() => saveReadingNote(item.id, noteDraft.value), '这张书签夹好了')
}

async function discuss() {
  const item = current.value
  if (!item || busy.value) return
  if (noteDraft.value.trim() !== item.note) {
    await run(() => saveReadingNote(item.id, noteDraft.value))
    if (error.value) return
  }
  busy.value = true
  error.value = ''
  try {
    const take = myTake.value.trim()
    const question = await proposeReadingQuestion(item.id, take)
    const answerLead = take ? `我的看法是：${take}` : '我的想法是：'
    emit('discuss', `关于《${item.filename}》第 ${item.position + 1} 段，你问我：“${question}”\n${answerLead}`)
  } catch (reason) {
    error.value = reason instanceof Error ? reason.message : '这一段的问题暂时没想出来'
  } finally {
    busy.value = false
  }
}

function finish() {
  const item = current.value
  if (item) void run(() => completeReading(item.id), '这本书读完了，但话还没聊完')
}

function pauseCurrent() {
  const item = current.value
  if (item) void run(() => pauseReading(item.id), '书签夹在这里，回来接着读')
}

function resumeCurrent() {
  const item = current.value
  if (item) void run(() => resumeReading(item.id), '又回到上次停下的地方')
}

function cancelCurrent() {
  const item = current.value
  if (item) void run(() => cancelReading(item.id), '这场共读已经放下，记录还留着')
}

function leaveCurrent() {
  current.value = null
  noteDraft.value = ''
  myTake.value = ''
  notice.value = ''
  error.value = ''
}

onMounted(() => { void load() })
</script>

<template>
  <div class="panel-tab">
    <p v-if="loading" class="empty">正在找上次夹的书签…</p>
    <p v-else-if="error && !current" class="empty error">{{ error }}</p>

    <template v-else-if="current">
      <button class="back" @click="leaveCurrent">← 共读书架</button>
      <div class="reading-head">
        <div>
          <span class="status" :class="current.status">{{ current.status === 'completed' ? '已读完' : current.status === 'paused' ? '已暂停' : current.status === 'cancelled' ? '已放下' : '共读中' }}</span>
          <h3>{{ current.filename }}</h3>
          <p>第 {{ current.position + 1 }} / {{ current.total }} 段 · 已留 {{ current.note_count }} 张书签</p>
        </div>
        <strong>{{ current.progress }}%</strong>
      </div>
      <div class="progress"><span :style="{ width: current.progress + '%' }" /></div>

      <article class="excerpt">
        <span class="quote-mark">“</span>
        <p>{{ current.excerpt || '这一段暂时没有可读文字' }}</p>
      </article>

      <template v-if="current.status === 'active' || current.status === 'paused'">
        <div class="page-actions">
          <button :disabled="busy || current.position === 0" @click="move(-1)">上一段</button>
          <span>慢慢读，不赶进度</span>
          <button :disabled="busy || current.position >= current.total - 1" @click="move(1)">下一段</button>
        </div>
        <label class="note-box">
          <span>这一段的书签</span>
          <textarea v-model="noteDraft" rows="3" maxlength="2000" placeholder="写下一句想法，下次回来还在这里" />
        </label>
        <div class="notice-line">
          <span :class="{ error: !!error }">{{ error || notice }}</span>
          <button class="secondary" :disabled="busy" @click="saveNote">收进书签</button>
        </div>
        <div class="primary-actions">
          <button v-if="current.status === 'active'" class="talk" :disabled="busy" @click="discuss">让{{ props.personaName || '助手' }}问个具体问题</button>
          <button v-if="current.status === 'active'" :disabled="busy" @click="pauseCurrent">暂停</button>
          <button v-else :disabled="busy" @click="resumeCurrent">继续</button>
          <button class="finish" :disabled="busy" @click="finish">这本读完了</button>
          <button class="plain-action" :disabled="busy" @click="cancelCurrent">放下这本</button>
        </div>
      </template>
      <div v-else class="completed-card">
        <span>✶</span>
        <div>
          <strong>{{ current.status === 'completed' ? '一起读到了最后' : '这场共读已经放下' }}</strong>
          <p>{{ notice || '书签和双方看法仍会留在这里' }}</p>
        </div>
        <button @click="begin(current.document_id)">再读一遍</button>
      </div>

      <!-- 阅读地图 + 三方观点：只在读的过程中出现（已读/已放下时不再长挂请求） -->
      <ReadingViewpointEditor
        v-if="current.status === 'active' || current.status === 'paused'"
        :activity="current" :persona-name="props.personaName"
        @update:user-view="text => (myTake = text)"
      />

      <article v-if="current.summary" class="summary-box"><span>共同书摘</span><p>{{ current.summary }}</p></article>
      <a class="goal-export" :href="exportReadingUrl(current.id)" download>导出 Markdown</a>
    </template>

    <template v-else>
      <section v-if="unfinished.length" class="shelf-section">
        <div class="section-title"><span>BOOKMARKS</span><h3>接着上次读</h3></div>
        <div class="activity-list">
          <button v-for="item in unfinished" :key="item.id" @click="resume(item)">
            <span class="format">{{ item.format }}</span>
            <span><strong>{{ item.filename }}</strong><small>第 {{ item.position + 1 }}/{{ item.total }} 段 · {{ item.progress }}%</small></span>
            <em>继续</em>
          </button>
        </div>
      </section>

      <section class="shelf-section">
        <div class="section-title"><span>START A BOOK</span><h3>从{{ props.personaName || '助手' }}的书架选一份</h3></div>
        <p v-if="!documents.length" class="empty small">书架还空着，先给{{ props.personaName || '助手' }}一份想一起读的文档</p>
        <div v-else class="document-grid">
          <button v-for="doc in documents" :key="doc.id" :disabled="busy" @click="begin(doc.id)">
            <span>{{ doc.format }}</span><strong :title="doc.filename">{{ doc.filename }}</strong>
            <small>{{ doc.chunk_count }} 段</small>
          </button>
        </div>
        <button v-if="!documents.length" class="open-bookshelf" @click="emit('open-bookshelf')">打开{{ props.personaName || '助手' }}的书架</button>
      </section>

      <section v-if="completed.length" class="shelf-section history">
        <div class="section-title"><span>HISTORY</span><h3>一起读过</h3></div>
        <div class="activity-list">
          <button
            v-for="item in completed" :key="item.id" class="history-row"
            :title="item.summary ? '回看共同书摘' : item.status === 'cancelled' ? '回看已放下的记录' : '已读完'"
            @click="current = item"
          >
            <span>{{ item.status === 'cancelled' ? '—' : '✓' }}</span>
            <strong>{{ item.filename }}</strong>
            <small>{{ item.status === 'cancelled' ? '已放下 · ' : item.summary ? '有书摘 · ' : '' }}{{ item.note_count }} 张书签</small>
          </button>
        </div>
      </section>
    </template>
  </div>
</template>
