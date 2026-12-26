<script setup lang="ts">
// 轻量空态：一个符号 + 一句标题 + 一句说明 + 可选操作插槽。
// 文案由调用方注入（性格化微文案在 themes/flavorPacks.ts），本组件不内置任何人设。
withDefaults(
  defineProps<{
    glyph?: string
    title: string
    description?: string
    compact?: boolean
  }>(),
  { glyph: '✦', description: '', compact: false },
)
</script>

<template>
  <div class="empty" :class="{ 'is-compact': compact }">
    <div class="empty-glyph" aria-hidden="true">{{ glyph }}</div>
    <p class="empty-title">{{ title }}</p>
    <p v-if="description" class="empty-desc">{{ description }}</p>
    <div v-if="$slots.default" class="empty-actions">
      <slot />
    </div>
  </div>
</template>

<style scoped>
.empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: var(--space-2);
  padding: var(--space-7) var(--space-4);
  text-align: center;
  color: var(--text-secondary);
}

.empty.is-compact {
  padding: var(--space-4) var(--space-3);
  gap: var(--space-1);
}

.empty-glyph {
  font-size: var(--font-xl);
  color: var(--text-muted);
}

.empty-title {
  margin: 0;
  font-size: var(--font-sm);
  font-weight: 600;
  color: var(--text-primary);
}

.empty-desc {
  margin: 0;
  font-size: var(--font-xs);
  line-height: 1.7;
  color: var(--text-muted);
  max-width: 32ch;
}

.empty-actions {
  display: flex;
  gap: var(--space-2);
  margin-top: var(--space-2);
}
</style>
