<script setup lang="ts">
// Phase 3 · Slice 3.4 —— 共同清单 Tab（歌单 / 书单，可选插件能力面）
// 只在本 Tab 激活时挂载 → 只发 listLists 一个请求。
import { computed, onMounted, ref } from 'vue'

import {
  addListItem,
  cancelList,
  completeList,
  exportListUrl,
  listLists,
  pauseList,
  removeListItem,
  resumeList,
  startList,
  type ListKind,
  type SharedList,
} from '../../../api/lists'
import ViewpointBlock from '../../ViewpointBlock.vue'
import { useRecordAction } from '../../../composables/useRecordAction'

const props = defineProps<{ personaName?: string }>()

const lists = ref<SharedList[]>([])
const current = ref<SharedList | null>(null)
const showForm = ref(false)
const title = ref('')
const kind = ref<ListKind>('song')
const itemTitle = ref('')
const itemCreator = ref('')
const itemNote = ref('')
const loading = ref(false)
const { busy, error, notice, run } = useRecordAction()

/** 清单写入统一走 apply（把服务端返回的清单替换进列表） */
function runList(action: () => Promise<SharedList>, success: string) {
  return run(action, success, apply)
}

const openLists = computed(() => lists.value.filter(
  item => item.status === 'active' || item.status === 'paused',
))
const completedLists = computed(() => lists.value.filter(
  item => item.status === 'completed',
).slice(0, 4))

async function load() {
  loading.value = true
  error.value = ''
  try {
    lists.value = await listLists()
  } catch {
    error.value = '清单加载失败，请稍后再试'
  } finally {
    loading.value = false
  }
}

function apply(value: SharedList) {
  current.value = value
  lists.value = [value, ...lists.value.filter(item => item.id !== value.id)]
}

async function createList() {
  await runList(() => startList(title.value, kind.value), '清单开好了，先加第一个')
  if (!error.value) { showForm.value = false; title.value = '' }
}

function openList(item: SharedList) {
  current.value = item
  itemTitle.value = ''
  itemCreator.value = ''
  itemNote.value = ''
  notice.value = ''
  error.value = ''
}

// P2-18：await 之后按结果决定是否清空三个输入，失败时不清
async function submitItem() {
  const item = current.value
  if (!item || busy.value || !itemTitle.value.trim()) return
  const payload = { title: itemTitle.value, creator: itemCreator.value, note: itemNote.value }
  await runList(() => addListItem(item.id, payload), '加进清单了')
  if (!error.value) {
    itemTitle.value = ''
    itemCreator.value = ''
    itemNote.value = ''
  }
}

function dropItem(item: { id: number }) {
  const target = current.value
  if (target) void runList(() => removeListItem(target.id, item.id), '从清单里拿掉了')
}

function leaveList() {
  current.value = null
  notice.value = ''
  error.value = ''
}

function pauseCurrent() {
  const item = current.value
  if (item) void runList(() => pauseList(item.id), '先放在这里')
}

function resumeCurrent() {
  const item = current.value
  if (item) void runList(() => resumeList(item.id), '继续攒')
}

function finishCurrent() {
  const item = current.value
  if (item) void runList(() => completeList(item.id), '收列完成，收进了共同角落')
}

function cancelCurrent() {
  const item = current.value
  if (item) void runList(() => cancelList(item.id), '这份清单先不攒了')
}

onMounted(() => { void load() })
</script>

