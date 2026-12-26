<script setup lang="ts">
// Phase 3 · Slice 3.5 —— 外观与主题工坊
// 硬护栏：这里只改「外观偏好」（主题预设 / 明暗 / 壁纸 / 遮罩 / 模糊 / 挂件形态 / 文案包），
// 一律经 useShellStore.setWallpaperSettings 走「范围校验 → 落盘 → 立即作用于文档」，
// 因此改动按人格独立记忆、不需要点保存，也绝不会碰后端 Prompt 或模型输出。
// 无 Pinia（孤立单测/裸挂载）时整块降级成一行提示，绝不抛错——沿用 hasAppPinia 口径。
import { computed } from 'vue'

import { hasAppPinia } from '../../stores/piniaGuard'
import { BUILTIN_WALLPAPER, builtinCharacterWallpaperForPersona, useShellStore } from '../../stores/shell'
import { FLAVOR_PACKS } from '../../themes/flavorPacks'
import { THEME_PRESETS, type ColorMode, type FlavorPackId, type ThemePresetId, type WallpaperKind, type WidgetMode } from '../../themes/themeTypes'

const pinia = hasAppPinia()
const shell = pinia ? useShellStore() : null
const appearance = computed(() => shell?.appearance ?? null)

const builder = [
  { id: 'light', label: '亮色' },
  { id: 'dark', label: '暗色' },
  { id: 'auto', label: '跟随昼夜' },
] as { id: ColorMode; label: string }[]

const wallpaperKinds = [
  { id: 'scenery', label: '实景' },
  { id: 'character', label: '角色立绘' },
  { id: 'gradient', label: '纯渐变' },
] as { id: WallpaperKind; label: string }[]

const widgetModes = [
  { id: 'cutout', label: '抠图立绘' },
  { id: 'chibi', label: 'Q 版头像' },
  { id: 'minimized', label: '收成小胶囊' },
] as { id: WidgetMode; label: string }[]

const flavorOptions = Object.values(FLAVOR_PACKS).map(pack => ({ id: pack.id, label: pack.label }))

/** 壁纸类型切换：实景回到内置图，纯渐变清空图片，角色立绘优先保留已上传图、否则按当前人格载入内置立绘 */
function setWallpaperKind(kind: WallpaperKind): void {
  if (!shell) return
  const mode = shell.appearance.colorMode === 'light' ? 'light' : 'dark'
  const current = shell.appearance.wallpaperUrl
  const keep = current.startsWith('data:') ? current : builtinCharacterWallpaperForPersona(shell.appearancePersonaName, mode)
  shell.setWallpaperSettings({
    wallpaperKind: kind,
    wallpaperUrl: kind === 'gradient' ? '' : kind === 'scenery' ? BUILTIN_WALLPAPER[mode] : keep,
    widgetMode: kind === 'character' ? 'minimized' : shell.appearance.widgetMode,
  })
}

/** 本地图片 → DataURL 绑定当前人格（不落后端，纯本机偏好） */
function onWallpaperFile(event: Event): void {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file || !shell) return
  if (!file.type.startsWith('image/')) return
  const reader = new FileReader()
  reader.onload = () => {
    const url = String(reader.result || '')
    if (url) shell?.setWallpaperSettings({ wallpaperUrl: url, wallpaperKind: 'character' })
  }
  reader.readAsDataURL(file)
}

function clearWallpaper(): void {
  shell?.setWallpaperSettings({ wallpaperUrl: '' })
}

function setScrim(event: Event): void {
  shell?.setWallpaperSettings({ wallpaperScrim: Number((event.target as HTMLInputElement).value) })
}

function setBlur(event: Event): void {
  shell?.setWallpaperSettings({ wallpaperBlur: Number((event.target as HTMLInputElement).value) })
}

function setColorMode(mode: ColorMode): void {
  shell?.setWallpaperSettings({ colorMode: mode })
}

function setPreset(id: ThemePresetId): void {
  shell?.setThemePreset(id)
}

function setWidgetMode(mode: WidgetMode): void {
  shell?.setWallpaperSettings({ widgetMode: mode })
}

function setAutoBlur(event: Event): void {
  shell?.setWallpaperSettings({ autoBlurInChat: (event.target as HTMLInputElement).checked })
}

function onFlavorChange(event: Event): void {
  const value = (event.target as HTMLSelectElement).value as FlavorPackId
  shell?.setWallpaperSettings({ flavorPack: value })
}
</script>

