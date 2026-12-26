<script setup lang="ts">
// Phase 3 · Slice 3.3 —— 右下角无边框立绘挂件（取代旧版聊天列表底层的半透明立绘水印）
// 三档形态联动 appearance.widgetMode：cutout 5 档情绪透明立绘 / chibi Q 版头像 / minimized 36px 胶囊。
// 硬护栏：轻戳问候是纯前端视图态——只读 renderFlavorPack 的皮肤文案，绝不写消息流、绝不调后端。
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

import { getApiUrl } from '../../api'
import { useShellStore } from '../../stores/shell'
import { useFocusStore } from '../../stores/focus'
import { hasAppPinia } from '../../stores/piniaGuard'
import { renderFlavorPack } from '../../themes/flavorPacks'
import { resolveDefaultAppearanceForPersona } from '../../themes/themeTypes'
import { visualQuiet } from '../../state/visualState'
import type { PortraitMood } from '../../utils/portrait'

const props = withDefaults(defineProps<{
  mood?: PortraitMood
  moodLabel?: string
  personaName?: string
  /** 测试与父层降级开关：不给就看 state/visualState 与系统 prefers-reduced-motion */
  quiet?: boolean
}>(), { mood: 'lazy', moodLabel: '慵懒', personaName: '', quiet: undefined })

const emit = defineEmits<{
  (e: 'open-activity'): void
}>()

// Pinia 守卫：ChatView.test.ts 挂载时不注入 Pinia，这里必须给安全默认值而不是抛错。
const pinia = hasAppPinia()
const shell = pinia ? useShellStore() : null
const focus = pinia ? useFocusStore() : null

const widgetMode = computed(() => shell?.appearance.widgetMode ?? 'cutout')
const fullSrc = computed(() => getApiUrl(`/persona/full/${props.mood}?v=20260904b`, true))
const chibiSrc = computed(() => `${import.meta.env.BASE_URL}avatars/tuzhan-chibi-v1.png`)
const pack = computed(() => {
  const fallback = resolveDefaultAppearanceForPersona(props.personaName).flavorPack
  return renderFlavorPack(shell?.appearance.flavorPack ?? fallback, props.personaName)
})

// 轻戳问候：五档情绪各一句（皮肤层文案，不进消息流）
const wiggling = ref(false)
const greeting = ref('')
let wiggleTimer: ReturnType<typeof setTimeout> | null = null
let greetTimer: ReturnType<typeof setTimeout> | null = null
let lastPokeAt = 0

/** 420ms 弹性轻抖，1.2s 内连点不重复触发动画（问候气泡仍会刷新） */
function poke(): void {
  const now = Date.now()
  if (now - lastPokeAt > 1200) {
    lastPokeAt = now
    wiggling.value = true
    if (wiggleTimer) clearTimeout(wiggleTimer)
    wiggleTimer = setTimeout(() => { wiggling.value = false }, 420)
  }
  greeting.value = pack.value.pokeLines[props.mood]
  if (greetTimer) clearTimeout(greetTimer)
  greetTimer = setTimeout(() => { greeting.value = '' }, 2800)
}

// 专注徽章：她正在陪你计时 → 底座露 ⏱ mm:ss，点开共处时光
const focusActive = computed(() => Boolean(focus?.current))
const focusClock = computed(() => focus?.clockText ?? '')

// 安静降级：visualQuiet（后端安静/减动效）或系统 prefers-reduced-motion
const systemReduced = ref(false)
let media: MediaQueryList | null = null
function onMotionChange(): void { systemReduced.value = Boolean(media?.matches) }

onMounted(() => {
  media = window.matchMedia?.('(prefers-reduced-motion: reduce)') ?? null
  onMotionChange()
  media?.addEventListener?.('change', onMotionChange)
})

onBeforeUnmount(() => {
  media?.removeEventListener?.('change', onMotionChange)
  if (wiggleTimer) clearTimeout(wiggleTimer)
  if (greetTimer) clearTimeout(greetTimer)
})

const isQuiet = computed(() => props.quiet ?? (visualQuiet.value || systemReduced.value))
const altText = computed(() => `${props.personaName || '助手'}（${props.moodLabel}）`)
</script>