<template>
  <div class="panel-tab">
    <p v-if="loading" class="empty">正在翻共同清单…</p>
    <p v-else-if="error && !current" class="empty error" role="alert">{{ error }}</p>

    <template v-else-if="current">
      <button class="back" @click="leaveList">← 所有清单</button>
      <div class="goal-head">
        <div>
          <span class="status" :class="current.status">
            {{ current.status === 'completed' ? '已收列'
              : current.status === 'paused' ? '暂放一下'
              : current.status === 'cancelled' ? '已放下' : '一起攒着' }}
          </span>
          <h3>{{ current.title }}</h3>
          <p>共同{{ current.kind_label }} · {{ current.items.length }} 条</p>
        </div>
      </div>

      <div class="story-turns">
        <article v-for="item in current.items" :key="item.id" :class="item.added_by">
          <span>{{ item.added_by === 'user' ? '我' : props.personaName || '她' }}推荐</span>
          <p>
            <strong>{{ item.title }}</strong>
            <template v-if="item.creator"> · {{ item.creator }}</template>
            <template v-if="item.note"><br><small>{{ item.note }}</small></template>
          </p>
          <button
            v-if="current.status === 'active' || current.status === 'paused'"
            class="term-del item-del" :disabled="busy" @click="dropItem(item)"
          >拿掉</button>
        </article>
        <p v-if="!current.items.length" class="empty small">清单还空着，先加最想分享的那一个</p>
      </div>

      <template v-if="current.status === 'active' || current.status === 'paused'">
        <label class="writing-turn-form">
          <span>加一条</span>
          <input v-model="itemTitle" maxlength="200" placeholder="歌名 / 书名">
          <input v-model="itemCreator" maxlength="200" placeholder="歌手 / 作者（可选）">
          <textarea v-model="itemNote" rows="2" maxlength="500" placeholder="为什么想分享（可选）" />
        </label>
        <div class="notice-line"><span :class="{ error: !!error }">{{ error || notice }}</span></div>
        <div class="goal-actions writing-actions">
          <button :disabled="busy || !itemTitle.trim()" @click="submitItem">加进清单</button>
        </div>
        <div class="goal-actions">
          <button v-if="current.status === 'active'" :disabled="busy" @click="pauseCurrent">暂停</button>
          <button v-else :disabled="busy" @click="resumeCurrent">继续</button>
          <button class="finish" :disabled="busy" @click="finishCurrent">收列完成</button>
          <button class="plain-action" :disabled="busy" @click="cancelCurrent">放下清单</button>
        </div>
      </template>
      <div v-else class="notice-line"><span :class="{ error: !!error }">{{ error || notice }}</span></div>

      <article v-if="current.compiled" class="summary-box"><span>共同清单</span><p>{{ current.compiled }}</p></article>
      <a class="goal-export" :href="exportListUrl(current.id)" download>导出 Markdown</a>
      <ViewpointBlock :activity-id="current.id" :persona-name="props.personaName" />
    </template>

    <template v-else>
      <section class="shelf-section goal-section writing-section list-section">
        <div class="section-title"><span>SHARED LIST</span><h3>共同清单</h3></div>
        <p class="hint">一起攒一份歌单或书单，想分享给对方的东西都留在这里</p>
        <button v-if="!showForm" class="open-bookshelf" @click="showForm = true">攒一份清单</button>
        <div v-else class="goal-create">
          <label><span>清单名</span><input v-model="title" maxlength="120" placeholder="例如：换季歌单"></label>
          <div class="support-choice">
            <label><input v-model="kind" type="radio" value="song">歌单</label>
            <label><input v-model="kind" type="radio" value="book">书单</label>
          </div>
          <div class="goal-create-actions">
            <button class="plain-action" @click="showForm = false">取消</button>
            <button class="talk" :disabled="busy || !title.trim()" @click="createList">开始</button>
          </div>
        </div>
        <div v-if="openLists.length" class="activity-list goal-list">
          <button v-for="item in openLists" :key="item.id" @click="openList(item)">
            <span class="format">LIST</span>
            <span>
              <strong>{{ item.title }}</strong>
              <small>{{ item.kind_label }} · {{ item.items.length }} 条 · {{ item.status === 'paused' ? '暂放一下' : '一起攒着' }}</small>
            </span>
            <em>{{ item.status === 'paused' ? '继续' : '查看' }}</em>
          </button>
        </div>
        <div v-if="completedLists.length" class="activity-list goal-list completed-goals">
          <button v-for="item in completedLists" :key="item.id" @click="openList(item)">
            <span>✓</span>
            <span><strong>{{ item.title }}</strong><small>{{ item.kind_label }} · {{ item.items.length }} 条</small></span>
            <em>回看</em>
          </button>
        </div>
      </section>
    </template>
  </div>
</template>
