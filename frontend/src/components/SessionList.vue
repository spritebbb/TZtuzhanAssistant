<script setup lang="ts">
// Phase 3 · Slice 3.6 —— 归档侧栏壳（806 行 → 壳 + session/ 三个子组件 + styles/session-list.css）
// 外部契约一字未改：props(open / currentId / personaName)、emits(close-sidebar / open-settings)、
// defineExpose({ load })、根节点 <aside class="sidebar" :class="{ open }">。
// 这里只剩：拉归档与心情、搜索竞态守卫、搜索→详情的导航、挂三个子组件、底部设置入口。
import { onMounted, onUnmounted, ref } from 'vue'
import { apiFetch } from '../api'
import { listArchives, getArchive, searchArchives as apiSearchArchives, type ArchiveInfo, type Message, type ArchiveSearchResult } from '../api/sessions'
import { isImmersionMode, IMMERSION_EVENT } from '../utils/immersion'
import SessionArchiveList from './session/SessionArchiveList.vue'
import SessionMoodCard from './session/SessionMoodCard.vue'
import SessionArchiveViewer from './session/SessionArchiveViewer.vue'

const emit = defineEmits<{ (e: 'close-sidebar'): void; (e: 'open-settings'): void }>()
defineProps<{ open: boolean; currentId: string | null; personaName?: string }>()

const archives = ref<ArchiveInfo[]>([])
const viewing = ref<ArchiveInfo | null>(null)
const viewingMessages = ref<Message[]>([])
const mood = ref({ value: 60, label: '平淡', emoji: '🌱' })

// 哄好玩法：/api/meta 的负面情绪摘要（kind=委屈/生气/不安，level=mid/high）
const negativeMood = ref<{ active: boolean; kind: string; level: string }>({ active: false, kind: '', level: '' })

// 沉浸模式：隐藏心情数值/进度条（设置页可开关）
const immersion = ref(isImmersionMode())
function onImmersionChanged() {
  immersion.value = isImmersionMode()
}

// === 归档搜索 ===
const searchQuery = ref('')
const searchResult = ref<ArchiveSearchResult[]>([])
const searching = ref(false)
const searchMsg = ref('')
let searchSeq = 0

async function searchArchives() {
  const q = searchQuery.value.trim()
  if (!q) {
    searchResult.value = []
    return
  }
  // P3-49：Enter 不受按钮 disabled 保护——序号守卫丢弃过期响应，快速连搜时旧请求晚到不再覆盖新结果
  const seq = ++searchSeq
  searching.value = true
  searchMsg.value = ''
  try {
    // 后端一次 LIKE 查询命中标题 + 内容，返回摘要（标题/条数/预览），替代 N+1 式的「全量列表 + 逐个详情」
    const details = await apiSearchArchives(q)
    if (seq !== searchSeq) return
    searchResult.value = details
    searchMsg.value = details.length ? `找到 ${details.length} 个相关归档` : '未找到匹配结果'
  } catch {
    if (seq === searchSeq) searchMsg.value = '搜索失败'
  } finally {
    if (seq === searchSeq) searching.value = false
  }
}

// 搜索结果只含摘要，点进时按 id 拉完整详情
async function viewArchiveResult(d: ArchiveSearchResult) {
  const detail = await getArchive(d.id)
  if (detail) {
    viewing.value = detail
    viewingMessages.value = detail.messages
  }
  searchResult.value = []
  searchQuery.value = ''
}

async function load() {
  archives.value = await listArchives()
  await refreshMood()
}

async function refreshMood() {
  try {
    const r = await apiFetch('/api/meta')
    const d = await r.json()
    if (d.mood) mood.value = d.mood
    // 哄好玩法：负面情绪摘要（缺字段视为无）
    negativeMood.value = d.negative_mood || { active: false, kind: '', level: '' }
  } catch { /* 心情加载失败时保留默认值 */ }
}

async function viewArchive(a: ArchiveInfo) {
  viewing.value = a
  viewingMessages.value = (await getArchive(a.id))?.messages ?? []
}

function closeView() {
  viewing.value = null
  viewingMessages.value = []
}

onMounted(() => {
  load()
  window.addEventListener(IMMERSION_EVENT, onImmersionChanged)
  // 设置保存后（mood_city 等会影响心情）刷新侧栏心情，避免状态灯与能力脱节
  window.addEventListener('tztuzhan:config-saved', refreshMood)
})

onUnmounted(() => {
  window.removeEventListener('tztuzhan:config-saved', refreshMood)
  window.removeEventListener(IMMERSION_EVENT, onImmersionChanged)
})

defineExpose({ load })
</script>

<template>
  <aside class="sidebar" :class="{ open }">
    <!-- 品牌头 -->
    <div class="brand">
      <div class="brand-mark">
        <svg viewBox="0 0 40 40" class="brand-logo" width="28" height="28">
          <path d="M8 32 Q 14 22, 22 24 T 30 12" fill="none" stroke="var(--primary)" stroke-width="2.2" stroke-linecap="round"/>
          <path d="M14 22 Q 20 14, 18 6" fill="none" stroke="var(--primary-light)" stroke-width="1.8" stroke-linecap="round"/>
          <circle cx="19" cy="4" r="3.2" fill="var(--accent-light)"/><circle cx="19" cy="4" r="1.8" fill="var(--accent)"/>
          <circle cx="30" cy="11" r="2.6" fill="var(--accent-light)"/><circle cx="30" cy="11" r="1.5" fill="var(--accent)"/>
        </svg>
      </div>
      <div class="brand-copy">
        <span class="brand-name">{{ personaName || '助手' }}</span>
        <span class="brand-caption">PERSONA COMPANION</span>
      </div>
      <span class="brand-sub">归档</span>
    </div>
    <div class="sidebar-sprig" aria-hidden="true"><span></span><i></i><span></span></div>

    <!-- 归档搜索 -->
    <div class="search-box">
      <input v-model="searchQuery" type="text" placeholder="搜索归档…" class="search-input" @keyup.enter="searchArchives" />
      <button class="search-btn" :disabled="searching || !searchQuery.trim()" @click="searchArchives">
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><circle cx="11" cy="11" r="7"/><line x1="21" y1="21" x2="16.5" y2="16.5"/></svg>
      </button>
    </div>

    <!-- 搜索结果 / 历史归档（含归档重命名） -->
    <SessionArchiveList :archives="archives" :search-result="searchResult" :search-query="searchQuery"
      :search-msg="searchMsg" :viewing-id="viewing?.id ?? null"
      @select-archive="viewArchive" @select-search="viewArchiveResult" />

    <!-- 心情卡片（沉浸模式：隐藏数值与进度条，只留叙事化表达） -->
    <SessionMoodCard :mood="mood" :negative-mood="negativeMood" :immersion="immersion" />

    <!-- 底部 -->
    <div class="foot">
      <span class="foot-text">聊天记录只存在你自己的电脑上</span>
      <button class="settings-link" @click="emit('open-settings')">
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
          <circle cx="12" cy="12" r="3"/>
          <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/>
        </svg>
        设置
      </button>
    </div>

    <!-- 归档详情浮层 -->
    <SessionArchiveViewer :viewing="viewing" :messages="viewingMessages" :persona-name="personaName" @close="closeView" />
  </aside>
</template>
