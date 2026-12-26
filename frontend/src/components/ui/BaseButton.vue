<script setup lang="ts">
// 原子按钮：四种形态 × 三档尺寸，loading 期间自动禁用并带 aria-busy。
// 颜色全部走语义 Token（--brand-solid / --surface-glass-* / --status-danger*），无硬编码色值。
import { computed } from 'vue'

const props = withDefaults(
  defineProps<{
    variant?: 'solid-block' | 'glass' | 'ghost' | 'danger'
    size?: 'sm' | 'md' | 'lg'
    loading?: boolean
    disabled?: boolean
    type?: 'button' | 'submit' | 'reset'
    block?: boolean
  }>(),
  { variant: 'solid-block', size: 'md', loading: false, disabled: false, type: 'button', block: false },
)

const emit = defineEmits<{ click: [event: MouseEvent] }>()

const isDisabled = computed(() => props.disabled || props.loading)

function onClick(event: MouseEvent) {
  if (isDisabled.value) {
    event.preventDefault()
    event.stopPropagation()
    return
  }
  emit('click', event)
}
</script>

<template>
  <button
    class="base-button"
    :class="[`is-${variant}`, `size-${size}`, { 'is-block': block, 'is-loading': loading }]"
    :type="type"
    :disabled="isDisabled"
    :aria-busy="loading || undefined"
    @click="onClick"
  >
    <span v-if="loading" class="spinner" aria-hidden="true" />
    <span class="label"><slot /></span>
  </button>
</template>

<style scoped>
.base-button {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: var(--space-2);
  border: 1px solid transparent;
  border-radius: var(--radius-full);
  font: inherit;
  font-weight: 600;
  line-height: 1.2;
  cursor: pointer;
  white-space: nowrap;
  transition: background-color 160ms var(--ease-out-expo), color 160ms var(--ease-out-expo),
    border-color 160ms var(--ease-out-expo), transform 120ms var(--ease-out-expo),
    box-shadow 160ms var(--ease-out-expo);
}

.base-button:active:not(:disabled) {
  transform: translateY(1px) scale(0.99);
}

.base-button:disabled {
  cursor: not-allowed;
  opacity: 0.55;
}

.size-sm {
  padding: var(--space-1) var(--space-3);
  font-size: var(--font-xs);
}
.size-md {
  padding: var(--space-2) var(--space-4);
  font-size: var(--font-sm);
}
.size-lg {
  padding: var(--space-3) var(--space-5);
  font-size: var(--font-md);
}

.is-block {
  width: 100%;
}

.is-solid-block {
  background: var(--brand-solid);
  color: var(--text-on-brand);
  box-shadow: var(--shadow-glass-sm);
}
.is-solid-block:hover:not(:disabled) {
  background: var(--brand-solid-hover);
}
.is-solid-block:active:not(:disabled) {
  background: var(--brand-solid-active);
}

.is-glass {
  background: var(--surface-glass-island);
  color: var(--text-primary);
  border-color: var(--border-glass);
  box-shadow: inset 0 1px 0 var(--glass-inner-highlight), var(--shadow-glass-sm);
}
.is-glass:hover:not(:disabled) {
  background: var(--surface-hover);
}

.is-ghost {
  background: transparent;
  color: var(--text-secondary);
  border-color: var(--border-subtle);
}
.is-ghost:hover:not(:disabled) {
  background: var(--surface-hover);
  color: var(--text-primary);
}

.is-danger {
  background: var(--status-danger-soft);
  color: var(--status-danger);
  border-color: var(--status-danger-soft);
}
.is-danger:hover:not(:disabled) {
  background: var(--status-danger-soft);
  border-color: var(--status-danger);
}

.spinner {
  width: 0.85em;
  height: 0.85em;
  border-radius: var(--radius-full);
  border: 2px solid currentColor;
  border-top-color: transparent;
  animation: spin 720ms linear infinite;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}

@media (prefers-reduced-motion: reduce) {
  .base-button {
    transition: none;
  }
  .spinner {
    animation-duration: 1600ms;
  }
}
</style>
