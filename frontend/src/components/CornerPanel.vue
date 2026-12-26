<script setup lang="ts">
// Phase 3 · Slice 3.4 —— 「我们的角落」抽屉壳（1,114 行 → 只留 Tab 编排）
// 硬护栏：打开抽屉只挂载当前 Tab。旧实现一开面板就 Promise.allSettled 并发打 6 个接口，
// 现在「共同产物」只拉产物列表，来信 / 纪念页 / 双视角 / 平行可能 / 版本各管各的。
import { ref } from 'vue'

import BaseDrawer from './ui/BaseDrawer.vue'
import BaseTabs from './ui/BaseTabs.vue'
import KeepsakeGalleryTab from './corner/KeepsakeGalleryTab.vue'
import FutureLettersTab from './corner/FutureLettersTab.vue'
import SnapshotsTab from './corner/SnapshotsTab.vue'
import DualPerspectivesTab from './corner/DualPerspectivesTab.vue'
import PossibilitiesTab from './corner/PossibilitiesTab.vue'
import VersionsTab from './corner/VersionsTab.vue'

const props = defineProps<{ show: boolean; personaName?: string }>()
const emit = defineEmits<{ (e: 'close'): void }>()

const tabs = [
  { id: 'keepsake', label: '共同产物' },
  { id: 'letters', label: '未来信件' },
  { id: 'snapshots', label: '纪念页' },
  { id: 'duals', label: '双视角' },
  { id: 'possibilities', label: '平行可能' },
  { id: 'versions', label: '不同版本' },
]

const active = ref('keepsake')
</script>

<template>
  <BaseDrawer
    :open="props.show"
    title="我们的角落"
    subtitle="这里摆的都是我们一起真实做成的事"
    width="min(560px, 94vw)"
    @close="emit('close')"
  >
    <div class="panel-tabs">
      <BaseTabs v-model="active" :tabs="tabs" aria-label="我们的角落的区块" />
    </div>

    <!-- 懒挂载：未激活的区块不创建实例，也就不会提前发请求 -->
    <KeepsakeGalleryTab v-if="active === 'keepsake'" :persona-name="props.personaName" />
    <FutureLettersTab v-else-if="active === 'letters'" :persona-name="props.personaName" />
    <SnapshotsTab v-else-if="active === 'snapshots'" />
    <DualPerspectivesTab v-else-if="active === 'duals'" />
    <PossibilitiesTab v-else-if="active === 'possibilities'" />
    <VersionsTab v-else-if="active === 'versions'" />
  </BaseDrawer>
</template>
