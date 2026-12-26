<script setup lang="ts">
// Phase 3 · Slice 3.4 —— 共读的三方观点编辑 + 阅读地图（从 ActivityPanel 拆出）
// 谁挂载谁请求：本组件只在共读进行中（active/paused）出现，因此阅读地图与书签
// 的这一串接口只会在「真的在读一本书」时发出，不会跟着抽屉一起打。
import { computed, ref, watch } from 'vue'

import {
  finishSegment,
  getBookmarkDraft,
  getReadingMap,
  saveBookmark,
  saveReadingViewpoint,
  type ReadingActivity,
  type ReadingMap,
  type ViewpointRole,
} from '../../api/activities'

const props = defineProps<{ activity: ReadingActivity; personaName?: string }>()
const emit = defineEmits<{ (e: 'update:user-view', value: string): void }>()

const readingMap = ref<ReadingMap | null>(null)
const bookmarkDraftText = ref('')
const drafts = ref<Record<ViewpointRole, string>>({ user: '', tuzhan: '', shared: '' })
const busy = ref(false)
const error = ref('')
const notice = ref('')

const roles = computed(() => [
  { role: 'user' as const, label: '我的看法', placeholder: '这一段你自己怎么看，记下来就是你的' },
  {
    role: 'tuzhan' as const,
    label: `${props.personaName || '她'}的看法`,
    placeholder: '她刚才聊到的角度，用她的话记一句',
  },
  { role: 'shared' as const, label: '共同结论', placeholder: '你们都点头的那一句' },
])

/** 当前段落对应的服务端观点（已读完的书统一看最后一段） */
function serverViewpoint(role: ViewpointRole): string {
  const item = props.activity
  const position = item.status === 'completed' ? -1 : item.position
  return (item.viewpoints ?? []).find(
    entry => entry.role === role && entry.position === position,
  )?.content ?? ''
}

function syncDrafts() {
  for (const role of ['user', 'tuzhan', 'shared'] as ViewpointRole[]) {
    drafts.value[role] = serverViewpoint(role)
  }
  emit('update:user-view', drafts.value.user)
}

watch(
  () => [props.activity.id, props.activity.status, props.activity.position],
  () => { syncDrafts(); void loadMap() },
  { immediate: true },
)

async function loadMap() {
  try {
    readingMap.value = await getReadingMap(props.activity.id)
  } catch {
    // 阅读地图是增强项：读不到就整块隐藏，不阻塞共读主流程
    readingMap.value = null
  }
}

async function markSegmentRead(index: number, hash: string) {
  busy.value = true
  error.value = ''
  try {
    readingMap.value = await finishSegment(props.activity.id, index, hash)
    notice.value = '这一段读完了，下一段已经打开'
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '完成这一段失败'
  } finally {
    busy.value = false
  }
}

async function draftBookmark(segmentId: number) {
  busy.value = true
  error.value = ''
  try {
    const draft = await getBookmarkDraft(props.activity.id, segmentId)
    bookmarkDraftText.value = draft.user_view || draft.excerpt
    notice.value = '草稿已生成，改完再确认'
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '草稿生成失败'
  } finally {
    busy.value = false
  }
}

async function confirmBookmark(segmentId: number) {
  busy.value = true
  error.value = ''
  try {
    await saveBookmark(props.activity.id, segmentId, { user_view: bookmarkDraftText.value })
    readingMap.value = await getReadingMap(props.activity.id)
    bookmarkDraftText.value = ''
    notice.value = '书签已收好'
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '书签保存失败'
  } finally {
    busy.value = false
  }
}

// P2-18 同款坑：await 后按结果决定是否清稿，失败时用户刚写的话不能丢
async function saveViewpoints() {
  if (busy.value) return
  const changed = roles.value.filter(
    view => drafts.value[view.role].trim() !== serverViewpoint(view.role),
  )
  if (!changed.length) return
  busy.value = true
  error.value = ''
  notice.value = ''
  try {
    for (const view of changed) {
      await saveReadingViewpoint(props.activity.id, view.role, drafts.value[view.role])
    }
    notice.value = '这段的看法记下了'
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '这次没有记上，再试一次'
  } finally {
    busy.value = false
  }
}

function onDraftInput(role: ViewpointRole) {
  if (role === 'user') emit('update:user-view', drafts.value.user)
}
</script>

<template>
  <div class="viewpoint-editor">
    <section v-if="readingMap && readingMap.total" class="reading-map">
      <div class="map-head">
        <span>阅读地图</span>
        <small>读完 {{ readingMap.read_count }} / {{ readingMap.total }} 段 · 确认书签 {{ readingMap.confirmed_bookmarks }}</small>
      </div>
      <ul>
        <li v-for="seg in readingMap.segments" :key="seg.id" :class="seg.status">
          <span class="seg-title">{{ seg.title }}</span>
          <span class="seg-state">
            {{ seg.status === 'read' ? '已读'
              : seg.status === 'current' ? '当前'
              : seg.status === 'legacy_position' ? '旧位置' : '未解锁' }}
          </span>
          <button
            v-if="seg.status === 'current' && props.activity.status !== 'completed'"
            :disabled="busy"
            @click="markSegmentRead(seg.segment_index, seg.source_hash)"
          >读完这段</button>
          <template v-if="seg.status === 'current' || seg.status === 'read'">
            <button class="ghost" :disabled="busy" @click="draftBookmark(seg.id)">生成草稿</button>
            <input
              v-if="seg.status === 'current'"
              v-model="bookmarkDraftText"
              class="draft-input"
              maxlength="600"
              placeholder="这一段的看法，确认后收好"
            >
            <button
              v-if="seg.status === 'current' && bookmarkDraftText"
              :disabled="busy"
              @click="confirmBookmark(seg.id)"
            >确认书签</button>
            <em v-if="seg.bookmark && seg.bookmark.status === 'confirmed'">已确认</em>
          </template>
        </li>
      </ul>
    </section>

    <div class="viewpoints">
      <span class="vp-title">这一段，各自的看法</span>
      <label v-for="view in roles" :key="view.role">
        <span>{{ view.label }}</span>
        <textarea
          v-model="drafts[view.role]"
          rows="2"
          maxlength="2000"
          :placeholder="view.placeholder"
          @input="onDraftInput(view.role)"
        />
      </label>
      <button class="secondary" :disabled="busy" @click="saveViewpoints">记下我们的看法</button>
    </div>

    <p v-if="notice || error" class="editor-notice" :class="{ error: !!error }">{{ error || notice }}</p>
  </div>
</template>
