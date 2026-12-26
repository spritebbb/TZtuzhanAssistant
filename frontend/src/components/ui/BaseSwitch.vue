<script setup lang="ts">
// 轻量开关：role=switch + aria-checked，键盘空格/回车由原生 button 语义兜底。
import { computed } from 'vue'

const props = withDefaults(
  defineProps<{
    modelValue: boolean
    label?: string
    hint?: string
    disabled?: boolean
    size?: 'sm' | 'md'
  }>(),
  { label: '', hint: '', disabled: false, size: 'md' },
)

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  change: [value: boolean]
}>()

const stateClass = computed(() => (props.modelValue ? 'is-on' : 'is-off'))

function toggle(): void {
  if (props.disabled) return
  const next = !props.modelValue
  emit('update:modelValue', next)
  emit('change', next)
}
</script>

<template>
  <div class="switch-row">
    <span v-if="label" class="switch-text">
      <span class="switch-label">{{ label }}</span>
      <span v-if="hint" class="switch-hint">{{ hint }}</span>
    </span>
    <button
      type="button"
      class="switch"
      :class="[stateClass, `size-${size}`]"
      role="switch"
      :aria-checked="modelValue"
      :aria-label="label || '开关'"
      :disabled="disabled"
      @click="toggle"
    >
      <span class="knob" aria-hidden="true" />
    </button>
  </div>
</template>

<style scoped>
.switch-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-3);
}

.switch-text {
  display: flex;
  flex-direction: column;
  gap: var(--space-1);
  text-align: left;
}

.switch-label {
  font-size: var(--font-sm);
  color: var(--text-primary);
}

.switch-hint {
  font-size: var(--font-xs);
  color: var(--text-muted);
}

.switch {
  position: relative;
  flex: none;
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-full);
  background: var(--surface-subtle);
  cursor: pointer;
  transition: background-color 180ms var(--ease-out-expo), border-color 180ms var(--ease-out-expo);
}

.switch:disabled {
  cursor: not-allowed;
  opacity: 0.5;
}

.size-sm {
  width: 34px;
  height: 18px;
}

.size-md {
  width: 44px;
  height: 24px;
}

.knob {
  position: absolute;
  top: 50%;
  left: var(--space-1);
  transform: translateY(-50%);
  border-radius: var(--radius-full);
  background: var(--text-muted);
  transition: left 180ms var(--ease-spring), background-color 180ms var(--ease-out-expo);
}

.size-sm .knob {
  width: 12px;
  height: 12px;
}

.size-md .knob {
  width: 16px;
  height: 16px;
}

.switch.is-on {
  background: var(--brand-solid);
  border-color: var(--brand-solid);
}

.switch.is-on .knob {
  background: var(--text-on-brand);
}

.size-sm.is-on .knob {
  left: 17px;
}

.size-md.is-on .knob {
  left: 23px;
}

@media (prefers-reduced-motion: reduce) {
  .switch,
  .knob {
    transition: none;
  }
}
</style>
