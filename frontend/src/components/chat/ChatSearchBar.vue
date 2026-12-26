<script setup lang="ts">
// Phase 3 · Slice 3.3 —— Ctrl+F 会话内搜索条（从 ChatView 的搜索 DOM 抽离）
// 纯展示 + 事件：匹配计算与滚动定位都在 useChatSession 里（可独立单测）。
defineProps<{
  query: string
  /** 「当前命中/总命中」摘要，如 3/12；无命中时由会话层给 0/0 */
  summary: string
}>()

const emit = defineEmits<{
  (e: 'update:query', value: string): void
  (e: 'search'): void
  (e: 'jump', direction: 1 | -1): void
  (e: 'close'): void
}>()

function onInput(event: Event): void {
  emit('update:query', (event.target as HTMLInputElement).value)
  emit('search')
}
</script>

<template>
  <div class="searchbar glass-island" role="search" aria-label="在对话中查找">
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true">
      <circle cx="11" cy="11" r="7" />
      <line x1="21" y1="21" x2="16.5" y2="16.5" />
    </svg>
    <input
      class="search-input"
      :value="query"
      type="text"
      placeholder="在对话中查找…"
      aria-label="在对话中查找"
      @input="onInput"
      @keydown.enter="emit('jump', 1)"
      @keydown.esc="emit('close')"
    />
    <span class="match-sum">{{ summary }}</span>
    <button class="search-nav" title="上一个 (Shift+Enter)" aria-label="上一个匹配" @click="emit('jump', -1)">↑</button>
    <button class="search-nav" title="下一个 (Enter)" aria-label="下一个匹配" @click="emit('jump', 1)">↓</button>
    <button class="search-x" aria-label="关闭会话搜索" @click="emit('close')">✕</button>
  </div>
</template>

<style scoped>
.searchbar {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  margin: var(--space-2) var(--space-5) 0;
  padding: 6px 10px;
  border-radius: var(--radius-md);
  flex-shrink: 0;
  color: var(--text-secondary);
  z-index: 5;
}
.search-input {
  flex: 1;
  min-width: 0;
  background: transparent;
  border: none;
  outline: none;
  color: var(--text-primary);
  font: inherit;
  font-size: var(--font-sm);
}
.search-input::placeholder { color: var(--text-muted); }
.match-sum { font-size: var(--font-xs); color: var(--text-muted); white-space: nowrap; font-variant-numeric: tabular-nums; }
.search-nav,
.search-x {
  width: 26px;
  height: 26px;
  display: flex;
  align-items: center;
  justify-content: center;
  border: none;
  border-radius: var(--radius-xs);
  cursor: pointer;
  font-size: var(--font-sm);
  transition: background-color 160ms var(--ease-out-expo), color 160ms var(--ease-out-expo);
}
.search-nav { background: var(--surface-hover); color: var(--text-secondary); }
.search-nav:hover { background: var(--brand-soft); color: var(--text-brand); }
.search-x { background: none; color: var(--text-muted); }
.search-x:hover { background: var(--status-danger-soft); color: var(--status-danger); }
.search-input:focus-visible { outline: 2px solid var(--ring-focus); outline-offset: 2px; }
</style>
