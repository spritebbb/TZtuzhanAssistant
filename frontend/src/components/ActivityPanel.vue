<script setup lang="ts">
// Phase 3 · Slice 3.4 —— 「一起做点什么」抽屉壳（1,324 行 → 只留 Tab 编排）
// 职责只剩两件：1) 用 BaseDrawer + BaseTabs 搭毛玻璃壳；2) 按当前激活 Tab 懒挂载子组件。
// 硬护栏：打开抽屉时只挂载当前 Tab，因此只发这一个 Tab 需要的请求——
// 旧实现「一点开就并发打 6 个接口」是本次拆解要彻底消灭的问题。
// 可选插件 Tab（共创 / 清单 / 观察）受能力协商门控；单测无 Pinia 时默认全部可见。
import { computed, ref, watch } from 'vue'

import BaseDrawer from './ui/BaseDrawer.vue'
import BaseTabs from './ui/BaseTabs.vue'
import CoReadingTab from './activities/CoReadingTab.vue'
import SharedGoalsTab from './activities/SharedGoalsTab.vue'
import FocusCompanionTab from './activities/FocusCompanionTab.vue'
import CoWritingTab from './activities/plugins/CoWritingTab.vue'
import SharedListsTab from './activities/plugins/SharedListsTab.vue'
import ObservationsTab from './activities/plugins/ObservationsTab.vue'
import { useCapabilitiesStore } from '../stores/capabilities'
import { hasAppPinia } from '../stores/piniaGuard'

const props = defineProps<{ show: boolean; personaName?: string }>()
const emit = defineEmits<{
  (e: 'close'): void
  (e: 'open-bookshelf'): void
  (e: 'discuss', draft: string): void
}>()

// Pinia 守卫：单测直接 mount（没有 global.plugins）时不许抛错，也不许门控误伤
const pinia = hasAppPinia()
const caps = pinia ? useCapabilitiesStore() : null

interface ActivityTab {
  id: string
  label: string
  /** 可选插件能力面：只有能力点亮时才露出这个 Tab */
  capability?: string
}

const ALL_TABS: ActivityTab[] = [
  { id: 'reading', label: '共读' },
  { id: 'goals', label: '共同目标' },
  { id: 'focus', label: '专注陪伴' },
  { id: 'cowriting', label: '共创', capability: 'cowriting' },
  { id: 'lists', label: '共同清单', capability: 'colists' },
  { id: 'observations', label: '观察日志', capability: 'observations' },
]

const tabs = computed(() =>
  ALL_TABS
    .filter(tab => !tab.capability || !caps || caps.hasFeature(tab.capability))
    .map(({ id, label }) => ({ id, label })),
)

const active = ref('reading')

// 能力协商是异步的：当前 Tab 若被隐藏，退回首屏 Tab，不留在空壳上
watch(tabs, list => {
  if (!list.some(tab => tab.id === active.value)) active.value = list[0]?.id ?? 'reading'
})
</script>

<template>
  <BaseDrawer
    :open="props.show"
    title="一起做点什么"
    subtitle="共读、专注、写故事，也把想做成的事一步步留在这里"
    width="min(720px, 97vw)"
    @close="emit('close')"
  >
    <div class="panel-tabs">
      <BaseTabs v-model="active" :tabs="tabs" aria-label="一起做点什么的区块" />
    </div>

    <!-- 懒挂载：未激活的 Tab 连组件实例都不创建，自然不会发请求 -->
    <CoReadingTab
      v-if="active === 'reading'"
      :persona-name="props.personaName"
      @open-bookshelf="emit('open-bookshelf')"
      @discuss="draft => emit('discuss', draft)"
    />
    <SharedGoalsTab v-else-if="active === 'goals'" :persona-name="props.personaName" />
    <FocusCompanionTab v-else-if="active === 'focus'" />
    <CoWritingTab v-else-if="active === 'cowriting'" :persona-name="props.personaName" />
    <SharedListsTab v-else-if="active === 'lists'" :persona-name="props.personaName" />
    <ObservationsTab v-else-if="active === 'observations'" />
  </BaseDrawer>
</template>
