<script setup lang="ts">
// Phase 3 · Slice 3.4 —— 共创 Tab（故事接力 / 世界观 / 角色设定，可选插件能力面）
// 只在本 Tab 激活时挂载 → 只发 listWritings 一个请求。
import { computed, onMounted, ref } from 'vue'

import {
  addWritingTurn,
  cancelWriting,
  completeWriting,
  confirmOutline,
  exportWritingUrl,
  getOutlineDraft,
  listWritings,
  pauseWriting,
  requestTuzhanTurn,
  resumeWriting,
  startWriting,
  type CoWriting,
  type OutlineDraft,
} from '../../../api/writings'
import ViewpointBlock from '../../ViewpointBlock.vue'
import { useRecordAction } from '../../../composables/useRecordAction'

const props = defineProps<{ personaName?: string }>()

const writings = ref<CoWriting[]>([])
const current = ref<CoWriting | null>(null)
const showForm = ref(false)
const title = ref('')
const premise = ref('')
const subtype = ref<'story' | 'world' | 'character'>('story')
const turnDraft = ref('')
const keepCoStory = ref(true)
const writingBusy = ref(false)
const outlineDraft = ref<OutlineDraft | null>(null)
const outlineText = ref<Record<string, string>>({})
const loading = ref(false)
const { busy, error, notice, run } = useRecordAction()

const openWritings = computed(() => writings.value.filter(
  item => item.status === 'active' || item.status === 'paused',
))
const completedWritings = computed(() => writings.value.filter(
  item => item.status === 'completed',
).slice(0, 4))

async function load() {
  loading.value = true
  error.value = ''
  try {
    writings.value = await listWritings()
  } catch {
    error.value = '创作记录加载失败，请稍后再试'
  } finally {
    loading.value = false
  }
}

function apply(value: CoWriting) {
  current.value = value
  writings.value = [value, ...writings.value.filter(item => item.id !== value.id)]
}

/** 故事写入统一走 apply（把服务端返回的故事替换进列表） */
function runWriting(action: () => Promise<CoWriting>, success: string) {
  return run(action, success, apply)
}

async function createWriting() {
  await runWriting(() => startWriting(title.value, premise.value, subtype.value), '开头留下了，先写第一段')
  if (!error.value) { showForm.value = false; title.value = ''; premise.value = '' }
}

function openWriting(item: CoWriting) {
  current.value = item; turnDraft.value = ''; notice.value = ''; error.value = ''
}

/** P2-18：先 await 请求结果、成功才清稿——失败时用户刚写的那段不能丢 */
async function submitTurn() {
  const item = current.value
  if (!item || busy.value || !turnDraft.value.trim()) return
  const text = turnDraft.value
  await runWriting(() => addWritingTurn(item.id, text), '这一段写下去了')
  if (!error.value) turnDraft.value = ''
}

async function askTuzhanTurn() {
  const item = current.value
  if (!item || writingBusy.value) return
  writingBusy.value = true
  error.value = ''
  notice.value = ''
  try {
    apply(await requestTuzhanTurn(item.id))
    notice.value = '她接了一段'
  } catch (reason) {
    error.value = reason instanceof Error ? reason.message : '她这轮没接上，再试一次'
  } finally {
    writingBusy.value = false
  }
}

async function loadOutlineDraft(activityId: number) {
  try {
    const draft = await getOutlineDraft(activityId)
    outlineDraft.value = draft
    const text: Record<string, string> = {}
    for (const field of draft.fields) text[field] = (draft.draft[field] || []).join(String.fromCharCode(10))
    outlineText.value = text
  } catch {
    outlineDraft.value = null
  }
}

async function saveOutline() {
  const item = current.value
  const draft = outlineDraft.value
  if (!item || !draft) return
  const outline: Record<string, string[]> = {}
  for (const field of draft.fields) {
    outline[field] = (outlineText.value[field] || '').split(String.fromCharCode(10))
  }
  try {
    outlineDraft.value = await confirmOutline(item.id, outline, draft.version)
    notice.value = '大纲已保存'
  } catch (reason) {
    error.value = reason instanceof Error ? reason.message : '大纲保存失败'
  }
}

function leaveWriting() {
  current.value = null
  turnDraft.value = ''
  outlineDraft.value = null
  notice.value = ''
  error.value = ''
}

function pauseCurrent() {
  const item = current.value
  if (item) void runWriting(() => pauseWriting(item.id), '先放在这里，回来接着写')
}

function resumeCurrent() {
  const item = current.value
  if (item) void runWriting(() => resumeWriting(item.id), '接着往下写')
}

function finishCurrent() {
  const item = current.value
  if (item) void runWriting(() => completeWriting(item.id, keepCoStory.value), '故事收笔，收进了共同角落')
}

function cancelCurrent() {
  const item = current.value
  if (item) void runWriting(() => cancelWriting(item.id), '这个故事先不写了')
}

onMounted(() => { void load() })
</script>

