<script setup lang="ts">
// 微内核插件基建 Slice 3 —— 插件自描述配置表单（4 种控件：boolean / string / number / select）
// 状态隔离（本片最容易写坏的一点）：父组件 ExtensionsPane 每 10 秒轮询 /api/plugins，
// plugins 数组整份替换 → 传下来的 schema 引用也跟着变。所以本组件把「用户在改什么」记在
// dirtyKeys 里：schema 换引用只补写用户没碰过的 key，绝不重置 dirty 的 key；服务端值只在 onMounted / 换插件 / 保存成功时拉取，绝不跟着 props 变化重拉（那正是会冲掉草稿的动作）。
import { computed, onMounted, reactive, ref, watch } from 'vue'

import { apiFetch } from '../../api'
import type { components } from '../../api/generated/schema'

/** manifest 里 config_schema 的一项（后端 loader.normalize_config_schema 已规范化）。 */
export interface PluginConfigField {
  key: string
  type: 'boolean' | 'string' | 'number' | 'select'
  label?: string
  description?: string
  default?: unknown
  secret?: boolean
  options?: { value: string | number | boolean; label: string }[]
  min?: number
  max?: number
  step?: number
  max_length?: number
}

/* 契约形状一律取自 OpenAPI 生成物，前端不另写一份「差不多」的类型 */
type ConfigResponse = components['schemas']['PluginConfigResponse'] & { error?: string }
type ConfigUpdate = components['schemas']['PluginConfigUpdate']

const props = defineProps<{
  pluginName: string
  schema: PluginConfigField[]
}>()

const serverValues = ref<Record<string, unknown>>({})
const defaults = ref<Record<string, unknown>>({})
const draft = reactive<Record<string, unknown>>({})
const dirtyKeys = ref<Set<string>>(new Set())
const loading = ref(false)
const saving = ref(false)
const invalid = ref(false)
const msg = ref('')
const isError = ref(false)

const endpoint = computed(() => `/api/plugins/${encodeURIComponent(props.pluginName)}/config`)
const dirtyCount = computed(() => dirtyKeys.value.size)

function fieldId(field: PluginConfigField): string {
  return `plugin-config-${props.pluginName}-${field.key}`
}

function secretConfigured(field: PluginConfigField): boolean {
  return Boolean(field.secret && serverValues.value[field.key])
}

/** 模板里只取 string | number（unknown 不能直接塞进 input 的 value）。 */
function shown(field: PluginConfigField): string | number {
  const value = draft[field.key]
  return typeof value === 'string' || typeof value === 'number' ? value : ''
}

/** 铺值：服务端已存值优先，缺的退回默认值；dirty 的 key 一概不覆盖。 */
function fill(): void {
  for (const field of props.schema) {
    if (dirtyKeys.value.has(field.key)) continue
    if (field.secret) {
      draft[field.key] = ''
      continue
    }
    const value = field.key in serverValues.value
      ? serverValues.value[field.key] : (defaults.value[field.key] ?? field.default)
    if (value !== undefined) draft[field.key] = value
  }
}

/** 用一份后端返回（GET 或 PUT）整体接管状态：值、默认值、脏标记一起收敛。 */
function apply(body: ConfigResponse): void {
  serverValues.value = body.values ?? {}
  defaults.value = body.defaults ?? {}
  dirtyKeys.value = new Set()
  invalid.value = false
  fill()
}

async function load(): Promise<void> {
  loading.value = true
  try {
    const response = await apiFetch(endpoint.value)
    const body = (await response.json()) as ConfigResponse
    if (!response.ok || !body.ok) throw new Error(body.error || '配置读取失败')
    apply(body)
    msg.value = ''
    isError.value = false
  } catch (error: unknown) {
    msg.value = '✗ ' + ((error as Error).message || error)
    isError.value = true
  } finally {
    loading.value = false
  }
}

onMounted(() => { void load() })
// 换插件才重新拉服务端值；同一个插件的 schema 换引用（10 秒轮询）只补新键
watch(() => props.pluginName, () => { void load() })
watch(() => props.schema, fill)

function mark(field: PluginConfigField, value: unknown): void {
  draft[field.key] = value
  dirtyKeys.value = new Set(dirtyKeys.value).add(field.key)
  invalid.value = false
  msg.value = ''
  isError.value = false
}

