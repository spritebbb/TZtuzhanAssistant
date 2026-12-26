<script setup lang="ts">
// Phase 3 · Slice 3.2 —— Z-Plane 0 全视口铺底（四层景深的最底层）
// 层次：渐变骨架 → 壁纸图（可缺失）→ scrim 遮罩 → vignette 护眼层。
// 硬约束：图片加载失败必须静默隐藏（零破图）；样式只用语义 Token，无裸色值。
import { computed, ref, watch } from 'vue'

import { useShellStore } from '../../stores/shell'

const LUMA_ATTR = 'data-wallpaper-luma'
const shell = useShellStore()
const failed = ref(false)
const shown = ref(false)

const url = computed(() => shell.appearance.wallpaperUrl.trim())
const hasImage = computed(() => Boolean(url.value) && !failed.value)

// 模糊会让图片边缘透出底色（白边），按模糊半径同步放大补偿
const stageStyle = computed(() => {
  const blur = Math.min(Math.max(shell.appearance.wallpaperBlur, 0), 24)
  return { '--stage-blur': `${blur}px`, '--stage-scale': String(1 + blur / 260) }
})

watch(url, () => {
  failed.value = false
  shown.value = false
  document.documentElement.removeAttribute(LUMA_ATTR)
})

/** 离屏 16×16 采样亮度 → 根属性 data-wallpaper-luma（亮/暗底色供上层调字色） */
function sampleLuma(image: HTMLImageElement): void {
  try {
    const canvas = document.createElement('canvas')
    canvas.width = 16
    canvas.height = 16
    const context = canvas.getContext('2d', { willReadFrequently: true })
    if (!context) return
    context.drawImage(image, 0, 0, 16, 16)
    const pixels = context.getImageData(0, 0, 16, 16).data
    let total = 0
    for (let i = 0; i < pixels.length; i += 4) {
      total += 0.2126 * pixels[i] + 0.7152 * pixels[i + 1] + 0.0722 * pixels[i + 2]
    }
    const average = total / Math.max(1, pixels.length / 4)
    const luma = average >= 168 ? 'bright' : average <= 88 ? 'dim' : 'normal'
    document.documentElement.setAttribute(LUMA_ATTR, luma)
  } catch {
    // 跨域图被 canvas 污染，或环境（happy-dom/无 GPU）拿不到 2d 上下文：静默跳过采样
  }
}

function onLoad(event: Event): void {
  shown.value = true
  if (event.target instanceof HTMLImageElement) sampleLuma(event.target)
}

function onError(): void {
  // 图片 404 / 本地文件被删 / DataURL 损坏：隐藏 img，只留渐变骨架，杜绝破图
  failed.value = true
}
</script>

<template>
  <div class="wallpaper-stage" :style="stageStyle" :data-stage="shown ? 'image' : 'mesh'" aria-hidden="true">
    <div class="wallpaper-mesh" />
    <img v-if="hasImage" class="wallpaper-image" :src="url" alt="" decoding="async" draggable="false" @load="onLoad" @error="onError" />
    <div class="wallpaper-scrim" />
    <div class="wallpaper-vignette" />
  </div>
</template>

<style scoped>
.wallpaper-stage {
  /* 局部变量：模糊与缩放补偿由内联 style 覆盖，这里给无壁纸时的安全默认值 */
  --stage-blur: 0px;
  --stage-scale: 1;
  position: fixed;
  inset: 0;
  z-index: var(--z-wallpaper);
  overflow: hidden;
  pointer-events: none;
  background-color: var(--surface-canvas);
}
.wallpaper-mesh {
  position: absolute;
  inset: 0;
  background-color: var(--surface-canvas);
  background-image: var(--wallpaper-fallback-mesh);
}
.wallpaper-image {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  object-fit: cover;
  object-position: center 32%;
  transform: scale(var(--stage-scale));
  filter: blur(var(--stage-blur));
  opacity: 0;
  transition: opacity 320ms var(--ease-out-expo);
}
.wallpaper-stage[data-stage='image'] .wallpaper-image { opacity: 1; }
.wallpaper-scrim {
  position: absolute;
  inset: 0;
  background-color: var(--wallpaper-scrim-color);
  opacity: var(--wallpaper-scrim-alpha);
}
.wallpaper-vignette {
  position: absolute;
  inset: 0;
  background-image: var(--wallpaper-vignette);
}
@media (prefers-reduced-motion: reduce) { .wallpaper-image { transition: none; } }
</style>
