<script setup lang="ts">
// Phase 3 · Slice 3.5 —— MCP 外挂工具服务器管理（扩展页的第二块）
// 从原 SettingsPanel 的「MCP 服务器」小节原样搬来：注册 / 列表 / 卸载（两段式确认）。
// 只在扩展页签被激活时挂载，所以「不打开扩展页就一个 /api/mcp/servers 请求都不发」。
import { onMounted, ref } from 'vue'

import ConfirmDialog from '../ConfirmDialog.vue'
import { apiFetch } from '../../api'
import { useConfirmAction } from '../../composables/useConfirmAction'

interface McpServer {
  name: string
  url: string
  tools_count?: number
}

const servers = ref<McpServer[]>([])
const name = ref('')
const url = ref('')
const busy = ref(false)
const msg = ref('')
const loadError = ref('')
const { confirmShow, confirmTitle, confirmBody, ask, settle } = useConfirmAction()

async function loadServers(): Promise<void> {
  try {
    const r = await apiFetch('/api/mcp/servers')
    const d = await r.json()
    if (d.ok) {
      servers.value = d.servers || []
      loadError.value = ''
    }
  } catch {
    loadError.value = 'MCP 服务器列表加载失败'
  }
}

async function addServer(): Promise<void> {
  const target = name.value.trim()
  const address = url.value.trim()
  if (!target || !address) {
    msg.value = '请填写服务器名称和地址'
    return
  }
  busy.value = true
  msg.value = ''
  try {
    const r = await apiFetch('/api/mcp/servers', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: target, url: address }),
    })
    const d = await r.json()
    if (!r.ok || !d.ok) throw new Error(d.error || '注册失败')
    name.value = ''
    url.value = ''
    await loadServers()
    const count = servers.value.find(item => item.name === target)?.tools_count ?? 0
    msg.value = '✓ 已注册 ' + target + (d.server ? `（含 ${count} 个工具）` : '')
  } catch (e: unknown) {
    msg.value = '✗ ' + ((e as Error).message || e)
  } finally {
    busy.value = false
  }
}

async function removeServer(target: string): Promise<void> {
  if (!(await ask(`卸载 MCP 服务器「${target}」？`, '卸载后其注册的外部工具立即失效。'))) return
  try {
    const r = await apiFetch(`/api/mcp/servers/${encodeURIComponent(target)}`, { method: 'DELETE' })
    const d = await r.json()
    if (d.ok) {
      servers.value = servers.value.filter(item => item.name !== target)
      msg.value = '✓ 已卸载 ' + target
    }
  } catch (e: unknown) {
    msg.value = '✗ ' + ((e as Error).message || e)
  }
}

onMounted(() => { void loadServers() })
</script>

<template>
  <div>
    <h3 class="settings-group">MCP 服务器</h3>
    <p class="settings-hint">
      外挂工具接口（MCP）：给她接浏览器自动化这类外部能力。进阶功能，不配置完全不影响使用。
    </p>
    <p v-if="loadError" class="settings-hint" role="alert">{{ loadError }}</p>
    <p v-if="servers.length === 0" class="settings-empty">暂无已注册的外部 MCP 服务器</p>

    <article v-for="server in servers" :key="server.name" class="settings-card">
      <div class="settings-card-head">
        <span class="settings-card-name">{{ server.name }}</span>
        <span v-if="server.tools_count !== undefined" class="settings-status is-ok">{{ server.tools_count }} 个工具</span>
        <span class="settings-card-actions">
          <button type="button" class="settings-btn is-danger" title="卸载" @click="removeServer(server.name)">卸载</button>
        </span>
      </div>
      <p class="settings-card-meta">{{ server.url }}</p>
    </article>

    <div class="settings-row">
      <input v-model="name" type="text" aria-label="MCP 服务器名称" placeholder="服务器名称">
      <input v-model="url" type="text" aria-label="MCP 服务器地址" placeholder="https://example.com/mcp（仅支持公网 http/https）">
      <button type="button" class="settings-btn" :disabled="busy" @click="addServer">连接</button>
    </div>
    <p v-if="msg" class="settings-msg" :class="{ 'is-error': msg.startsWith('✗') }"
      :role="msg.startsWith('✗') ? 'alert' : 'status'">{{ msg }}</p>

    <ConfirmDialog
      :show="confirmShow" :title="confirmTitle" :body="confirmBody" danger
      @confirm="settle(true)" @cancel="settle(false)"
    />
  </div>
</template>
