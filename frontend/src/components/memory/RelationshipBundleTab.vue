<script setup lang="ts">
// Phase 3 · Slice 3.4 —— 带走 / 恢复（关系包导出、恢复预览、阶段封存 M8）
// 只在本 Tab 激活时挂载：不打恢复预览、不探测封存，导出只是一条下载链接。
import { ref } from 'vue'

import ConfirmDialog from '../ConfirmDialog.vue'
import {
  exportRelationshipUrl,
  previewRestore,
  previewSeal,
  restoreRelationship,
  sealFileName,
  sealMemories,
  type BundlePreview,
} from '../../api/relationship'
import { useConfirmAction } from '../../composables/useConfirmAction'

const props = defineProps<{ personaName?: string }>()

const { confirmShow, confirmTitle, confirmBody, ask, settle } = useConfirmAction()

const restoreBusy = ref(false)
const restoreNotice = ref('')
const restoreErrors = ref<string[]>([])
const restorePreview = ref<BundlePreview | null>(null)
const restoreBundle = ref<unknown>(null)
const restoreFileName = ref('')
const restoreTarget = ref('')

const sealBusy = ref(false)
const sealNotice = ref('')
const sealError = ref('')
const sealLetter = ref(true)
const SEAL_OPTIONS: { key: string; label: string }[] = [
  { key: 'memory', label: '记忆与事实' },
  { key: 'life', label: '日记/纪念页/信' },
  { key: 'milestones', label: '里程碑' },
  { key: 'tasks', label: '约定' },
  { key: 'activities', label: '共同活动与产物' },
  { key: 'events', label: '真实事件' },
  { key: 'conversations', label: '聊天记录' },
  { key: 'knowledge', label: '一起读过的文档' },
]
const sealSelected = ref<string[]>(['memory', 'life', 'milestones', 'tasks', 'activities', 'events'])
const sealTotal = ref<number | null>(null)

function toggleSealCategory(key: string) {
  sealSelected.value = sealSelected.value.includes(key)
    ? sealSelected.value.filter((item) => item !== key)
    : [...sealSelected.value, key]
  sealTotal.value = null
}

async function runSealPreview() {
  sealError.value = ''
  if (!sealSelected.value.length) {
    sealTotal.value = null
    return
  }
  try {
    const preview = await previewSeal(sealSelected.value)
    sealTotal.value = Object.values(preview.counts)
      .flatMap((tables) => Object.values(tables))
      .reduce((sum, count) => sum + Number(count || 0), 0)
  } catch (exc) {
    sealError.value = exc instanceof Error ? exc.message : '封存预览失败'
  }
}

async function runSeal() {
  if (sealBusy.value) return
  sealBusy.value = true
  sealNotice.value = ''
  sealError.value = ''
  try {
    const blob = await sealMemories(sealSelected.value, sealLetter.value)
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = sealFileName(new Date().toISOString())
    link.click()
    URL.revokeObjectURL(url)
    sealNotice.value = sealLetter.value
      ? '纪念包已下载。告别信在包里，也写在下面——这段时光只是被收藏，没有被抹掉。'
      : '纪念包已下载。这段时光只是被收藏，没有被抹掉。'
  } catch (exc) {
    sealError.value = exc instanceof Error ? exc.message : '封存没有成功'
  } finally {
    sealBusy.value = false
  }
}

async function onRestoreFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  restoreNotice.value = ''
  restoreErrors.value = []
  restorePreview.value = null
  if (!file) return
  restoreFileName.value = file.name
  try {
    restoreBundle.value = JSON.parse(await file.text())
  } catch {
    restoreErrors.value = ['文件不是有效的备份 JSON']
    restoreBundle.value = null
    return
  }
  await runPreview()
}

async function runPreview() {
  if (!restoreBundle.value || !restoreTarget.value.trim()) return
  restoreBusy.value = true
  try {
    const preview = await previewRestore(restoreBundle.value, restoreTarget.value.trim())
    restorePreview.value = preview
    restoreErrors.value = preview.ok ? [] : preview.errors
  } catch (reason) {
    restorePreview.value = null
    restoreErrors.value = [reason instanceof Error ? reason.message : '预览失败']
  } finally {
    restoreBusy.value = false
  }
}

