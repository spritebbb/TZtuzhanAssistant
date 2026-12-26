<script setup lang="ts">
// Phase 3 · Slice 3.4 —— 「记住的事」抽屉壳（722 行 → 只留 Tab 编排）
// 按当前激活 Tab 懒加载对应接口：事实 / 了解她 / 反馈记录 / 带走与恢复互不牵连，
// 打开抽屉只看事实时，她的画像、互动偏好、备份预览都不会被提前拉取。
import { computed, ref } from 'vue'

import BaseDrawer from './ui/BaseDrawer.vue'
import BaseTabs from './ui/BaseTabs.vue'
import FactsTableTab from './memory/FactsTableTab.vue'
import HerUnderstandingTab from './memory/HerUnderstandingTab.vue'
import RelationshipBundleTab from './memory/RelationshipBundleTab.vue'

const props = defineProps<{ show: boolean; personaName?: string }>()
const emit = defineEmits<{ (e: 'close'): void }>()

const displayName = computed(() => props.personaName || '助手')

const tabs = computed(() => [
  { id: 'facts', label: '她记住的' },
  { id: 'profile', label: `了解${displayName.value}` },
  { id: 'feedback', label: '反馈记录' },
  { id: 'bundle', label: '带走 / 恢复' },
])

const active = ref('facts')
</script>

<template>
  <BaseDrawer
    :open="props.show"
    :title="`${displayName}记住的事`"
    subtitle="她记错的可以改、可以删——改动立刻生效，下次聊天她就按新的记。"
    :width="540"
    @close="emit('close')"
  >
    <div class="panel-tabs">
      <BaseTabs v-model="active" :tabs="tabs" aria-label="记忆面板的区块" />
    </div>

    <!-- 懒挂载：只有当前 Tab 的接口会被请求 -->
    <FactsTableTab v-if="active === 'facts'" :persona-name="props.personaName" />
    <HerUnderstandingTab
      v-else-if="active === 'profile'"
      key="profile"
      section="profile"
      :persona-name="props.personaName"
    />
    <HerUnderstandingTab
      v-else-if="active === 'feedback'"
      key="feedback"
      section="feedback"
      :persona-name="props.personaName"
    />
    <RelationshipBundleTab v-else-if="active === 'bundle'" :persona-name="props.personaName" />
  </BaseDrawer>
</template>
