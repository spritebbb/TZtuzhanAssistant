<script setup lang="ts">
import { ref, watch } from 'vue'
import {
  deleteKnowledgeDocument,
  getImportJob,
  importKnowledgeUrl,
  listKnowledgeDocuments,
  uploadKnowledgeDocument,
  type KnowledgeDocument,
} from '../api/knowledge'

import { listPersonas, type PersonaProfile } from '../api/personas'
import { listShares, revokeShare, shareResource, type ShareItem } from '../api/shared'
import BaseDrawer from './ui/BaseDrawer.vue'

const props = defineProps<{ show: boolean; personaName?: string }>()
const emit = defineEmits<{ (e: 'close'): void }>()

const documents = ref<KnowledgeDocument[]>([])
const loading = ref(false)
const uploading = ref(false)
// L16 共享：只在用户明确点开某份文档的「分享」后才列出目标人格
const sharingDocId = ref<number | null>(null)
const shareTargets = ref<PersonaProfile[]>([])
const shares = ref<ShareItem[]>([])
const shareNote = ref('')

function docGrants(docId: number) {
  return shares.value
    .filter((s) => s.resource_type === 'kb_document' && s.resource_id === docId)
    .flatMap((s) => s.grants)
    .filter((g) => !g.revoked)
}

function isSharedTo(docId: number, personaId: string): boolean {
  return docGrants(docId).some((g) => g.grantee.endsWith(`::persona::${personaId}`))
}

async function toggleShare(doc: KnowledgeDocument) {
  shareNote.value = ''
  if (sharingDocId.value === doc.id) { sharingDocId.value = null; return }
  sharingDocId.value = doc.id
  if (!shareTargets.value.length) {
    try {
      const result = await listPersonas()
      shareTargets.value = result.personas.filter((p) => p.id !== result.active.id)
    } catch { /* 展示性内容，失败静默 */ }
  }
  try {
    shares.value = await listShares()
  } catch { /* 静默 */ }
}

async function shareTo(doc: KnowledgeDocument, persona: PersonaProfile) {
  const ok = await shareResource('kb_document', doc.id, persona.id)
  shareNote.value = ok ? `已分享给「${persona.name}」` : '分享失败，稍后再试'
  if (ok) { try { shares.value = await listShares() } catch { /* 静默 */ } }
}

async function unshare(doc: KnowledgeDocument, personaId: string) {
  const ok = await revokeShare('kb_document', doc.id, personaId)
  if (ok) { try { shares.value = await listShares() } catch { /* 静默 */ } }
}
// L01 网页导入：提交 URL 后轮询任务状态
const importUrl = ref('')
const importing = ref(false)
const error = ref('')
const notice = ref('')
const dragOver = ref(false)
const fileInput = ref<HTMLInputElement | null>(null)

function fmtSize(bytes: number): string {
  if (bytes >= 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)}MB`
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(0)}KB`
  return `${bytes}B`
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    documents.value = await listKnowledgeDocuments()
  } catch {
    error.value = '书架加载失败，请稍后再试'
  } finally {
    loading.value = false
  }
}

async function upload(file: File) {
  uploading.value = true
  error.value = ''
  notice.value = ''
  try {
    const result = await uploadKnowledgeDocument(file)
    if (!result.ok) {
      error.value = result.error || '这份她读不进去'
      return
    }
    notice.value = `《${result.document?.filename}》读完了，记成 ${result.document?.chunk_count} 段`
    await load()
  } catch {
    error.value = '上传失败，请稍后再试'
  } finally {
    uploading.value = false
  }
}

async function submitImportUrl() {
  const url = importUrl.value.trim()
  if (!url || importing.value) return
  importing.value = true
  error.value = ''
  notice.value = ''
  try {
    const job = await importKnowledgeUrl(url)
    notice.value = '她正在读这个网页，稍等一下'
    importUrl.value = ''
    void pollImportJob(job.job_id, 0)
  } catch (e) {
    error.value = e instanceof Error ? e.message : '网页导入失败'
  } finally {
    importing.value = false
  }
}

