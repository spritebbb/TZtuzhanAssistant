<script setup lang="ts">
// Phase 3 · Slice 3.5 —— 扩展分类面板（插件 + MCP 外挂工具）
// 后台空转是这一片要根治的老毛病：旧实现只要打开设置就每 10 秒轮询 /api/plugins，
// 哪怕用户在看模型配置也照轮不误。现在面板只在「设置弹窗打开 且 本页签被激活」时
// 才存在（SettingsPanel 用 v-if 懒挂载），挂载即拉一次并起 10 秒轮询，
// 卸载（切走页签 / 关窗）立刻 clearInterval——不存在「看不见还在转」的定时器。
import { onBeforeUnmount, onMounted, ref } from 'vue'

import ConfirmDialog from '../ConfirmDialog.vue'
import McpServersSection from './McpServersSection.vue'
import PluginConfigForm from './PluginConfigForm.vue'
import PluginPanelView from './PluginPanelView.vue'
import { apiFetch } from '../../api'
import { useConfirmAction } from '../../composables/useConfirmAction'
import type { PluginConfigField } from './PluginConfigForm.vue'

const props = defineProps<{ personaName?: string }>()

interface PluginInfo {
  name: string
  display_name: string
  version: string
  description: string
  author: string
  /** 插件形态：package（目录包 + manifest.json）或 legacy（单文件 .py） */
  kind?: string
  /** 自描述配置声明；只有声明了可配置项的插件才渲染「配置」按钮 */
  config_schema?: PluginConfigField[]
  /** Part 2B：插件登记的面板（后端 ctx.register_panel 落地，加载/禁用时为空数组） */
  panels?: { id: string; title: string; kind: string }[]
  tools: string[]
  routes: string[]
  tasks: string[]
  hooks: Record<string, number>
  loaded: boolean
  disabled: boolean
  error: string
}

const plugins = ref<PluginInfo[]>([])
const pluginBusy = ref('')
const pluginMsg = ref('')
const pluginSource = ref('')
const pluginSourceName = ref('')
const loadError = ref('')
const { confirmShow, confirmTitle, confirmBody, ask, settle } = useConfirmAction()

/** 配置折叠态按插件名记账：轮询整份替换 plugins 数组时展开状态不受影响 */
const expandedConfig = ref<Record<string, boolean>>({})

function hasConfig(plugin: PluginInfo): boolean {
  return (plugin.config_schema?.length ?? 0) > 0
}

function toggleConfig(name: string): void {
  expandedConfig.value = { ...expandedConfig.value, [name]: !expandedConfig.value[name] }
}

/** Part 2B：面板展开态按 `${插件名}:${面板 id}` 记账（同 config 的理由：轮询整份替换数组时不受影响） */
const expandedPanel = ref<Record<string, boolean>>({})

function panelKey(pluginName: string, panelId: string): string {
  return `${pluginName}:${panelId}`
}

function togglePanel(pluginName: string, panelId: string): void {
  const key = panelKey(pluginName, panelId)
  expandedPanel.value = { ...expandedPanel.value, [key]: !expandedPanel.value[key] }
}

let pluginTimer: ReturnType<typeof setInterval> | null = null

async function loadPlugins(): Promise<void> {
  try {
    const r = await apiFetch('/api/plugins')
    const d = await r.json()
    if (d.ok) {
      plugins.value = d.plugins || []
      loadError.value = ''
    }
  } catch {
    loadError.value = '插件列表加载失败（不影响其他设置）'
  }
}

function stopPolling(): void {
  if (pluginTimer !== null) {
    clearInterval(pluginTimer)
    pluginTimer = null
  }
}

onMounted(() => {
  void loadPlugins()
  // 面板存在期间每 10s 自动刷新（热加载/启停后状态及时可见）
  pluginTimer = setInterval(() => { void loadPlugins() }, 10000)
})

onBeforeUnmount(stopPolling)

async function viewSource(name: string): Promise<void> {
  try {
    const r = await apiFetch(`/api/plugins/${encodeURIComponent(name)}/source`)
    const d = await r.json()
    if (!r.ok || !d.ok) throw new Error(d.error || '读取失败')
    pluginSource.value = String(d.source || '')
    pluginSourceName.value = name
  } catch (e: unknown) {
    pluginMsg.value = '✗ ' + ((e as Error).message || e)
  }
}

function closeSource(): void {
  pluginSource.value = ''
  pluginSourceName.value = ''
}

/** 拥有写/命令类工具的插件，禁用时二次确认 */
function hasRiskyTools(plugin: PluginInfo): boolean {
  return plugin.tools.some(t => /^(write_file|edit|run|run_python|run_command|todo_write|kill_process|activate_window|open_app|clipboard_set|browser_open|codex_run|dsh_run|agent_run|agent_fanout)/.test(t))
}

function pluginStatus(plugin: PluginInfo): { label: string; cls: string } {
  if (plugin.disabled) return { label: '已禁用', cls: 'is-off' }
  if (plugin.loaded) return { label: '已加载', cls: 'is-ok' }
  return { label: '加载失败', cls: 'is-fail' }
}

