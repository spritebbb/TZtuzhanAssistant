<script setup lang="ts">
// 右侧高透毛玻璃抽屉壳：role=dialog + aria-modal，复用 utils/dialogFocus 的
// 打开自动聚焦 / Tab 焦点陷阱 / Esc 关闭 / 关闭后把焦点还给触发元素。
import { computed, ref } from 'vue'
import { useDialogShell } from './useDialogShell'

const props = withDefaults(
  defineProps<{
    open: boolean
    title: string
    subtitle?: string
    width?: number | string
  }>(),
  { width: 420 },
)

const emit = defineEmits<{ close: [] }>()

const panel = ref<HTMLElement | null>(null)
const widthStyle = computed(() => (typeof props.width === 'number' ? `${props.width}px` : props.width))

useDialogShell({
  open: () => props.open,
  panel,
  close: () => emit('close'),
})
</script>

<template>
  <div v-if="open" class="drawer-root">
    <div class="drawer-scrim" @click="emit('close')" />
    <aside
      ref="panel"
      class="drawer-panel glass-drawer"
      role="dialog"
      aria-modal="true"
      :aria-label="title"
      tabindex="-1"
      :style="{ width: widthStyle }"
    >
      <header class="drawer-head">
        <div class="drawer-heading">
          <h2 class="drawer-title">{{ title }}</h2>
          <p v-if="subtitle" class="drawer-subtitle">{{ subtitle }}</p>
        </div>
        <button type="button" class="drawer-close" aria-label="关闭" data-autofocus @click="emit('close')">
          ✕
        </button>
      </header>
      <div class="drawer-body">
        <slot />
      </div>
      <footer v-if="$slots.footer" class="drawer-foot">
        <slot name="footer" />
      </footer>
    </aside>
  </div>
</template>

<style scoped>
.drawer-root {
  position: fixed;
  inset: 0;
  z-index: var(--z-drawer);
  display: flex;
  justify-content: flex-end;
}

.drawer-scrim {
  position: absolute;
  inset: 0;
  background: var(--wallpaper-scrim-color);
  opacity: 0.55;
}

.drawer-panel {
  position: relative;
  display: flex;
  flex-direction: column;
  max-width: calc(100vw - var(--space-6));
  height: 100%;
  padding: var(--space-5);
  gap: var(--space-4);
  overflow: hidden;
  animation: drawer-in 260ms var(--ease-out-expo);
}

.drawer-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--space-3);
}

.drawer-title {
  margin: 0;
  font-size: var(--font-lg);
  font-weight: 700;
  color: var(--text-primary);
}

.drawer-subtitle {
  margin: var(--space-1) 0 0;
  font-size: var(--font-xs);
  color: var(--text-secondary);
}

.drawer-close {
  border: none;
  background: transparent;
  color: var(--text-muted);
  font-size: var(--font-md);
  line-height: 1;
  padding: var(--space-1) var(--space-2);
  border-radius: var(--radius-xs);
  cursor: pointer;
}

.drawer-close:hover {
  color: var(--text-primary);
  background: var(--surface-hover);
}

.drawer-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  color: var(--text-primary);
}

.drawer-foot {
  display: flex;
  justify-content: flex-end;
  gap: var(--space-2);
  border-top: 1px solid var(--border-subtle);
  padding-top: var(--space-3);
}

@keyframes drawer-in {
  from {
    transform: translateX(var(--space-6));
    opacity: 0;
  }
  to {
    transform: none;
    opacity: 1;
  }
}

@media (prefers-reduced-motion: reduce) {
  .drawer-panel {
    animation: none;
  }
}
</style>