<template>
  <div class="panel-tab">
    <p v-if="loading" class="empty">正在翻共同创作…</p>
    <p v-else-if="error && !current" class="empty error" role="alert">{{ error }}</p>

    <template v-else-if="current">
      <button class="back" @click="leaveWriting">← 所有故事</button>
      <div class="goal-head">
        <div>
          <span class="status" :class="current.status">{{ current.status === 'completed' ? '已收笔' : current.status === 'paused' ? '暂放一下' : current.status === 'cancelled' ? '已放下' : '一起写着' }}</span>
          <h3>{{ current.title }}</h3>
          <p v-if="current.premise">开头设定：{{ current.premise }}</p>
        </div>
      </div>

      <div v-if="current.subtype && current.subtype !== 'story'" class="outline-block">
        <span class="vp-title">结构化大纲</span>
        <button class="secondary" :disabled="busy" @click="loadOutlineDraft(current.id)">生成大纲草稿</button>
        <template v-if="outlineDraft">
          <label v-for="field in outlineDraft.fields" :key="field">
            <span>{{ field }}</span>
            <textarea v-model="outlineText[field]" rows="2" placeholder="一行一条" />
          </label>
          <button class="talk" :disabled="busy" @click="saveOutline">保存大纲</button>
        </template>
      </div>

      <div class="story-turns">
        <article v-for="turn in current.turns" :key="turn.id" :class="turn.author">
          <span>{{ turn.author === 'user' ? '我' : props.personaName || '她' }}</span>
          <p>{{ turn.content }}</p>
        </article>
        <p v-if="!current.turns.length" class="empty small">故事还没有正文，写下开头第一段</p>
      </div>

      <template v-if="current.status === 'active' || current.status === 'paused'">
        <label class="writing-turn-form">
          <span>写下你的一段</span>
          <textarea v-model="turnDraft" rows="3" maxlength="2000" placeholder="接住上一段的情节，往下写两三句" />
        </label>
        <div class="notice-line"><span :class="{ error: !!error }">{{ error || notice }}</span></div>
        <div class="goal-actions writing-actions">
          <button :disabled="busy || !turnDraft.trim()" @click="submitTurn">记下这一段</button>
          <button :disabled="writingBusy || !current.turns.length" @click="askTuzhanTurn">{{ writingBusy ? '她在写…' : `请${props.personaName || '她'}续写一段` }}</button>
        </div>
        <div class="goal-actions">
          <button v-if="current.status === 'active'" :disabled="busy" @click="pauseCurrent">暂停</button>
          <button v-else :disabled="busy" @click="resumeCurrent">继续</button>
          <label class="keepsake-choice"><input v-model="keepCoStory" type="checkbox">收笔时把故事存进共同角落</label>
          <button class="finish" :disabled="busy" @click="finishCurrent">故事收笔</button>
          <button class="plain-action" :disabled="busy" @click="cancelCurrent">放下故事</button>
        </div>
      </template>
      <div v-else class="notice-line"><span :class="{ error: !!error }">{{ error || notice }}</span></div>

      <article v-if="current.story" class="summary-box"><span>共同故事</span><p>{{ current.story }}</p></article>
      <a class="goal-export" :href="exportWritingUrl(current.id)" download>导出 Markdown</a>
      <p class="fiction-note">这是一段你们共同虚构的创作；故事只留在故事里，不会变成你们现实记忆的一部分。</p>
      <ViewpointBlock :activity-id="current.id" :persona-name="props.personaName" />
    </template>

    <template v-else>
      <section class="shelf-section goal-section writing-section">
        <div class="section-title"><span>STORY RELAY</span><h3>共同创作</h3></div>
        <p class="hint">轮流各写一段，把一个虚构故事接着讲下去；故事只是故事，不会变成你们的记忆</p>
        <button v-if="!showForm" class="open-bookshelf" @click="showForm = true">开一个新故事</button>
        <div v-else class="goal-create">
          <label>
            <span>类型</span>
            <select v-model="subtype">
              <option value="story">故事</option><option value="world">世界观</option><option value="character">角色设定</option>
            </select>
          </label>
          <label><span>{{ subtype === 'story' ? '故事名' : subtype === 'world' ? '世界名' : '角色名' }}</span><input v-model="title" maxlength="120" placeholder="例如：灯塔看守人的猫"></label>
          <label><span>开头设定（可选）</span><textarea v-model="premise" rows="2" maxlength="500" placeholder="一句话设定题材或世界观" /></label>
          <div class="goal-create-actions">
            <button class="plain-action" @click="showForm = false">取消</button>
            <button class="talk" :disabled="busy || !title.trim()" @click="createWriting">开始</button>
          </div>
        </div>
        <div v-if="openWritings.length" class="activity-list goal-list">
          <button v-for="item in openWritings" :key="item.id" @click="openWriting(item)">
            <span class="format">STORY</span>
            <span><strong>{{ item.title }}</strong><small>{{ item.turns.length }} 段 · {{ item.status === 'paused' ? '暂放一下' : '一起写着' }}</small></span>
            <em>{{ item.status === 'paused' ? '继续' : '查看' }}</em>
          </button>
        </div>
        <div v-if="completedWritings.length" class="activity-list goal-list completed-goals">
          <button v-for="item in completedWritings" :key="item.id" @click="openWriting(item)">
            <span>✓</span><span><strong>{{ item.title }}</strong><small>{{ item.turns.length }} 段故事</small></span>
            <em>回看</em>
          </button>
        </div>
      </section>
    </template>
  </div>
</template>
