<script setup lang="ts">
// Phase 3 · Slice 3.4 —— 带走 / 恢复（关系包导出、恢复预览）
import { computed, ref } from 'vue'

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

const categoryLabels = {
  identity: '身份与基础信息',
  memory: '记忆与画像',
  milestones: '里程碑与日期',
  life: '日记与生活',
  tasks: '任务与约定',
  activities: '活动与作品',
  events: '事件与心事',
  knowledge: '知识库',
  conversations: '会话消息',
} as const
const exportMode = ref<'full' | 'selected'>('full')
const selected = ref<string[]>([])
const exportBusy = ref(false)
const exportError = ref('')
const canExport = computed(() => !exportBusy.value && (exportMode.value === 'full' || selected.value.length > 0))

const restoreBusy = ref(false)
const restoreNotice = ref('')
const restoreErrors = ref<string[]>([])
const restorePreview = ref<BundlePreview | null>(null)
const restoreBundle = ref<unknown>(null)
const restoreTarget = ref('')

async function onRestoreFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  restoreNotice.value = ''
  restoreErrors.value = []
  restorePreview.value = null
  restoreBundle.value = null
  if (!file) return
  restoreBusy.value = true
  try {
    restoreBundle.value = JSON.parse(await file.text())
  } catch {
    restoreErrors.value = ['文件不是有效的备份 JSON']
    return
  } finally {
    restoreBusy.value = false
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
  const bundle = restoreBundle.value
  if (!bundle || !preview?.ok || restoreBusy.value || preview.target_user_id !== restoreTarget.value.trim()) return
  restoreBusy.value = true
  try {
    if (!(await ask(
      `确定把备份里的 ${preview.total} 条记录恢复到「${preview.target_user_id}」？`,
      `将写入 ${preview.kv_exported} 项状态。只能恢复到空的人格。` +
        (preview.kv_skipped ? `另有 ${preview.kv_skipped} 项状态会跳过。` : ''),
    ))) return
    const result = await restoreRelationship(bundle, preview.target_user_id)
    restoreNotice.value = `恢复完成：共写入 ${result.total} 条记录`
    restorePreview.value = null
  } catch (reason) {
    restoreErrors.value = [reason instanceof Error ? reason.message : '恢复失败']
  } finally {
    restoreBusy.value = false
  }
}

async function runExport() {
  if (!canExport.value) return
  exportBusy.value = true
  exportError.value = ''
  try {
    const categories = exportMode.value === 'selected' ? selected.value.join(',') : undefined
    const { blob, filename } = await downloadRelationshipBundle(categories)
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = filename
    document.body.appendChild(link)
    link.click()
    link.remove()
    URL.revokeObjectURL(url)
  } catch (reason) {
    exportError.value = reason instanceof Error ? reason.message : '导出失败'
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
        <small>导出{{ props.personaName || '她' }}的关系数据</small>
        <fieldset class="bundle-options" :disabled="exportBusy" aria-label="导出范围">
          <label><input v-model="exportMode" type="radio" name="bundle-export-mode" value="full">完整备份</label>
          <label><input v-model="exportMode" type="radio" name="bundle-export-mode" value="selected">按类别导出</label>
          <div v-if="exportMode === 'selected'" class="bundle-categories">
            <label v-for="(title, key) in categoryLabels" :key="key">
              <input v-model="selected" type="checkbox" :value="key">{{ title }}
            </label>
          </div>
        </fieldset>
        <p v-if="exportMode === 'full'">包含全部 9 类数据（含会话消息），另附可迁移的情绪记忆、事件记忆、休息状态与关系张力等。</p>
        <p v-else>只导出所选类别。即使全选，也不附带额外的关系状态。若缺少关联类别，备份可能无法单独恢复。</p>
        <p v-if="exportMode === 'full' || selected.includes('knowledge')">知识库只打包文档信息和文本分块，请另存原文件。</p>
        <p class="hint small">JSON 文件为明文，请妥善保管。成本账本不导出。</p>
        <button type="button" class="export-link" :disabled="!canExport" @click="runExport">
          {{ exportBusy ? '导出中…' : exportMode === 'full' ? '导出完整备份（JSON）' : `导出所选 ${selected.length} 类（JSON）` }}
        </button>
        <p v-if="exportError" class="restore-error" role="alert">{{ exportError }}</p>
      </article>

      <article class="profile-card">
        <small>恢复</small>
        <p>选择备份文件，恢复到一个<b>空的</b>人格命名空间（例如新装好的环境里的人格 id）。</p>
        <input type="file" accept="application/json,.json" :disabled="restoreBusy" @change="onRestoreFile">
        <label class="restore-target">
          <span>目标人格 id</span>
          <input v-model="restoreTarget" placeholder="例如 assistant-main-bak" :disabled="restoreBusy"
            @input="restorePreview = null" @change="runPreview">
        </label>
        <p v-if="restorePreview?.ok" class="restore-summary">
          将写入 {{ restorePreview.total }} 条记录（另含 {{ restorePreview.kv_exported }} 项状态）
          <template v-if="restorePreview.source_user_id">，来自「{{ restorePreview.source_user_id }}」</template>
        </p>
        <p v-if="restorePreview?.kv_skipped" class="restore-summary">
          将跳过 {{ restorePreview.kv_skipped }} 项不在恢复范围内的状态。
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

<style scoped>
.bundle-options {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-2) var(--space-4);
  margin: var(--space-2) 0;
  padding: 0;
  border: 0;
  font-size: var(--font-sm);
}

.bundle-options label {
  display: inline-flex;
  align-items: center;
  gap: var(--space-1);
  cursor: pointer;
}

.bundle-categories {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(9em, 1fr));
  width: 100%;
  gap: var(--space-2);
  padding-block: var(--space-2);
  border-block: 1px solid var(--border-subtle);
}

.export-link:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
</style>
