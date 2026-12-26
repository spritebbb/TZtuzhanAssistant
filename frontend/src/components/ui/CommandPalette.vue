<script setup lang="ts">
// Ctrl+K 命令面板：输入实时过滤 / ↑↓ 选择 / Enter 执行 / Esc 关闭。
// 保留 role=dialog + aria-label="命令面板"（可被 ariaLabel 覆盖以兼容旧 E2E）。
import { computed, ref, watch } from 'vue'
import { useDialogShell } from './useDialogShell'

/** 一条命令：label / hint / keywords / group 都参与搜索匹配 */
type CommandItem = { id: string; label: string; hint?: string; keywords?: string[]; group?: string; disabled?: boolean }

const props = withDefaults(
  defineProps<{
    open: boolean
    items: CommandItem[]
    recentIds?: string[]
    ariaLabel?: string
    placeholder?: string
    emptyText?: string
  }>(),
  { recentIds: () => [], ariaLabel: '命令面板', placeholder: '输入命令或关键词…', emptyText: '没有匹配的命令' },
)

const emit = defineEmits<{ select: [id: string, item: CommandItem]; close: [] }>()

const panel = ref<HTMLElement | null>(null)
const query = ref('')
const activeIndex = ref(0)

useDialogShell({ open: () => props.open, panel, close: () => emit('close') })

const matched = computed(() => {
  const keyword = query.value.trim().toLowerCase()
  const usable = props.items.filter(item => !item.disabled)
  if (!keyword) return usable
  return usable.filter(item =>
    [item.label, item.hint ?? '', ...(item.keywords ?? []), item.group ?? ''].join(' ').toLowerCase().includes(keyword),
  )
})

const recent = computed(() => props.recentIds ?? [])

// 无输入时把最近用过的命令提到最前面，其余保持原顺序
const ordered = computed(() => {
  if (query.value.trim() || !recent.value.length) return matched.value
  const recentSet = new Set(recent.value)
  const head = recent.value
    .map(id => matched.value.find(item => item.id === id))
    .filter((item): item is CommandItem => Boolean(item))
  return [...head, ...matched.value.filter(item => !recentSet.has(item.id))]
})

function isRecent(item: CommandItem): boolean {
  return !query.value.trim() && recent.value.includes(item.id)
}

watch([() => props.open, query], () => { activeIndex.value = 0 })
watch(matched, () => { if (activeIndex.value >= ordered.value.length) activeIndex.value = 0 })

function run(item: CommandItem | undefined): void {
  if (!item || item.disabled) return
  emit('select', item.id, item)
  emit('close')
}

function onKeydown(event: KeyboardEvent): void {
  const total = ordered.value.length
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault()
    if (!total) return
    const delta = event.key === 'ArrowDown' ? 1 : -1
    activeIndex.value = (((activeIndex.value + delta) % total) + total) % total
    return
  }
  if (event.key === 'Enter') {
    event.preventDefault()
    run(ordered.value[activeIndex.value])
  }
}
</script>

<template>
  <div v-if="open" class="cp-root">
    <div class="cp-scrim" @click="emit('close')" />
    <section ref="panel" class="cp-panel glass-modal" role="dialog" aria-modal="true" :aria-label="ariaLabel" tabindex="-1">
      <input
        v-model="query"
        class="cp-input"
        type="text"
        data-autofocus
        :placeholder="placeholder"
        aria-label="搜索命令"
        @keydown="onKeydown"
      />
      <ul v-if="ordered.length" class="cp-list" role="listbox" :aria-label="ariaLabel">
        <li
          v-for="(item, index) in ordered"
          :key="item.id"
          class="cp-item"
          :class="{ 'is-active': index === activeIndex, 'is-recent': isRecent(item) }"
          role="option"
          :aria-selected="index === activeIndex"
          @mouseenter="activeIndex = index"
          @click="run(item)"
        >
          <span class="cp-label">{{ item.label }}</span>
          <span v-if="item.hint" class="cp-hint">{{ item.hint }}</span>
        </li>
      </ul>
      <p v-else class="cp-empty">{{ emptyText }}</p>
    </section>
  </div>
</template>

<style scoped>
.cp-root {
  position: fixed;
  inset: 0;
  z-index: var(--z-popover);
  display: flex;
  justify-content: center;
  padding: var(--space-7) var(--space-3) var(--space-3);
}
.cp-scrim {
  position: absolute;
  inset: 0;
  background: var(--wallpaper-scrim-color);
  opacity: 0.6;
}
.cp-panel {
  position: relative;
  width: 100%;
  max-width: min(560px, calc(100vw - 24px));
  max-height: 70vh;
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  padding: var(--space-3);
  overflow: hidden;
  animation: cp-in 180ms var(--ease-out-expo);
}
.cp-input {
  width: 100%;
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  background: var(--surface-subtle);
  color: var(--text-primary);
  font: inherit;
  font-size: var(--font-sm);
  padding: var(--space-2) var(--space-3);
}
.cp-input::placeholder {
  color: var(--text-muted);
}
.cp-list {
  margin: 0;
  padding: 0;
  list-style: none;
  overflow-y: auto;
  flex: 1;
  min-height: 0;
}
.cp-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-3);
  padding: var(--space-2) var(--space-3);
  border-radius: var(--radius-sm);
  color: var(--text-primary);
  font-size: var(--font-sm);
  cursor: pointer;
}
.cp-item.is-active {
  background: var(--brand-soft);
  color: var(--text-brand);
}
.cp-item.is-recent .cp-label::before {
  content: '⟲';
  margin-right: var(--space-1);
  color: var(--text-muted);
}
.cp-hint {
  font-size: var(--font-xs);
  color: var(--text-muted);
}
.cp-empty {
  margin: 0;
  padding: var(--space-4);
  text-align: center;
  font-size: var(--font-xs);
  color: var(--text-muted);
}
@keyframes cp-in {
  from { transform: translateY(calc(var(--space-3) * -1)); opacity: 0; }
  to { transform: none; opacity: 1; }
}
@media (prefers-reduced-motion: reduce) {
  .cp-panel { animation: none; }
}
</style>