async function runRestore() {
  const preview = restorePreview.value
  if (!restoreBundle.value || !preview?.ok) return
  if (!(await ask(
    `确定把备份里的 ${preview.total} 条记录恢复到「${preview.target_user_id}」？`,
    '只能恢复到空命名空间，恢复后会覆盖该命名空间的同名状态。',
  ))) return
  restoreBusy.value = true
  try {
    const result = await restoreRelationship(restoreBundle.value, restoreTarget.value.trim())
    restoreNotice.value = `恢复完成：共写入 ${result.total} 条记录`
    restorePreview.value = null
  } catch (reason) {
    restoreErrors.value = [reason instanceof Error ? reason.message : '恢复失败']
  } finally {
    restoreBusy.value = false
  }
}
</script>

<template>
  <div class="panel-tab">
    <div class="entries">
      <p class="hint small">把这段关系打包带走，或把备份恢复到一个空的人格里；恢复前会先看到预览，确认才会写入</p>

      <article class="profile-card">
        <small>导出</small>
        <p>导出{{ props.personaName || '她' }}记住的一切：记忆、约定、共同活动、产物与事件（不含成本账本）。</p>
        <a class="export-link" :href="exportRelationshipUrl()" download>导出备份（JSON）</a>
      </article>

      <article class="profile-card">
        <small>阶段封存</small>
        <p>把想收藏的时光导出成一个纪念包（含一封告别信），<b>只导出、不删除</b>——这段关系继续在这里。</p>
        <div class="seal-picker">
          <label v-for="option in SEAL_OPTIONS" :key="option.key" class="seal-choice">
            <input
              type="checkbox" :checked="sealSelected.includes(option.key)"
              @change="toggleSealCategory(option.key)"
            >{{ option.label }}
          </label>
        </div>
        <label class="seal-choice"><input v-model="sealLetter" type="checkbox">请{{ props.personaName || '她' }}写一封告别信</label>
        <p v-if="sealTotal !== null" class="restore-summary">将收藏 {{ sealTotal }} 条真实记录</p>
        <p v-if="sealError" class="restore-error" role="alert">{{ sealError }}</p>
        <p v-if="sealNotice" class="restore-notice">{{ sealNotice }}</p>
        <div class="seal-actions">
          <button class="reset-btn" :disabled="!sealSelected.length" @click="runSealPreview">看看会收藏什么</button>
          <button class="reset-btn" :disabled="sealBusy || !sealSelected.length" @click="runSeal">
            {{ sealBusy ? '她在写信…' : '封存并下载' }}
          </button>
        </div>
      </article>

      <article class="profile-card">
        <small>恢复</small>
        <p>选择备份文件，恢复到一个<b>空的</b>人格命名空间（例如新装好的环境里的人格 id）。</p>
        <input type="file" accept="application/json,.json" @change="onRestoreFile">
        <label class="restore-target">
          <span>目标人格 id</span>
          <input v-model="restoreTarget" placeholder="例如 assistant-main-bak" @change="runPreview">
        </label>
        <p v-if="restorePreview" class="restore-summary">
          将写入 {{ restorePreview.total }} 条记录（另含 {{ restorePreview.kv_exported }} 项状态）
          <template v-if="restorePreview.source_user_id">，来自「{{ restorePreview.source_user_id }}」</template>
        </p>
        <p v-for="message in restoreErrors" :key="message" class="restore-error" role="alert">{{ message }}</p>
        <p v-if="restoreNotice" class="restore-notice">{{ restoreNotice }}</p>
        <button v-if="restorePreview?.ok" class="reset-btn" :disabled="restoreBusy" @click="runRestore">确认恢复</button>
      </article>
    </div>

    <ConfirmDialog
      :show="confirmShow" :title="confirmTitle" :body="confirmBody" danger
      @confirm="settle(true)" @cancel="settle(false)"
    />
  </div>
</template>