async function pluginAction(name: string, action: 'enable' | 'disable' | 'reload'): Promise<void> {
  const target = plugins.value.find(p => p.name === name)
  if (action === 'disable') {
    const risky = target ? hasRiskyTools(target) : false
    const title = `禁用插件「${target?.display_name || name}」？`
    const body = risky
      ? `它注册了写/命令类工具（写入、执行命令、本机操控等），禁用后${props.personaName || '助手'}将失去这些能力，且立即生效。`
      : '其注册的能力会立即卸载。'
    if (!(await ask(title, body))) return
  }
  pluginBusy.value = name + ':' + action
  pluginMsg.value = ''
  try {
    const r = await apiFetch(`/api/plugins/${encodeURIComponent(name)}/${action}`, { method: 'POST' })
    const d = await r.json()
    if (!r.ok || !d.ok) throw new Error(d.error || '操作失败')
    pluginMsg.value = '✓ ' + name + ' ' + (action === 'enable' ? '已启用' : action === 'disable' ? '已禁用' : '已重载')
  } catch (e: unknown) {
    pluginMsg.value = '✗ ' + ((e as Error).message || e)
  } finally {
    pluginBusy.value = ''
    await loadPlugins()
  }
}
</script>

<template>
  <div class="settings-pane">
    <h3 class="settings-group">插件</h3>
    <p class="settings-hint">
      插件给{{ personaName || '助手' }}加新本事（联网、读写文件、定时任务…）。改动立即生效，本页每 10 秒自动刷新状态。
    </p>
    <p v-if="loadError" class="settings-hint" role="alert">{{ loadError }}</p>
    <p v-if="plugins.length === 0" class="settings-empty">plugins/ 目录暂无插件</p>

    <article v-for="plugin in plugins" :key="plugin.name" class="settings-card" :class="{ 'is-off': plugin.disabled }">
      <div class="settings-card-head">
        <span class="settings-card-name">{{ plugin.display_name }}</span>
        <span v-if="plugin.version" class="settings-card-meta">v{{ plugin.version }}</span>
        <span class="settings-status" :class="pluginStatus(plugin).cls">{{ pluginStatus(plugin).label }}</span>
        <span class="settings-card-actions">
          <button
            v-for="panel in plugin.panels || []" :key="'panel-' + panel.id"
            type="button" class="settings-btn"
            :class="{ 'is-active': expandedPanel[panelKey(plugin.name, panel.id)] }"
            :aria-expanded="expandedPanel[panelKey(plugin.name, panel.id)] ? 'true' : 'false'"
            @click="togglePanel(plugin.name, panel.id)"
          >{{ panel.title }}</button>
          <button
            v-if="hasConfig(plugin)" type="button" class="settings-btn"
            :class="{ 'is-active': expandedConfig[plugin.name] }"
            :aria-expanded="expandedConfig[plugin.name] ? 'true' : 'false'"
            @click="toggleConfig(plugin.name)"
          >{{ expandedConfig[plugin.name] ? '收起' : '配置' }}</button>
          <button type="button" class="settings-btn" @click="viewSource(plugin.name)">源码</button>
          <button
            v-if="plugin.disabled" type="button" class="settings-btn"
            :disabled="pluginBusy === plugin.name + ':enable'" @click="pluginAction(plugin.name, 'enable')"
          >启用</button>
          <template v-else>
            <button
              type="button" class="settings-btn" :disabled="pluginBusy === plugin.name + ':reload'"
              @click="pluginAction(plugin.name, 'reload')"
            >重载</button>
            <button
              type="button" class="settings-btn is-danger" :disabled="pluginBusy === plugin.name + ':disable'"
              @click="pluginAction(plugin.name, 'disable')"
            >禁用</button>
          </template>
        </span>
      </div>
      <p v-if="plugin.description" class="settings-card-meta">{{ plugin.description }}</p>
      <div v-if="plugin.tools.length || plugin.routes.length || plugin.tasks.length || Object.keys(plugin.hooks || {}).length" class="settings-chip-row">
        <span v-for="tool in plugin.tools" :key="'t' + tool" class="settings-chip" title="注册的工具">🔧 {{ tool }}</span>
        <span v-for="route in plugin.routes" :key="'r' + route" class="settings-chip" title="HTTP 路由">🌐 {{ route }}</span>
        <span v-for="task in plugin.tasks" :key="'k' + task" class="settings-chip" title="定时任务">⏱ {{ task }}</span>
        <span v-for="(count, key) in (plugin.hooks || {})" :key="'h' + key" class="settings-chip" title="钩子">🪝 {{ key }}×{{ count }}</span>
      </div>
      <PluginConfigForm
        v-if="hasConfig(plugin) && expandedConfig[plugin.name]"
        :plugin-name="plugin.name" :schema="plugin.config_schema ?? []"
      />
      <template v-for="panel in plugin.panels || []" :key="'panel-view-' + panel.id">
        <PluginPanelView
          v-if="expandedPanel[panelKey(plugin.name, panel.id)]"
          :plugin-name="plugin.name" :panel-id="panel.id" :kind="panel.kind"
        />
      </template>
      <p v-if="plugin.error" class="settings-msg is-error" role="alert">{{ plugin.error }}</p>
    </article>
    <p v-if="pluginMsg" class="settings-msg" :class="{ 'is-error': pluginMsg.startsWith('✗') }"
      :role="pluginMsg.startsWith('✗') ? 'alert' : 'status'">{{ pluginMsg }}</p>

    <McpServersSection />

    <div v-if="pluginSource" class="settings-source-mask" @click.self="closeSource">
      <div class="settings-source-box" role="dialog" aria-modal="true" :aria-label="`插件源码：${pluginSourceName}`">
        <div class="settings-source-head">
          <span>插件源码 · {{ pluginSourceName }}</span>
          <button type="button" class="settings-btn" autofocus @click="closeSource">关闭</button>
        </div>
        <pre class="settings-source-body">{{ pluginSource }}</pre>
      </div>
    </div>

    <ConfirmDialog
      :show="confirmShow" :title="confirmTitle" :body="confirmBody" danger
      @confirm="settle(true)" @cancel="settle(false)"
    />
  </div>
</template>
