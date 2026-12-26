<script setup lang="ts">
// Phase 3 · Slice 3.2 —— 浮层总机（Slice 3.5 起 SettingsPanel 也改为懒挂载）
// 重型业务面板全部 defineAsyncComponent 懒加载，且只在 activeDrawer 命中时才挂载（首屏不跑面板代码）。
// Slice 3.5：SettingsPanel 的加载已改为「onMounted 且 show 为真」+「watch(show) false→true」双路径，
// 因此它也能以 v-if + show=true 首次挂载，不必再常驻。
// 例外只剩 PersonaSwitcher：它的 load() 只监听 show 的 false→true，随 v-if 以 show=true
// 首次挂载会拿到空数据，故保持「常驻挂载 + 懒加载代码」。
import { computed, defineAsyncComponent, nextTick, watch } from 'vue'

import CommandPalette from '../ui/CommandPalette.vue'
import LockScreen from '../LockScreen.vue'
import ResetAccountModal from './ResetAccountModal.vue'
import { activeDialog, focusFirst } from '../../utils/dialogFocus'
import { useShellStore, type CommandEntry, type DrawerId } from '../../stores/shell'
import { useCapabilitiesStore } from '../../stores/capabilities'
import { usePersonaStore } from '../../stores/persona'

const props = defineProps<{ commands: CommandEntry[] }>()

const SettingsPanel = defineAsyncComponent(() => import('../SettingsPanel.vue'))
const FirstRunWizard = defineAsyncComponent(() => import('../FirstRunWizard.vue'))
const AgentPanel = defineAsyncComponent(() => import('../AgentPanel.vue'))
const DiaryPanel = defineAsyncComponent(() => import('../DiaryPanel.vue'))
const KnowledgePanel = defineAsyncComponent(() => import('../KnowledgePanel.vue'))
const MemoryPanel = defineAsyncComponent(() => import('../MemoryPanel.vue'))
const CornerPanel = defineAsyncComponent(() => import('../CornerPanel.vue'))
const UsagePanel = defineAsyncComponent(() => import('../UsagePanel.vue'))
const TavernPanel = defineAsyncComponent(() => import('../TavernPanel.vue'))
const DashboardPanel = defineAsyncComponent(() => import('../DashboardPanel.vue'))
const ActivityPanel = defineAsyncComponent(() => import('../ActivityPanel.vue'))
const PersonaSwitcher = defineAsyncComponent(() => import('../PersonaSwitcher.vue'))

const shell = useShellStore()
const caps = useCapabilitiesStore()
const persona = usePersonaStore()

const paletteItems = computed(() => props.commands.filter(entry => !entry.feature || caps.hasFeature(entry.feature)))
const paletteOpen = computed(() => shell.activeDrawer === 'command')

// 全局浮层焦点编排（原 App.vue 的职责）：浮层打开时记录触发元素并聚焦对话框首项，关闭后把焦点还回去。
// 自带 useDialogShell 的壳（命令台/BaseModal）会再聚焦一次，语义相同且幂等。
let focusBefore: HTMLElement | null = null
watch(
  () => shell.activeDrawer,
  async (next, previous) => {
    if (next && !previous) {
      focusBefore = document.activeElement instanceof HTMLElement ? document.activeElement : null
      await nextTick()
      focusFirst(activeDialog())
    } else if (!next && previous) {
      await nextTick()
      focusBefore?.focus()
      focusBefore = null
    }
  },
  { flush: 'post' },
)

// 命令面板先 emit('select') 再 emit('close')：目标浮层必须等 close 之后再开，否则会被随即的 close 关掉
let pendingDrawer: DrawerId | null = null

function runCommand(id: string): void {
  if (id === 'archive') {
    void persona.archiveNow()
    return
  }
  if (id === 'theme') {
    shell.toggleColorMode()
    void persona.syncColorModeToPersona()
    return
  }
  if (id === 'motion') {
    void persona.toggleMotion()
    return
  }
  pendingDrawer = id as DrawerId
}

function onPaletteClose(): void {
  const next = pendingDrawer
  pendingDrawer = null
  if (next) shell.openDrawer(next)
  else shell.closeDrawer()
}
</script>

<template>
  <SettingsPanel v-if="shell.activeDrawer === 'settings'" :show="true" :persona-name="persona.activePersona.name"
    @close="shell.closeDrawer()" @request-reset="shell.openDrawer('reset')" />
  <PersonaSwitcher :show="shell.activeDrawer === 'persona'" :disabled="persona.generating"
    @close="shell.closeDrawer()" @switched="persona.switchPersona" />
  <FirstRunWizard v-if="shell.wizardOpen" :show="shell.wizardOpen" :persona-name="persona.activePersona.name"
    @close="shell.wizardOpen = false" />
  <AgentPanel v-if="shell.activeDrawer === 'agent'" :show="true" :persona-name="persona.activePersona.name" @close="shell.closeDrawer()" />
  <DiaryPanel v-if="shell.activeDrawer === 'diary'" :show="true" :persona-name="persona.activePersona.name" @close="shell.closeDrawer()" />
  <KnowledgePanel v-if="shell.activeDrawer === 'knowledge'" :show="true" :persona-name="persona.activePersona.name" @close="shell.closeDrawer()" />
  <MemoryPanel v-if="shell.activeDrawer === 'memory'" :show="true" :persona-name="persona.activePersona.name" @close="shell.closeDrawer()" />
  <CornerPanel v-if="shell.activeDrawer === 'corner'" :show="true" :persona-name="persona.activePersona.name" @close="shell.closeDrawer()" />
  <UsagePanel v-if="shell.activeDrawer === 'usage'" :show="true" :persona-name="persona.activePersona.name" @close="shell.closeDrawer()" />
  <TavernPanel v-if="shell.activeDrawer === 'tavern'" :show="true" :persona-name="persona.activePersona.name" @close="shell.closeDrawer()" />
  <DashboardPanel v-if="shell.activeDrawer === 'dashboard'" :show="true" @close="shell.closeDrawer()" />
  <ActivityPanel v-if="shell.activeDrawer === 'activity'" :show="true" :persona-name="persona.activePersona.name"
    @close="shell.closeDrawer()" @open-bookshelf="shell.openDrawer('knowledge')" @discuss="persona.discuss" />

  <CommandPalette :open="paletteOpen" :items="paletteItems" aria-label="更多功能" placeholder="日记、书架、设置…"
    empty-text="没有匹配的功能" @select="runCommand" @close="onPaletteClose" />

  <ResetAccountModal />

  <LockScreen v-if="shell.lockScreenOpen" :persona-name="persona.activePersona.name"
    @unlocked="shell.onUnlocked()" @status="shell.applyLockState($event.state)" />
</template>
