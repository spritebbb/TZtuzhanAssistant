<script setup lang="ts">
// Phase 3 · Slice 3.3 —— 空会话欢迎引导区（从 ChatView 的 .empty 卡抽离）
// 性格化标题来自 renderFlavorPack（纯前端皮肤文案）；三枚灵感胶囊只预填草稿，
// 绝不自动发送——「说什么」的决定权必须在用户手里。
import { computed } from 'vue'
import Portrait from '../Portrait.vue'
import { renderFlavorPack } from '../../themes/flavorPacks'
import { resolveDefaultAppearanceForPersona, type FlavorPackId } from '../../themes/themeTypes'

const props = defineProps<{ personaName?: string; flavorPackId?: FlavorPackId }>()
const emit = defineEmits<{ (e: 'prefill', draft: string): void }>()

const pack = computed(() => {
  const id = props.flavorPackId ?? resolveDefaultAppearanceForPersona(props.personaName ?? '').flavorPack
  return renderFlavorPack(id, props.personaName)
})

/** 三枚导流胶囊：标签与预填草稿一一对应（ChatView.test NP-04 逐条断言文案与落值） */
const CHIPS: ReadonlyArray<{ label: string; draft: string }> = [
  { label: '你会什么？', draft: '新手教程' },
  { label: '帮我记住一件事', draft: '记住：我喜欢' },
  { label: '查天气', draft: '帮我查一下今天襄阳的天气' },
]
</script>

<template>
  <div class="empty">
    <div class="empty-card glass-island">
      <div class="empty-portrait">
        <div class="empty-halo" aria-hidden="true"></div>
        <div class="empty-avatar"><Portrait :size="108" /></div>
      </div>
      <div class="eyebrow"><span aria-hidden="true"></span>此刻也在这里</div>
      <div class="t">{{ pack.welcomeTitle }}</div>
      <div class="t-sub">我是{{ personaName || '你的助手' }}。说说看？</div>
      <div class="t-hint">你说过的话她都记着——关系是攒出来的，别急。</div>
      <div class="chips">
        <button
          v-for="(chip, i) in CHIPS"
          :key="chip.label"
          class="hint-chip"
          :title="pack.inspirationChips[i] || chip.label"
          @click="emit('prefill', chip.draft)"
        >{{ chip.label }}</button>
      </div>
      <div class="hint-more">想自己逛 → 更多 → 能力演示</div>
    </div>
  </div>
</template>

<style scoped>
.empty { flex: 1; display: flex; align-items: center; justify-content: center; padding: var(--space-5) 0; }
.empty-card {
  display: flex; flex-direction: column; align-items: center; gap: var(--space-2);
  position: relative; overflow: hidden; border-radius: var(--radius-xl);
  padding: 32px 48px 28px; max-width: 490px; text-align: center;
  animation: welcomeIn 320ms var(--ease-spring) both;
}
.empty-portrait { position: relative; display: flex; align-items: center; justify-content: center; margin-bottom: var(--space-2); }
.empty-halo {
  position: absolute; width: 172px; height: 172px; border-radius: var(--radius-full); filter: blur(6px);
  background-image: radial-gradient(circle, var(--brand-soft) 0%, transparent 70%); pointer-events: none;
}
.empty-avatar { position: relative; }
.empty-avatar :deep(.portrait-wrap) {
  border-radius: var(--radius-full); border: 2px solid var(--border-glass); box-shadow: var(--widget-drop-shadow);
}
.eyebrow { display: inline-flex; align-items: center; gap: 6px; color: var(--text-brand); font-size: var(--font-xs); letter-spacing: 0.14em; }
.eyebrow span { width: 18px; height: 1px; background-color: currentColor; opacity: 0.7; }
.t { font-size: var(--font-xl); color: var(--text-primary); font-weight: 700; line-height: 1.5; }
.t-sub { font-size: var(--font-md); color: var(--text-secondary); line-height: 1.7; max-width: 320px; }
.t-hint { font-size: var(--font-sm); color: var(--text-muted); }
.hint-more { font-size: var(--font-xs); color: var(--text-muted); opacity: 0.9; }
.chips { display: flex; gap: var(--space-2); flex-wrap: wrap; justify-content: center; margin-top: var(--space-2); }
.hint-chip {
  font: inherit; font-size: var(--font-sm); padding: 7px 14px; border-radius: var(--radius-full);
  border: 1px solid var(--border-subtle); background: var(--surface-subtle); color: var(--text-secondary);
  cursor: pointer; transition: transform 180ms var(--ease-out-expo), color 180ms var(--ease-out-expo), background-color 180ms var(--ease-out-expo);
}
.hint-chip:hover { border-color: var(--ring-focus); color: var(--text-brand); background: var(--brand-soft); transform: translateY(-1px); }
@keyframes welcomeIn { from { opacity: 0; transform: translateY(10px) scale(0.985); } to { opacity: 1; transform: none; } }
@media (prefers-reduced-motion: reduce) { .empty-card { animation: none; } .hint-chip { transition: none; } }
</style>
