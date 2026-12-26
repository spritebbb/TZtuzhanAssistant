<script setup lang="ts">
// 无障碍 Tab 栏：role=tablist / role=tab + roving tabindex，
// 支持 ArrowLeft / ArrowRight / Home / End 键盘切换（自动跳过 disabled 项，首尾环绕）。
import { nextTick, ref } from 'vue'

const props = withDefaults(
  defineProps<{
    tabs: { id: string; label: string; badge?: string | number; disabled?: boolean }[]
    modelValue: string
    ariaLabel?: string
  }>(),
  { ariaLabel: '分区切换' },
)

const emit = defineEmits<{
  'update:modelValue': [value: string]
  change: [value: string]
}>()

const buttons = ref<HTMLButtonElement[]>([])

function setButton(el: unknown, index: number) {
  if (el instanceof HTMLButtonElement) buttons.value[index] = el
}

function isEnabled(index: number): boolean {
  return !props.tabs[index]?.disabled
}

function select(index: number, focus = false): void {
  const tab = props.tabs[index]
  if (!tab || tab.disabled) return
  if (focus) void nextTick(() => buttons.value[index]?.focus())
  if (tab.id === props.modelValue) return
  emit('update:modelValue', tab.id)
  emit('change', tab.id)
}

function step(from: number, delta: number): number {
  const total = props.tabs.length
  if (!total) return -1
  for (let offset = 1; offset <= total; offset += 1) {
    const index = (((from + delta * offset) % total) + total) % total
    if (isEnabled(index)) return index
  }
  return -1
}

function edge(mode: 'first' | 'last'): number {
  const total = props.tabs.length
  if (mode === 'first') {
    for (let i = 0; i < total; i += 1) if (isEnabled(i)) return i
    return -1
  }
  for (let i = total - 1; i >= 0; i -= 1) if (isEnabled(i)) return i
  return -1
}

function onKeydown(event: KeyboardEvent): void {
  const current = props.tabs.findIndex(tab => tab.id === props.modelValue)
  const base = current >= 0 ? current : 0
  let target = -1
  switch (event.key) {
    case 'ArrowRight':
    case 'ArrowDown':
      target = step(base, 1)
      break
    case 'ArrowLeft':
    case 'ArrowUp':
      target = step(base, -1)
      break
    case 'Home':
      target = edge('first')
      break
    case 'End':
      target = edge('last')
      break
    default:
      return
  }
  if (target < 0) return
  event.preventDefault()
  select(target, true)
}
</script>

<template>
  <div class="tabs" role="tablist" :aria-label="ariaLabel" @keydown="onKeydown">
    <button
      v-for="(tab, index) in tabs"
      :key="tab.id"
      :ref="el => setButton(el, index)"
      type="button"
      role="tab"
      class="tab"
      :class="{ 'is-active': tab.id === modelValue }"
      :aria-selected="tab.id === modelValue"
      :tabindex="tab.id === modelValue ? 0 : -1"
      :disabled="tab.disabled"
      @click="select(index)"
    >
      <span class="tab-label">{{ tab.label }}</span>
      <span v-if="tab.badge !== undefined && tab.badge !== ''" class="tab-badge">{{ tab.badge }}</span>
    </button>
  </div>
</template>

<style scoped>
.tabs {
  display: flex;
  align-items: center;
  gap: var(--space-1);
  padding: var(--space-1);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-full);
  background: var(--surface-subtle);
  overflow-x: auto;
  scrollbar-width: none;
}

.tabs::-webkit-scrollbar {
  display: none;
}

.tab {
  display: inline-flex;
  align-items: center;
  gap: var(--space-1);
  border: 1px solid transparent;
  border-radius: var(--radius-full);
  background: transparent;
  color: var(--text-secondary);
  font: inherit;
  font-size: var(--font-xs);
  font-weight: 600;
  padding: var(--space-1) var(--space-3);
  cursor: pointer;
  white-space: nowrap;
  transition: background-color 160ms var(--ease-out-expo), color 160ms var(--ease-out-expo);
}

.tab:hover:not(:disabled) {
  background: var(--surface-hover);
  color: var(--text-primary);
}

.tab:disabled {
  cursor: not-allowed;
  opacity: 0.5;
}

.tab.is-active {
  background: var(--brand-solid);
  color: var(--text-on-brand);
  border-color: var(--brand-solid);
}

.tab-badge {
  min-width: 1.35em;
  padding: 0 var(--space-1);
  border-radius: var(--radius-full);
  background: var(--brand-soft);
  color: var(--text-brand);
  font-size: var(--font-xs);
  text-align: center;
}

.tab.is-active .tab-badge {
  background: var(--surface-glass-island);
  color: var(--brand-solid);
}

@media (prefers-reduced-motion: reduce) {
  .tab {
    transition: none;
  }
}
</style>