<template>
  <div v-if="appearance" class="settings-pane">
    <p class="settings-hint">
      外观只改变界面（配色 / 壁纸 / 挂件 / 界面微文案），不改模型输出；每个角色各记一套，换回来自动恢复。
    </p>

    <h3 class="settings-group">主题预设（10 套 · 亮暗各一版）</h3>
    <div class="settings-preset-grid" role="group" aria-label="主题预设">
      <button
        v-for="preset in THEME_PRESETS"
        :key="preset.id"
        type="button"
        class="settings-preset"
        :class="{ 'is-active': appearance.presetId === preset.id }"
        :aria-pressed="appearance.presetId === preset.id"
        :aria-label="`切换到主题 ${preset.label}`"
        @click="setPreset(preset.id)"
      >
        <span class="settings-preset-name">{{ preset.glyph }} {{ preset.label }}</span>
        <span class="settings-preset-swatches" aria-hidden="true">
          <span class="settings-preset-swatch" :style="{ backgroundColor: preset.light.brandSolid }"></span>
          <span class="settings-preset-swatch" :style="{ backgroundColor: preset.light.canvas }"></span>
          <span class="settings-preset-swatch" :style="{ backgroundColor: preset.dark.brandSolid }"></span>
          <span class="settings-preset-swatch" :style="{ backgroundColor: preset.dark.canvas }"></span>
        </span>
      </button>
    </div>

    <h3 class="settings-group">色彩模式</h3>
    <div class="settings-btn-row" role="group" aria-label="色彩模式">
      <button
        v-for="item in builder"
        :key="item.id"
        type="button"
        class="settings-btn"
        :class="{ 'is-active': appearance.colorMode === item.id }"
        :aria-pressed="appearance.colorMode === item.id"
        @click="setColorMode(item.id)"
      >{{ item.label }}</button>
    </div>
    <p class="settings-hint">「跟随昼夜」按当地时段判定：7:00–19:00 走亮色，其余走暗色。</p>

    <h3 class="settings-group">壁纸</h3>
    <div class="settings-btn-row" role="group" aria-label="壁纸模式">
      <button
        v-for="item in wallpaperKinds"
        :key="item.id"
        type="button"
        class="settings-btn"
        :class="{ 'is-active': appearance.wallpaperKind === item.id }"
        :aria-pressed="appearance.wallpaperKind === item.id"
        @click="setWallpaperKind(item.id)"
      >{{ item.label }}</button>
    </div>
    <div class="settings-wallpaper-preview">
      <img v-if="appearance.wallpaperUrl" class="settings-wallpaper-thumb" :src="appearance.wallpaperUrl" alt="当前壁纸预览">
      <span v-else class="settings-hint">当前没有图片，只用渐变底（最省显存）。</span>
      <button v-if="appearance.wallpaperUrl" type="button" class="settings-btn" @click="clearWallpaper">清除图片</button>
    </div>
    <div class="settings-row is-wide">
      <label>换成自己的图</label>
      <input type="file" accept="image/*" aria-label="上传本地壁纸" @change="onWallpaperFile">
    </div>

    <div class="settings-slider">
      <div class="settings-slider-head">
        <label for="settings-scrim">遮罩浓度（字迹清晰度）</label>
        <output for="settings-scrim">{{ appearance.wallpaperScrim.toFixed(2) }}</output>
      </div>
      <input
        id="settings-scrim" type="range" min="0.15" max="0.78" step="0.01"
        aria-label="壁纸遮罩浓度" :value="appearance.wallpaperScrim" @input="setScrim"
      >
    </div>
    <div class="settings-slider">
      <div class="settings-slider-head">
        <label for="settings-blur">壁纸模糊程度</label>
        <output for="settings-blur">{{ appearance.wallpaperBlur }}px</output>
      </div>
      <input
        id="settings-blur" type="range" min="0" max="24" step="1"
        aria-label="壁纸模糊程度" :value="appearance.wallpaperBlur" @input="setBlur"
      >
    </div>
    <div class="settings-row is-wide">
      <label>对话区自动微焦（壁纸在聊天时自动淡一点）</label>
      <input type="checkbox" aria-label="对话区自动微焦" :checked="appearance.autoBlurInChat" @change="setAutoBlur">
    </div>

    <h3 class="settings-group">右下角角色挂件</h3>
    <div class="settings-btn-row" role="group" aria-label="挂件形态">
      <button
        v-for="item in widgetModes"
        :key="item.id"
        type="button"
        class="settings-btn"
        :class="{ 'is-active': appearance.widgetMode === item.id }"
        :aria-pressed="appearance.widgetMode === item.id"
        @click="setWidgetMode(item.id)"
      >{{ item.label }}</button>
    </div>
    <p class="settings-hint">立绘最容易和桌宠头像撞脸；嫌挡就收成 Q 版或最小化胶囊。</p>

    <h3 class="settings-group">性格微文案包</h3>
    <div class="settings-row is-wide">
      <label>界面上说给你听的那几句话</label>
      <select :value="appearance.flavorPack" aria-label="性格微文案包" @change="onFlavorChange">
        <option v-for="item in flavorOptions" :key="item.id" :value="item.id">{{ item.label }}</option>
      </select>
    </div>
    <p class="settings-hint">只换界面上的话术风格，不影响模型怎么说话、也不写进对话记录。</p>
  </div>

  <p v-else class="settings-hint">当前环境没有挂载状态层，外观工坊不可用。</p>
</template>
