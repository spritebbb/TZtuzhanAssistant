<script setup lang="ts">
// Part 2B —— 通用插件面板槽位：把后端 ``ctx.register_panel`` 登记的一块面板渲染出来。
//
// 三条硬约束（都写进实现里，不靠评审记得）：
// 1) **插件输出一律当不可信文本**：markdown 走 <pre> 纯文本渲染，绝不把插件给的
//    字符串解析成 HTML（插件能读到文件、能拼出任意字符串，把它当 HTML 就等于把
//    渲染层交给插件；一个 <img onerror> 就能在设置面板里跑脚本）。
// 2) **不轮询**：挂载拉一次，用户点「刷新」再拉一次。父面板本身是懒挂载的（切走
//    页签就卸载），这里再挂一个定时器只会多出一个「看不见还在转」的源头。
// 3) **组件零样式**：视觉全部落在 styles/settings-content.css 的 .settings-panel*，
//    色值只走语义 Token，20 套主题自动跟随。
import { computed, onMounted, ref } from 'vue'

import { apiFetch } from '../../api'
import type { components } from '../../api/generated/schema'

/** 契约形状取自 OpenAPI 生成物；error 在 404 分支是 extra，故补成可选。 */
type PanelData = components['schemas']['PluginPanelDataResponse'] & { error?: string }

const props = defineProps<{
  pluginName: string
  panelId: string
  kind: 'kv' | 'list' | 'markdown' | string
}>()

const data = ref<PanelData | null>(null)
const loading = ref(false)
const error = ref('')

const endpoint = computed(
  () => `/api/plugins/${encodeURIComponent(props.pluginName)}`
    + `/panels/${encodeURIComponent(props.panelId)}`,
)
const kvRows = computed(() => data.value?.kv ?? [])
const listRows = computed(() => data.value?.items ?? [])
const text = computed(() => data.value?.markdown ?? '')

/** 空数据判定按 kind 分流：三种形态的「空」长得不一样。 */
const empty = computed(() => {
  if (props.kind === 'kv') return kvRows.value.length === 0
  if (props.kind === 'list') return listRows.value.length === 0
  if (props.kind === 'markdown') return text.value.trim() === ''
  return true
})

async function load(): Promise<void> {
  if (loading.value) return
  loading.value = true
  try {
    const response = await apiFetch(endpoint.value)
    const body = (await response.json()) as PanelData
    if (!response.ok || !body.ok) throw new Error(body.error || '面板读取失败')
    data.value = body
    error.value = ''
  } catch (failure: unknown) {
    // 失败一律清空数据：留着上一份快照会让「刷新失败」看起来像「刷新成功」。
    data.value = null
    error.value = (failure as Error).message || String(failure)
  } finally {
    loading.value = false
  }
}

onMounted(() => { void load() })
</script>

<template>
  <section class="settings-panel" :aria-label="`插件面板：${panelId}`">
    <p v-if="loading" class="settings-hint">读取中…</p>
    <p v-else-if="error" class="settings-msg is-error" role="alert">✗ {{ error }}</p>
    <template v-else>
      <dl v-if="kind === 'kv'" class="settings-kv">
        <template v-for="(row, index) in kvRows" :key="`kv-${index}`">
          <dt>{{ row.label }}</dt>
          <dd>{{ row.value }}</dd>
        </template>
      </dl>
      <ul v-else-if="kind === 'list'" class="settings-list">
        <li v-for="(row, index) in listRows" :key="`item-${index}`" class="settings-list-item">
          <span class="settings-list-title">{{ row.title }}</span>
          <span v-if="row.subtitle" class="settings-list-subtitle">{{ row.subtitle }}</span>
          <span v-if="row.meta" class="settings-list-meta">{{ row.meta }}</span>
        </li>
      </ul>
      <pre v-else-if="kind === 'markdown'" class="settings-panel-text">{{ text }}</pre>
      <p v-if="empty" class="settings-hint">暂无数据</p>
    </template>
    <div class="settings-btn-row">
      <button type="button" class="settings-btn" :disabled="loading" @click="load">刷新</button>
    </div>
  </section>
</template>