/** checkbox 读 checked，文本框读 value：两条入口共用一个 dirty 记账函数。 */
function onInput(field: PluginConfigField, event: Event): void {
  const target = event.target as HTMLInputElement
  mark(field, target.type === 'checkbox' ? target.checked : target.value)
}

function onSelect(field: PluginConfigField, event: Event): void {
  const raw = (event.target as HTMLSelectElement).value
  const hit = (field.options ?? []).find(option => String(option.value) === raw)
  mark(field, hit ? hit.value : raw)
}

/** 数字项前端先挡一道：空值与 NaN / Infinity 一律不写进 draft，也不让它提交。 */
function onNumber(field: PluginConfigField, event: Event): void {
  const raw = (event.target as HTMLInputElement).value
  const parsed = Number(raw)
  if (raw.trim() === '' || !Number.isFinite(parsed)) {
    invalid.value = true
    isError.value = true
    msg.value = `✗ ${field.label || field.key} 需要填写有效数字，未提交`
    return
  }
  mark(field, parsed)
}

async function save(): Promise<void> {
  if (dirtyCount.value === 0 || saving.value) return
  if (invalid.value) {
    isError.value = true
    msg.value = '✗ 有字段填写不合法，已拦下未提交'
    return
  }
  const values: Record<string, unknown> = {}
  for (const key of dirtyKeys.value) values[key] = draft[key]
  const payload: ConfigUpdate = { values }
  saving.value = true
  try {
    const response = await apiFetch(endpoint.value, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
    const body = (await response.json()) as ConfigResponse
    if (!response.ok || !body.ok) throw new Error(body.error || '保存失败')
    apply(body)
    msg.value = '✓ 已保存'
    isError.value = false
  } catch (error: unknown) {
    msg.value = '✗ ' + ((error as Error).message || error)
    isError.value = true
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <section class="settings-config" :aria-label="`${pluginName} 的配置`">
    <p v-if="loading" class="settings-hint">读取配置中…</p>
    <div v-for="field in schema" :key="field.key" class="settings-config-field">
      <div class="settings-row">
        <label :for="fieldId(field)">{{ field.label || field.key }}</label>
        <input v-if="field.type === 'boolean'" :id="fieldId(field)" type="checkbox"
          :aria-label="field.label || field.key" :checked="Boolean(draft[field.key])"
          @change="onInput(field, $event)">
        <input v-else-if="field.type === 'string'" :id="fieldId(field)"
          :type="field.secret ? 'password' : 'text'"
          :autocomplete="field.secret ? 'new-password' : undefined"
          :aria-label="field.label || field.key"
          :placeholder="secretConfigured(field) ? '已配置（****），留空保持不变' : undefined"
          :value="String(draft[field.key] ?? '')"
          :maxlength="field.max_length || 2000" @input="onInput(field, $event)">
        <input v-else-if="field.type === 'number'" :id="fieldId(field)" type="number"
          :aria-label="field.label || field.key" :value="shown(field)"
          :min="field.min" :max="field.max" :step="field.step ?? 'any'"
          @input="onNumber(field, $event)">
        <select v-else :id="fieldId(field)" :aria-label="field.label || field.key"
          :value="String(draft[field.key] ?? '')" @change="onSelect(field, $event)">
          <option v-for="option in field.options || []" :key="String(option.value)"
            :value="String(option.value)">{{ option.label }}</option>
        </select>
      </div>
      <p v-if="field.description" class="settings-hint">{{ field.description }}</p>
    </div>

    <div class="settings-btn-row">
      <button
        type="button" class="settings-btn is-active"
        :disabled="dirtyCount === 0 || saving" @click="save"
      >{{ saving ? '保存中…' : `保存${dirtyCount ? `（${dirtyCount} 项）` : ''}` }}</button>
      <span class="settings-hint">{{ dirtyCount ? '只提交改动过的项' : '暂无改动' }}</span>
    </div>
    <p
      v-if="msg" class="settings-msg" :class="{ 'is-error': isError }"
      :role="isError ? 'alert' : 'status'"
    >{{ msg }}</p>
  </section>
</template>
