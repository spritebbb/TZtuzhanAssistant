<script setup lang="ts">
// 居中毛玻璃模态框壳：role=dialog + aria-modal，焦点陷阱 / Esc 关闭 / 关闭归还焦点
// 与 BaseDrawer 共用 useDialogShell；窄屏自适应（max-width 收在 100vw - 24px）保证零横向溢出。
import { computed, ref } from 'vue'
import { useDialogShell } from './useDialogShell'

const props = withDefaults(
  defineProps<{
    open: boolean
    title: string
    subtitle?: string
    maxWidth?: number | string
    closable?: boolean
    /** 标题元素的 id：给出时对话框额外用 aria-labelledby 指向它（保留旧弹窗的 id 契约） */
    titleId?: string
    /** 关闭键的无障碍名称（Slice 3.5：设置弹窗要暴露「关闭设置」而非泛化的「关闭」） */
    closeLabel?: string
  }>(),
  { maxWidth: 520, closable: true, closeLabel: '关闭' },
)

const emit = defineEmits<{ close: [] }>()

const panel = ref<HTMLElement | null>(null)
const maxWidthStyle = computed(() =>
  typeof props.maxWidth === 'number' ? `${props.maxWidth}px` : props.maxWidth,
)

useDialogShell({
  open: () => props.open,
  panel,
  close: () => emit('close'),
})
</script>

<template>
  <div v-if="open" class="modal-root">
    <div class="modal-scrim" @click="closable && emit('close')" />
    <section
      ref="panel"
      class="modal-panel glass-modal"
      role="dialog"
      aria-modal="true"
      :aria-label="title"
      :aria-labelledby="titleId || undefined"
      tabindex="-1"
      :style="{ maxWidth: maxWidthStyle }"
    >
      <header class="modal-head">
        <div class="modal-heading">
          <h2 :id="titleId || undefined" class="modal-title">{{ title }}</h2>
          <p v-if="subtitle" class="modal-subtitle">{{ subtitle }}</p>
        </div>
        <button
          v-if="closable"
          type="button"
          class="modal-close"
          :aria-label="closeLabel"
          data-autofocus
          @click="emit('close')"
        >
          ✕
        </button>
      </header>
      <div class="modal-body">
        <slot />
      </div>
      <footer v-if="$slots.footer" class="modal-foot">
        <slot name="footer" />
      </footer>
    </section>
  </div>
</template>

<style scoped>
.modal-root {
  position: fixed;
  inset: 0;
  z-index: var(--z-modal);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: var(--space-3);
}

.modal-scrim {
  position: absolute;
  inset: 0;
  background: var(--wallpaper-scrim-color);
  opacity: 0.6;
}

.modal-panel {
  position: relative;
  width: 100%;
  max-width: calc(100vw - 24px);
  max-height: calc(100vh - 48px);
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
  padding: var(--space-5);
  overflow: hidden;
  animation: modal-in 220ms var(--ease-spring);
}

.modal-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--space-3);
}

.modal-title {
  margin: 0;
  font-size: var(--font-lg);
  font-weight: 700;
  color: var(--text-primary);
}

.modal-subtitle {
  margin: var(--space-1) 0 0;
  font-size: var(--font-xs);
  color: var(--text-secondary);
}

.modal-close {
  border: none;
  background: transparent;
  color: var(--text-muted);
  font-size: var(--font-md);
  line-height: 1;
  padding: var(--space-1) var(--space-2);
  border-radius: var(--radius-xs);
  cursor: pointer;
}

.modal-close:hover {
  color: var(--text-primary);
  background: var(--surface-hover);
}

.modal-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  color: var(--text-primary);
  font-size: var(--font-sm);
  line-height: 1.7;
}

.modal-foot {
  display: flex;
  justify-content: flex-end;
  gap: var(--space-2);
  border-top: 1px solid var(--border-subtle);
  padding-top: var(--space-3);
}

@keyframes modal-in {
  from {
    transform: scale(0.96);
    opacity: 0;
  }
  to {
    transform: none;
    opacity: 1;
  }
}

@media (prefers-reduced-motion: reduce) {
  .modal-panel {
    animation: none;
  }
}
</style>