async function pollImportJob(jobId: string, tries: number) {
  if (tries > 60) {
    notice.value = ''
    error.value = '这个网页读得有点久，稍后再看看书架'
    return
  }
  try {
    const state = await getImportJob(jobId)
    if (state.status === 'succeeded') {
      notice.value = '这个网页已经收进书架了'
      await load()
      return
    }
    if (state.status === 'failed' || state.status === 'cancelled') {
      error.value = state.error || '这个网页没能读进来'
      return
    }
  } catch {
    /* 轮询失败按一次未就绪处理 */
  }
  setTimeout(() => void pollImportJob(jobId, tries + 1), 2000)
}

function onPick(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (file) void upload(file)
  input.value = ''
}

function onDrop(event: DragEvent) {
  dragOver.value = false
  const file = event.dataTransfer?.files?.[0]
  if (file) void upload(file)
}

async function remove(doc: KnowledgeDocument) {
  error.value = ''
  const ok = await deleteKnowledgeDocument(doc.id)
  if (!ok) {
    error.value = '删除失败，请稍后再试'
    return
  }
  documents.value = documents.value.filter((d) => d.id !== doc.id)
}

watch(() => props.show, (show) => { if (show) void load() }, { immediate: true })
</script>

<template>
  <BaseDrawer
    :open="props.show"
    :title="`${props.personaName || '助手'}的书架`"
    subtitle="投喂 pdf / txt / md / epub，或粘一个网页链接，她真的会读，聊到相关话题会自然提起"
    :width="480"
    @close="emit('close')"
  >
    <div class="panel-tab kb-shelf">
      <div
        class="dropzone"
        :class="{ over: dragOver, busy: uploading }"
        @click="fileInput?.click()"
        @dragover.prevent="dragOver = true"
        @dragleave="dragOver = false"
        @drop.prevent="onDrop"
      >
        <input ref="fileInput" type="file" accept=".pdf,.txt,.md,.epub" hidden @change="onPick" />
        <span v-if="uploading">她正在读，稍等…</span>
        <span v-else>点这里选文件，或直接把文件拖进来</span>
      </div>

      <div class="url-import">
        <input
          v-model="importUrl"
          type="url"
          placeholder="粘贴网页链接（https://…）"
          :disabled="importing"
          @keyup.enter="submitImportUrl"
        />
        <button :disabled="importing || !importUrl.trim()" @click="submitImportUrl">
          {{ importing ? '提交中…' : '读这个网页' }}
        </button>
      </div>

      <p v-if="notice" class="notice">{{ notice }}</p>
      <p v-if="error" class="error-text" role="alert">{{ error }}</p>

      <div class="entries">
        <p v-if="loading" class="empty">正在整理书架…</p>
        <p v-else-if="!documents.length" class="empty">书架还空着，投喂一份试试</p>
        <div v-for="doc in documents" :key="doc.id" class="doc-row">
          <span class="doc-format">{{ doc.format }}</span>
          <div class="doc-meta">
            <strong :title="doc.filename">{{ doc.filename }}</strong>
            <span class="sub">{{ doc.chunk_count }} 段 · {{ fmtSize(doc.size_bytes) }} · {{ doc.ts.slice(0, 10) }}</span>
          </div>
          <button class="delete" title="分享给其他角色" @click="toggleShare(doc)">分享</button>
          <button class="delete" title="从书架上拿掉" @click="remove(doc)">拿掉</button>
          <div v-if="sharingDocId === doc.id" class="share-row">
            <p v-if="shareNote" class="notice">{{ shareNote }}</p>
            <p v-if="!shareTargets.length" class="hint">还没有其他角色可以分享</p>
            <template v-for="target in shareTargets" :key="target.id">
              <button
                v-if="isSharedTo(doc.id, target.id)"
                class="delete"
                :aria-label="`取消分享给${target.name}`"
                @click="unshare(doc, target.id)"
              >取消分享给 {{ target.name }}</button>
              <button
                v-else
                class="delete"
                :aria-label="`分享给${target.name}`"
                @click="shareTo(doc, target)"
              >分享给 {{ target.name }}</button>
            </template>
          </div>
        </div>
      </div>
    </div>
  </BaseDrawer>
</template>
