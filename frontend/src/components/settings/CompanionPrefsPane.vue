<script setup lang="ts">
// Phase 3 · Slice 3.5 —— 陪伴偏好分类面板
// 两块内容：① 外观与主题工坊（AppearanceWorkshop 子组件，改的是 useShellStore 里的
// 外观偏好）；② 陪伴与桌面设置（主动互动节奏 / 朗读 / 沉浸 / 桌面四件套 / 桌面感知 / 宠物）。
// 为什么外观工坊单独成文件：本片护栏要求每个 .vue <= 280 行，而工坊自己就有 10 套配色卡、
// 两枚滑块、壁纸上传与挂件形态；拆出去后两块都留在可读区间（自行补充的决策）。
import AppearanceWorkshop from './AppearanceWorkshop.vue'
import type { SettingsState } from '../../composables/useSettingsState'

const props = defineProps<{ state: SettingsState }>()
const s = props.state
</script>

<template>
  <div class="settings-pane">
    <AppearanceWorkshop />

    <h3 class="settings-group">主动互动</h3>
    <p class="settings-hint">初识阶段仍不会主动发消息；以下数值保存后立即生效。</p>
    <div class="settings-row">
      <label>新用户适应期（天）</label>
      <input v-model="s.form.value.proactive_new_user_days" type="number" aria-label="新用户适应期天数"
        min="1" max="30" step="1">
    </div>
    <div class="settings-row">
      <label>新用户静默（小时）</label>
      <input v-model="s.form.value.proactive_new_user_idle_hours" type="number" aria-label="新用户静默小时数"
        min="1" max="24" step="1">
    </div>
    <div class="settings-row">
      <label>惊喜间隔（天）</label>
      <input v-model="s.form.value.proactive_surprise_min_gap_days" type="number" aria-label="惊喜最短间隔天数"
        min="1" max="365" step="1">
    </div>
    <div class="settings-row">
      <label>惊喜概率（%）</label>
      <input v-model="s.form.value.proactive_surprise_chance_percent" type="number" aria-label="惊喜概率百分比"
        min="0" max="100" step="1">
    </div>
    <div class="settings-row">
      <label>惊喜静默（分钟）</label>
      <input v-model="s.form.value.proactive_surprise_idle_minutes" type="number" aria-label="惊喜前静默分钟数"
        min="15" max="10080" step="15">
    </div>
    <div class="settings-row">
      <label>心情城市</label>
      <input v-model="s.form.value.mood_city" type="text" aria-label="心情城市"
        :placeholder="s.config.value.mood_city || '留空不查天气'">
    </div>

    <h3 class="settings-group">语音与沉浸</h3>
    <div class="settings-row is-wide">
      <label>自动朗读回复</label>
      <input v-model="s.ttsAutoPlay.value" type="checkbox" aria-label="自动朗读回复" @change="s.onTtsAutoPlayChange">
    </div>
    <p class="settings-hint">手动朗读按钮始终显示在{{ s.displayName.value }}的消息下方；自动朗读只对新回复生效。</p>
    <div class="settings-row is-wide">
      <label>沉浸模式</label>
      <input v-model="s.immersionMode.value" type="checkbox" aria-label="沉浸模式" @change="s.onImmersionChange">
    </div>
    <p class="settings-hint">开启后界面隐藏心情数值与进度条，只留她的样子和语气；想看数字仍可打开「成长总览」。</p>

    <h3 class="settings-group">桌面感知</h3>
    <div class="settings-row is-wide">
      <label>启用桌面感知</label>
      <input v-model="s.form.value.desktop_awareness" type="checkbox" aria-label="启用桌面感知">
    </div>
    <p class="settings-hint">
      开启后她能感知你前台在大致做什么（写代码 / 浏览 / 离开），说话更有分寸。
      只识别应用类别，<b>不看窗口内容</b>，随时可关。
    </p>

    <template v-if="s.desktopAvailable">
      <h3 class="settings-group">桌面</h3>
      <div class="settings-row is-wide">
        <label>窗口置顶（不被其他窗口挡住）</label>
        <input type="checkbox" aria-label="窗口置顶" :checked="s.alwaysOnTop.value" @change="s.toggleAlwaysOnTop">
      </div>
      <div class="settings-row is-wide">
        <label>开机自启（启动后驻留托盘，不弹窗口）</label>
        <input type="checkbox" aria-label="开机自启" :checked="s.launchAtLogin.value" @change="s.toggleLaunchAtLogin">
      </div>
      <div class="settings-row">
        <label>全局召唤快捷键</label>
        <select v-model="s.mainHotkey.value" aria-label="全局召唤快捷键" @change="s.onHotkeyChange">
          <option v-for="key in s.hotkeyChoices.value" :key="key" :value="key">{{ key }}</option>
        </select>
      </div>
      <p class="settings-hint">
        任意应用里按快捷键唤起{{ s.displayName.value }}；再按一次收起。{{ s.hotkeyNote.value }}
      </p>
    </template>

    <template v-if="s.petAvailable">
      <h3 class="settings-group">桌面宠物</h3>
      <div class="settings-row is-wide">
        <label>桌面上开一只陪伴小窗（Esc 或再点一次关闭）</label>
        <input type="checkbox" aria-label="桌面宠物" :checked="s.petOn.value" @change="s.togglePet">
      </div>
    </template>
  </div>
</template>
