<script setup lang="ts">
// Phase 3 · Slice 3.6 —— 归档列表层：搜索结果 + 历史归档 + 归档重命名（NP-03）
// 只管「列表怎么显示、怎么改名」；拉数据、开详情由壳 SessionList.vue 负责。
import { nextTick, ref } from 'vue'
import { renameSession, type ArchiveInfo, type ArchiveSearchResult } from '../../api/sessions'

defineProps<{
  archives: ArchiveInfo[]
  searchResult: ArchiveSearchResult[]
  searchQuery: string
  searchMsg: string
  viewingId: string | null
}>()

const emit = defineEmits<{
  (e: 'select-archive', a: ArchiveInfo): void
  (e: 'select-search', d: ArchiveSearchResult): void
  (e: 'renamed', id: string, title: string): void
}>()

/** 搜索高亮：先整体转义用户输入（防 XSS），再插入高亮标记 */
function highlightText(text: string, q: string): string {
  if (!q || !text) return escapeHtml(text || '')
  const idx = text.toLowerCase().indexOf(q.toLowerCase())
  if (idx === -1) return escapeHtml(text)
  return (
    escapeHtml(text.slice(0, idx)) +
    '⟨' + escapeHtml(text.slice(idx, idx + q.length)) + '⟩' +
    escapeHtml(text.slice(idx + q.length))
  )
}

function escapeHtml(s: string): string {
  return s
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

// === 归档重命名（NP-03：自动命名撞车后的可导航性兜底）===
const renamingId = ref<string | null>(null)
const renameDraft = ref('')
const renameMsg = ref('')

function startRename(a: ArchiveInfo) {
  renamingId.value = a.id
  renameDraft.value = a.title
  renameMsg.value = ''
  void nextTick(() => {
    const el = document.querySelector<HTMLInputElement>('.rename-input')
    el?.focus()
    el?.select()
  })
}

function cancelRename() {
  renamingId.value = null
  renameDraft.value = ''
}

async function saveRename(a: ArchiveInfo) {
  const title = renameDraft.value.trim()
  if (!title) {
    renameMsg.value = '标题不能为空'
    return
  }
  try {
    if (!(await renameSession(a.id, title))) {
      renameMsg.value = '保存失败：该归档不存在'
      return
    }
    a.title = title
    emit('renamed', a.id, title)
    cancelRename()
  } catch {
    renameMsg.value = '保存失败，稍后再试'
  }
}
</script>

<template>
  <!-- 搜索结果 -->
  <div v-if="searchResult.length > 0" class="slist">
    <div class="list-header">
      <span class="list-title">搜索结果</span>
      <span class="list-hint">{{ searchMsg }}</span>
    </div>
    <div
      v-for="d in searchResult"
      :key="d.id"
      class="sitem"
      @click="emit('select-search', d)"
    >
      <span class="t" v-html="highlightText(d.title, searchQuery)"></span>
      <span class="meta">{{ d.message_count }} 条</span>
      <span v-if="d.preview" class="sitem-preview">{{ d.preview }}</span>
    </div>
  </div>

  <!-- 历史归档 -->
  <template v-else>
    <div class="list-header">
      <span class="list-title">历史归档</span>
      <span class="list-hint">会话结束后自动归档</span>
    </div>
    <div class="slist">
      <div v-if="!archives.length" class="sitem empty">（还没有归档记录）</div>
      <div
        v-for="a in archives"
        :key="a.id"
        class="sitem"
        :class="{ active: viewingId === a.id }"
        @click="emit('select-archive', a)"
      >
        <template v-if="renamingId === a.id">
          <input
            v-model="renameDraft"
            class="rename-input"
            aria-label="重命名归档"
            maxlength="60"
            @click.stop
            @keydown.enter.prevent="saveRename(a)"
            @keydown.esc.prevent="cancelRename"
          />
          <button class="rename-btn" aria-label="保存重命名" title="保存" @click.stop="saveRename(a)">✓</button>
          <button class="rename-btn" aria-label="取消重命名" title="取消" @click.stop="cancelRename">✕</button>
        </template>
        <template v-else>
          <span class="t">{{ a.title }}</span>
          <span class="meta">{{ a.message_count }} 条</span>
          <button class="rename-btn rename-start" aria-label="重命名归档" title="重命名" @click.stop="startRename(a)">✎</button>
        </template>
      </div>
    </div>
  </template>

  <div v-if="renameMsg" class="search-note">{{ renameMsg }}</div>
  <div v-if="searchMsg && !searchResult.length" class="search-note">{{ searchMsg }}</div>
</template>