<template>
  <div
    class="corner-widget"
    :class="[`mode-${widgetMode}`, { quiet: isQuiet, wiggling }]"
    :data-mood="mood"
  >
    <transition name="greet">
      <div v-if="greeting" class="greet-bubble" role="status">{{ greeting }}</div>
    </transition>

    <button
      v-if="focusActive"
      class="focus-badge"
      :aria-label="`专注陪伴中 ${focusClock}，点开共处时光`"
      @click="emit('open-activity')"
    >⏱ {{ focusClock }}</button>

    <button class="persona" :aria-label="`轻戳${personaName || '她'}（${moodLabel}）`" @click="poke">
      <img v-if="widgetMode === 'chibi'" class="chibi" :src="chibiSrc" :alt="altText" draggable="false" />
      <img v-else-if="widgetMode === 'cutout'" class="cutout" :src="fullSrc" :alt="altText" draggable="false" />
      <span v-else class="pill" :title="altText">{{ (personaName || '她').slice(0, 1) }}</span>
    </button>
  </div>
</template>

<style scoped>
.corner-widget {
  position: absolute; right: var(--space-4); bottom: var(--space-4); z-index: var(--z-island);
  display: flex; flex-direction: column; align-items: flex-end; gap: var(--space-2); pointer-events: none;
}
.persona, .focus-badge { pointer-events: auto; }
.persona {
  border: none; background: none; padding: 0; cursor: pointer; display: flex; align-items: flex-end;
  filter: drop-shadow(var(--widget-drop-shadow));
  transition: transform 220ms var(--ease-out-expo), opacity 220ms var(--ease-out-expo);
}
.mode-cutout .persona { height: clamp(180px, 34vh, 320px); }
.mode-chibi .persona { height: clamp(96px, 16vh, 148px); }
.cutout, .chibi { height: 100%; width: auto; object-fit: contain; object-position: bottom center; }
.mode-cutout .cutout { animation: widgetBreathe 7.2s ease-in-out infinite; }
.pill {
  width: 36px; height: 36px; display: inline-flex; align-items: center; justify-content: center;
  border-radius: var(--radius-full); border: 1px solid var(--border-glass);
  background: var(--surface-glass-island); color: var(--text-brand);
  font-size: var(--font-sm); font-weight: 700;
  -webkit-backdrop-filter: blur(var(--glass-blur)); backdrop-filter: blur(var(--glass-blur));
}
.persona:hover { transform: translateY(-2px); }
.wiggling .persona { animation: widgetPoke 420ms var(--ease-spring); }
.greet-bubble {
  max-width: min(240px, 46vw); padding: var(--space-2) var(--space-3); pointer-events: none;
  border: 1px solid var(--border-glass); background: var(--surface-glass-island);
  border-radius: var(--radius-md) var(--radius-md) var(--radius-xs) var(--radius-md);
  color: var(--text-primary); font-size: var(--font-sm); line-height: 1.5; box-shadow: var(--shadow-glass-md);
}
.focus-badge {
  display: inline-flex; align-items: center; gap: 4px; padding: 3px 10px; cursor: pointer;
  border-radius: var(--radius-full); border: 1px solid var(--border-glass);
  background: var(--surface-glass-island); color: var(--text-brand);
  font: inherit; font-size: var(--font-xs); font-variant-numeric: tabular-nums;
}
.focus-badge:hover { background: var(--surface-hover); }
@keyframes widgetBreathe { 0%, 100% { transform: translateY(0); } 50% { transform: translateY(-6px); } }
@keyframes widgetPoke {
  0% { transform: scale(1) rotate(0deg); } 30% { transform: scale(1.06) rotate(-2.5deg); }
  60% { transform: scale(1.03) rotate(2deg); } 100% { transform: scale(1) rotate(0deg); }
}
.greet-enter-active, .greet-leave-active { transition: opacity 180ms var(--ease-out-expo), transform 180ms var(--ease-out-expo); }
.greet-enter-from, .greet-leave-to { opacity: 0; transform: translateY(6px); }
/* 安静降级：关掉呼吸与轻抖，只留静态立绘 */
.quiet .cutout, .quiet .persona, .quiet .wiggling .persona { animation: none; transition: none; }
.quiet .persona:hover { transform: none; }
@media (prefers-reduced-motion: reduce) { .cutout, .persona { animation: none; transition: none; } }
@media (max-width: 1080px) {
  .mode-cutout .persona { height: clamp(140px, 26vh, 240px); }
  .corner-widget { right: var(--space-2); bottom: var(--space-2); opacity: 0.9; }
}
@media (max-width: 720px) { .corner-widget { display: none; } }
</style>
