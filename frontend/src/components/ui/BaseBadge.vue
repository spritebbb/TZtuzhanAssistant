<script setup lang="ts">
// 轻量徽标：语义色调走 --brand-soft / --status-*，不写死颜色。
import { computed } from 'vue'

const props = withDefaults(
  defineProps<{
    tone?: 'neutral' | 'brand' | 'ok' | 'warn' | 'danger'
    size?: 'sm' | 'md'
    dot?: boolean
  }>(),
  { tone: 'neutral', size: 'sm', dot: false },
)

const classes = computed(() => [`tone-${props.tone}`, `size-${props.size}`])
</script>

<template>
  <span class="badge" :class="classes">
    <span v-if="dot" class="badge-dot" aria-hidden="true" />
    <slot />
  </span>
</template>

<style scoped>
.badge {
  display: inline-flex;
  align-items: center;
  gap: var(--space-1);
  border-radius: var(--radius-full);
  border: 1px solid transparent;
  font-weight: 600;
  line-height: 1.4;
  white-space: nowrap;
}

.size-sm {
  padding: 0 var(--space-2);
  font-size: var(--font-xs);
}

.size-md {
  padding: var(--space-1) var(--space-3);
  font-size: var(--font-sm);
}

.badge-dot {
  width: 6px;
  height: 6px;
  border-radius: var(--radius-full);
  background: currentColor;
}

.tone-neutral {
  background: var(--surface-subtle);
  border-color: var(--border-subtle);
  color: var(--text-secondary);
}

.tone-brand {
  background: var(--brand-soft);
  border-color: var(--brand-soft);
  color: var(--text-brand);
}

.tone-ok {
  background: var(--status-ok-soft);
  border-color: var(--status-ok-soft);
  color: var(--status-ok);
}

.tone-warn {
  background: var(--status-warn-soft);
  border-color: var(--status-warn-soft);
  color: var(--status-warn);
}

.tone-danger {
  background: var(--status-danger-soft);
  border-color: var(--status-danger-soft);
  color: var(--status-danger);
}
</style>
