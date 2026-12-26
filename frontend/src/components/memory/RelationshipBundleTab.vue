<script setup lang="ts">
// Phase 3 · Slice 3.4 —— 带走 / 恢复（关系包导出、恢复预览）
// 只在本 Tab 激活时挂载：不打恢复预览，导出只是一条下载链接。
import { ref } from 'vue'

import ConfirmDialog from '../ConfirmDialog.vue'
import {
  downloadRelationshipBundle,
  previewRestore,
  restoreRelationship,
  type BundlePreview,
} from '../../api/relationship'
import { useConfirmAction } from '../../composables/useConfirmAction'

const props = defineProps<{ personaName?: string }>()

const { confirmShow, confirmTitle, confirmBody, ask, settle } = useConfirmAction()

const exportBusy = ref(false)
const restoreBusy = ref(false)
const restoreNotice = ref('')
const restoreErrors = ref<string[]>([])
const restorePreview = ref<BundlePreview | null>(null)
const restoreBundle = ref<unknown>(null)
const restoreFileName = ref('')
const restoreTarget = ref('')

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
async function runExport() {
  if (exportBusy.value) return
  exportBusy.value = true
  restoreErrors.value = []
  try {
    const { blob, filename } = await downloadRelationshipBundle()
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = filename
    document.body.appendChild(link)
    link.click()
    link.remove()
    URL.revokeObjectURL(url)
  } catch (reason) {
    restoreErrors.value = [reason instanceof Error ? reason.message : '导出失败']
  } finally {
    exportBusy.value = false
  }
}
</script>

<template>
  <div class="panel-tab">
    <div class="entries">
      <p class="hint small">把这段关系打包带走，或将备份恢复到一个空的人格里。确认预览后才会写入。</p>

      <article class="profile-card">
        <small>导出</small>
        <p>导出{{ props.personaName || '她' }}的记忆、约定、共同活动、产物与事件。知识库只打包文档信息和文本分块，请另存原文件。成本账本不导出。</p>
        <button type="button" class="export-link" :disabled="exportBusy" @click="runExport">
          {{ exportBusy ? '导出中…' : '导出备份（JSON）' }}
        </button>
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
        <p v-if="restorePreview?.documents_without_originals" class="restore-summary">
          其中 {{ restorePreview.documents_without_originals }} 份知识库文档仅恢复文档信息和文本分块，不会关联原文件。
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
