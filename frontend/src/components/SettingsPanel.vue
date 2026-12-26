<script setup lang="ts">
// Phase 3 · Slice 3.5 —— 设置弹窗（1,128 行 → 双栏 5 分类壳，只留编排）
// 职责只剩三件：1) 用 BaseModal 搭毛玻璃弹窗壳；2) 分类导航（宽屏左侧导轨 / 窄屏顶部
// 横向分段，同一份 DOM 靠 CSS 折叠）；3) 按激活分类懒挂载面板——切走的面板直接卸载，
// 于是扩展页的 /api/plugins 轮询、诊断页的审计日志请求都只在用户真的看那一页时才发生。
// 共享状态（配置表单 / 备份 / 加密 / 桌面四件套）在 composables/useSettingsState.ts，
// 面板之间切换不会丢掉正在编辑的字段。
import { ref } from 'vue'

import BaseButton from './ui/BaseButton.vue'
import BaseModal from './ui/BaseModal.vue'
import CompanionPrefsPane from './settings/CompanionPrefsPane.vue'
import DataSecurityPane from './settings/DataSecurityPane.vue'
import DiagnosticsPane from './settings/DiagnosticsPane.vue'
import ExtensionsPane from './settings/ExtensionsPane.vue'
import ModelConfigPane from './settings/ModelConfigPane.vue'
import { useSettingsState } from '../composables/useSettingsState'

const props = defineProps<{ show: boolean; personaName?: string }>()
const emit = defineEmits<{ (e: 'close'): void; (e: 'request-reset'): void }>()

const state = useSettingsState(props)

interface SettingsTab { id: string; label: string; short: string; glyph: string }

// 默认停在「模型配置」：打开设置第一眼就能看到并改「对话模型 API 地址」。
// short 是窄屏横向导航用的两字简称（360px 视口下全称放不下，宁可自己滚也不撑破弹窗）。
const TABS: SettingsTab[] = [
  { id: 'model', label: '模型配置', short: '模型', glyph: '🧠' },
  { id: 'companion', label: '陪伴与外观', short: '外观', glyph: '🌿' },
  { id: 'security', label: '数据与安全', short: '安全', glyph: '🛡' },
  { id: 'extensions', label: '扩展', short: '扩展', glyph: '🧩' },
  { id: 'diagnostics', label: '诊断', short: '诊断', glyph: '📊' },
]

const active = ref('model')
</script>

<template>
  <BaseModal
    :open="props.show"
    title="设置"
    subtitle="模型、外观、数据与扩展都在这里；每类只在你打开时加载"
    class="settings"
    close-label="关闭设置"
    :max-width="760"
    @close="emit('close')"
  >
    <p v-if="state.panelLoadError.value" class="settings-hint" role="alert">{{ state.panelLoadError.value }}</p>

    <div class="settings-shell">
      <nav class="settings-nav" role="tablist" aria-label="设置分类">
        <button
          v-for="tab in TABS"
          :key="tab.id"
          type="button"
          role="tab"
          class="settings-tab"
          :class="{ 'is-active': active === tab.id }"
          :aria-label="tab.label"
          :aria-selected="active === tab.id"
          :tabindex="active === tab.id ? 0 : -1"
          @click="active = tab.id"
        >
          <span class="settings-tab-glyph" aria-hidden="true">{{ tab.glyph }}</span>
          <span class="settings-tab-label">{{ tab.label }}</span>
          <span class="settings-tab-short" aria-hidden="true">{{ tab.short }}</span>
        </button>
      </nav>

      <div class="settings-panes">
        <ModelConfigPane v-if="active === 'model'" :state="state" />
        <CompanionPrefsPane v-else-if="active === 'companion'" :state="state" />
        <DataSecurityPane
          v-else-if="active === 'security'" :state="state"
          @request-reset="emit('request-reset')"
        />
        <ExtensionsPane v-else-if="active === 'extensions'" :persona-name="props.personaName" />
        <DiagnosticsPane v-else-if="active === 'diagnostics'" />
      </div>
    </div>

    <template #footer>
      <template v-if="active === 'extensions' || active === 'diagnostics'">
        <BaseButton variant="ghost" size="md" @click="emit('close')">关闭</BaseButton>
      </template>
      <template v-else>
        <span v-if="state.saveOk.value" class="settings-hint settings-foot-hint" role="status">✓ 已保存</span>
        <span v-else-if="state.saveNote.value" class="settings-hint settings-foot-hint">{{ state.saveNote.value }}</span>
        <BaseButton variant="ghost" size="md" :disabled="state.saving.value" @click="emit('close')">取消</BaseButton>
        <BaseButton size="md" :loading="state.saving.value" @click="state.save">
          {{ state.saving.value ? '保存中…' : '保存' }}
        </BaseButton>
      </template>
    </template>
  </BaseModal>
</template>
