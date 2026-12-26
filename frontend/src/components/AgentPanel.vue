<script setup lang="ts">
import { onUnmounted, ref, watch } from 'vue'
import { apiFetch } from '../api'

const props = defineProps<{ show: boolean; personaName?: string }>()
const emit = defineEmits<{ (e: 'close'): void }>()

interface TaskBrief {
  id: string
  objective: string
  status: string
  created_at: number
  updated_at: number
}
interface Step {
  title: string
  detail: string
  status: string
  result: string
  ts: number
}
interface TaskDetail {
  id: string
  objective: string
  plan: Step[]
  status: string
  step_confirmations: Record<string, string>
  pending_steps: number[]
  result: string
  log: any[]
  created_at: number
  updated_at: number
  artifact_path?: string
  scheduled_at?: number
  attempt?: number
  max_attempts?: number
}

const tasks = ref<TaskBrief[]>([])
const current = ref<TaskDetail | null>(null)
const objective = ref('')
const busy = ref(false)
const msg = ref('')
const running = ref(false)
const pendingConfirms = ref<PendingConfirm[]>([])

interface PendingConfirm {
  request_id: string
  tool: string
  args: Record<string, string>
  danger: string
  message: string
  timeout: number
}

let streamCtrl: AbortController | null = null
// P1-28：记录当前流归属的任务——后端允许多任务并行，换任务运行时必须
// 断开旧流重开新流，否则新任务的 confirm_request 无人监听（后端确认
// 超时按拒绝处理，任务被静默逐工具拒绝且无恢复手段）。
let streamTaskId: string | null = null

const statusLabel: Record<string, string> = {
  planned: '📋 待确认',
  running: '⏳ 执行中',
  done: '✅ 完成',
  failed: '❌ 失败',
  cancelled: '⏹ 已取消',
}

// ---- 执行轨迹（§24.3-2）：task.log 时间线 ----
function fmtTs(ts: number): string {
  try {
    return new Date(ts * 1000).toLocaleTimeString('zh-CN', { hour12: false })
  } catch {
    return ''
  }
}
function traceIcon(e: { type?: string; ok?: boolean }): string {
  switch (e.type) {
    case 'round': return '🧠'
    case 'tool': return e.ok === false ? '❌' : '🔧'
    case 'result': return '📝'
    case 'usage': return '🔢'
    case 'elapsed': return '⏱️'
    case 'timeout': return '⏰'
    case 'retry': return '↻'
    default: return '·'
  }
}
function traceText(e: { type?: string; content?: string; duration_sec?: number; error_code?: string }): string {
  let text = String(e.content || '')
  if (e.type === 'tool' && typeof e.duration_sec === 'number') {
    text += `（${e.duration_sec}s）`
  }
  if (e.error_code) {
    text += ` [${e.error_code}]`
  }
  return text
}

async function loadTasks() {
  try {
    const r = await apiFetch('/api/agent/tasks')
    const d = await r.json()
    if (d.ok) tasks.value = d.tasks || []
  } catch { msg.value = '任务列表加载失败，稍后重开面板再试' }
}

async function loadTask(id: string) {
  try {
    const r = await apiFetch(`/api/agent/tasks/${id}`)
    const d = await r.json()
    if (d.ok) {
      current.value = d.task
      running.value = d.task.status === 'running'
    }
  } catch { msg.value = '任务详情加载失败' }
}

function stepConfirm(idx: number): string {
  if (!current.value) return 'pending'
  return current.value.step_confirmations?.[String(idx)] || 'pending'
}

async function confirmStep(idx: number, allow: boolean) {
  if (!current.value) return
  try {
    const r = await apiFetch(`/api/agent/tasks/${current.value.id}/confirm-step?step_index=${idx}&allow=${allow}`, {
      method: 'POST',
    })
    const d = await r.json()
    if (d.ok) current.value = d.task
  } catch { msg.value = '确认没有送达，请再点一次' }
}

async function confirmAll(allow: boolean) {
  if (!current.value) return
  try {
    const r = await apiFetch(`/api/agent/tasks/${current.value.id}/confirm-all?allow=${allow}`, {
      method: 'POST',
    })
    const d = await r.json()
    if (d.ok) current.value = d.task
  } catch { msg.value = '确认没有送达，请再点一次' }
}

async function cancelTask() {
  if (!current.value) return
  try {
    const r = await apiFetch(`/api/agent/tasks/${current.value.id}/cancel`, { method: 'POST' })
    const d = await r.json()
    if (d.ok) {
      current.value = d.task
      running.value = false
      cancelStream()
      msg.value = '⏹ 任务已取消'
      await loadTasks()
    }
  } catch {
    msg.value = '✗ 取消失败'
  }
}

async function createTask() {
  const text = objective.value.trim()
  if (!text || busy.value) return
  busy.value = true
  msg.value = ''
  try {
    const body = new URLSearchParams()
    body.set('objective', text)
    // P1-33：不再硬编码 user_id='assistant-main'——后端 create 端点有
    // `user_id or active_user_id()` 兜底，非默认人格下任务应落在当前
    // 人格命名空间，否则列表按 active_user_id 查永远看不到新任务，
    // 任务副作用也会写错命名空间。
    const r = await apiFetch('/api/agent/tasks', {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: body.toString(),
    })
    const d = await r.json()
    if (!r.ok || !d.ok) throw new Error(d.error || '创建失败')
    objective.value = ''
    await loadTasks()
    await loadTask(d.task.id)
    msg.value = '✓ 计划已生成，请确认要执行的步骤'
  } catch (e: unknown) {
    msg.value = '✗ ' + ((e as Error).message || e)
  } finally {
    busy.value = false
  }
}

async function runTask() {
  if (!current.value) return
  // 步骤门禁前置检查：没有允许执行的步骤时直接提示，避免"点运行没反应"
  const allowed = Object.values(current.value.step_confirmations || {}).some(v => v === 'allowed')
  if (!allowed) {
    msg.value = '请先允许至少一个步骤（允许 / 全部允许）再运行'
    return
  }
  msg.value = ''
  try {
    const r = await apiFetch(`/api/agent/tasks/${current.value.id}/run`, { method: 'POST' })
    const d = await r.json()
    if (!r.ok || !d.ok) throw new Error(d.error || '启动失败')
    running.value = true
    msg.value = '⏳ 已启动执行，正在等待步骤确认…'
    // 打开 SSE 通道接收确认请求与进度
    startStream()
  } catch (e: unknown) {
    running.value = false
    msg.value = '✗ ' + ((e as Error).message || e)
  }
}


async function retryTask() {
  if (!current.value) return
  msg.value = ''
  try {
    const r = await apiFetch(`/api/agent/tasks/${current.value.id}/retry`, { method: 'POST' })
    const d = await r.json()
    if (!r.ok || !d.ok) throw new Error(d.error || '重试失败')
    current.value = d.task
    running.value = d.task.status === 'running'
    msg.value = '↻ 已重新开始执行'
    if (running.value) startStream()
    await loadTasks()
  } catch (e: unknown) {
    msg.value = '✗ ' + ((e as Error).message || e)
  }
}

async function scheduleTask(delayMinutes: number) {
  if (!current.value) return
  msg.value = ''
  try {
    const r = await apiFetch(`/api/agent/tasks/${current.value.id}/schedule`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ delay_minutes: delayMinutes }),
    })
    const d = await r.json()
    if (!r.ok || !d.ok) throw new Error(d.error || '定时失败')
    current.value = d.task
    msg.value = `⏰ 已排到 ${delayMinutes} 分钟后自动执行`
    await loadTasks()
  } catch (e: unknown) {
    msg.value = '✗ ' + ((e as Error).message || e)
  }
}

async function respondConfirm(requestId: string, allow: boolean) {
  try {
    const r = await apiFetch('/api/confirm', {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({ request_id: requestId, allow: String(allow) }).toString(),
    })
    const d = await r.json()
    pendingConfirms.value = pendingConfirms.value.filter(p => p.request_id !== requestId)
    void d
  } catch {
    pendingConfirms.value = pendingConfirms.value.filter(p => p.request_id !== requestId)
  }
}

async function startStream() {
  if (!current.value) return
  if (streamCtrl) {
    if (streamTaskId === current.value.id) return // 本任务已有流
    cancelStream() // 换任务：旧任务的流不再占用唯一槽位（P1-28）
  }
  const ctrl = new AbortController()
  streamCtrl = ctrl
  streamTaskId = current.value.id
  try {
    const res = await apiFetch(`/api/agent/tasks/${current.value.id}/stream`, { signal: ctrl.signal })
    if (!res.ok || !res.body) throw new Error(`SSE ${res.status}`)
    const reader = res.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''
    while (true) {
      const { done, value } = await reader.read()
      buffer += decoder.decode(value || new Uint8Array(), { stream: !done })
      const frames = buffer.split('\n\n')
      buffer = frames.pop() || ''
      for (const frame of frames) {
        const line = frame.split('\n').find(part => part.startsWith('data: '))
        if (!line) continue
        try {
          const ev = JSON.parse(line.slice(6))
          if (ev.type === 'confirm_request') {
            pendingConfirms.value.push(ev)
          } else if (ev.type === 'task_done') {
            running.value = false
            pendingConfirms.value = []
            if (current.value) await loadTask(current.value.id)
          } else if (ev.type === 'progress' || ev.type === 'step') {
            if (current.value) await loadTask(current.value.id)
          }
        } catch { /* ignore malformed frame */ }
      }
      if (done) break
    }
  } catch {
    // abort/network errors are reflected by the next task status refresh
  } finally {
    if (streamCtrl === ctrl) {
      streamCtrl = null
      streamTaskId = null
    }
  }
}

function cancelStream() {
  streamCtrl?.abort()
  streamCtrl = null
  streamTaskId = null
  pendingConfirms.value = []
}

async function open() {
  await loadTasks()
  current.value = null
  msg.value = ''
}

watch(() => props.show, (v) => {
  if (v) open()
  else cancelStream()
}, { immediate: true })

onUnmounted(() => {
  cancelStream()
})

function dangerColor(d: string): string {
  if (d === 'high' || d === 'critical') return 'var(--danger)'
  if (d === 'normal') return 'var(--accent)'
  return 'var(--primary)'
}

function dangerLabel(d: string): string {
  if (d === 'critical') return '⚠️ 危险'
  if (d === 'high') return '⚠️ 高风险'
  if (d === 'normal') return '⚡ 常规'
  return 'ℹ️ 信息'
}
</script>

<template>
  <Teleport to="body">
    <div class="overlay" :class="{ show }" :aria-hidden="!show" @click.self="emit('close')">
      <section class="agent-panel glass-strong" role="dialog" aria-modal="true" aria-label="任务代理">
        <div class="a-head">
          <div class="a-head-left">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M12 6v6l4 2"/></svg>
            <span>任务代理</span>
          </div>
          <button class="a-x" aria-label="关闭任务代理" @click="emit('close')">✕</button>
        </div>
        <div class="a-body">
          <!-- 新建任务 -->
          <div class="a-create">
            <input v-model="objective" type="text" aria-label="任务目标" placeholder="输入任务目标，例如：帮我打开记事本写个文件并截图" class="a-input" @keyup.enter="createTask" />
            <button class="a-btn" :disabled="busy || !objective.trim()" @click="createTask">生成计划</button>
          </div>

          <!-- 任务列表 -->
          <div class="a-list">
            <div v-if="tasks.length === 0" class="a-empty">暂无任务。输入目标，让{{ props.personaName || '助手' }}拆解计划。</div>
            <div
              v-for="t in tasks"
              :key="t.id"
              class="a-item"
              :class="{ active: current && current.id === t.id }"
              @click="loadTask(t.id)"
            >
              <span class="a-item-status">{{ statusLabel[t.status] || t.status }}</span>
              <span class="a-item-title">{{ t.objective }}</span>
            </div>
          </div>

          <!-- 工具级确认卡片（任务执行中弹出） -->
          <div v-if="pendingConfirms.length > 0" class="a-confirms">
            <div v-for="pr in pendingConfirms" :key="pr.request_id" class="a-confirm-card glass">
              <div class="ac-head">
                <span class="ac-danger" :style="{ background: dangerColor(pr.danger) }">{{ dangerLabel(pr.danger) }}</span>
                <span class="ac-tool"><code>{{ pr.tool }}</code></span>
              </div>
              <div class="ac-msg">{{ pr.message }}</div>
              <div class="ac-args" v-if="Object.keys(pr.args).length > 0">
                <div v-for="(v, k) in pr.args" :key="k" class="ac-arg"><span class="ac-k">{{ k }}:</span><span class="ac-v">{{ v }}</span></div>
              </div>
              <div class="ac-actions">
                <button class="ac-btn reject" @click="respondConfirm(pr.request_id, false)">拒绝</button>
                <button class="ac-btn allow" @click="respondConfirm(pr.request_id, true)">允许</button>
              </div>
            </div>
          </div>

          <!-- 任务详情 + 计划确认 -->
          <div v-if="current" class="a-detail glass-sub">
            <div class="a-detail-head">
              <span class="a-status">{{ statusLabel[current.status] || current.status }}</span>
              <span class="a-obj">{{ current.objective }}</span>
            </div>
            <div class="a-plan">
              <div v-for="(step, idx) in current.plan" :key="idx" class="a-step" :class="[stepConfirm(idx), step.status]">
                <div class="a-step-head">
                  <span class="a-step-idx">{{ idx + 1 }}</span>
                  <span class="a-step-title">{{ step.title }}</span>
                  <span class="a-step-cfg" v-if="stepConfirm(idx) === 'allowed'">✅ 已允许</span>
                  <span class="a-step-cfg" v-else-if="stepConfirm(idx) === 'denied'">🚫 已拒绝</span>
                  <span class="a-step-cfg" v-else>⏳ 待确认</span>
                  <span class="a-step-status" v-if="step.status === 'done'">✓ 完成</span>
                  <span class="a-step-status" v-else-if="step.status === 'running'">… 执行中</span>
                </div>
                <div class="a-step-detail" v-if="step.detail">{{ step.detail }}</div>
                <div class="a-step-result" v-if="step.result">{{ step.result }}</div>
                <div class="a-step-actions" v-if="current.status === 'planned' || current.status === 'running'">
                  <button class="step-btn reject" @click="confirmStep(idx, false)">拒绝</button>
                  <button class="step-btn allow" @click="confirmStep(idx, true)">允许</button>
                </div>
              </div>
            </div>
            <div class="a-detail-actions">
              <button v-if="current.status === 'planned'" class="a-btn ghost" @click="confirmAll(false)">全部拒绝</button>
              <button v-if="current.status === 'planned'" class="a-btn ghost" @click="confirmAll(true)">全部允许</button>
              <button v-if="current.status === 'planned'" class="a-btn run" :disabled="running" @click="runTask">▶ 开始执行</button>
              <button v-if="running || (current.status === 'planned' && !!current.scheduled_at)" class="a-btn ghost cancel" @click="cancelTask">⏹ 取消任务</button>
              <button v-if="current.status === 'failed'" class="a-btn run" @click="retryTask">↻ 重试</button>
              <button v-if="current.status === 'planned' && !current.scheduled_at" class="a-btn ghost" @click="scheduleTask(30)">⏰ 30 分钟后</button>
              <span v-if="current.scheduled_at" class="a-hint">⏰ 已定时，到点自动执行</span>
              <span v-if="running" class="a-running">执行中…</span>
            </div>
            <div v-if="current.result" class="a-result">{{ current.result }}</div>
            <div v-if="(current.log || []).length" class="a-trace">
              <div class="a-trace-title">执行轨迹</div>
              <div
                v-for="(e, i) in current.log"
                :key="i"
                class="a-trace-item"
                :class="{ err: e.ok === false }"
              >
                <span class="a-trace-ts">{{ fmtTs(e.ts) }}</span>
                <span class="a-trace-icon">{{ traceIcon(e) }}</span>
                <span class="a-trace-text">{{ traceText(e) }}</span>
              </div>
            </div>
          </div>
          <div v-if="msg" class="a-msg" :class="{ err: msg.startsWith('✗') }" :role="msg.startsWith('✗') ? 'alert' : 'status'">{{ msg }}</div>
        </div>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.overlay {
  position: fixed;
  inset: 0;
  background: rgba(10, 15, 10, 0.55);
  backdrop-filter: blur(6px);
  -webkit-backdrop-filter: blur(6px);
  z-index: 100;
  display: none;
  align-items: center;
  justify-content: center;
  padding: 20px;
}
.overlay.show { display: flex; }
.agent-panel {
  background: var(--bg-panel);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  width: min(680px, 96vw);
  max-height: 88vh;
  display: flex;
  flex-direction: column;
  box-shadow: var(--shadow-lg);
  animation: popIn 0.25s ease both;
}
.glass-strong {
  backdrop-filter: blur(26px) saturate(1.25);
  -webkit-backdrop-filter: blur(26px) saturate(1.25);
}
.a-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 16px 20px;
  border-bottom: 1px solid var(--border);
}
.a-head-left { display: flex; align-items: center; gap: 8px; font-size: 1.05rem; font-weight: 700; color: var(--text); }
.a-head-left svg { color: var(--primary); }
.a-x { background: none; border: none; color: var(--text-faint); font-size: 1.1rem; cursor: pointer; padding: 2px 8px; border-radius: 6px; }
.a-x:hover { color: var(--danger); background: var(--danger-soft); }
.a-body { flex: 1; overflow-y: auto; padding: 16px 20px 20px; }
.a-create { display: flex; gap: 8px; margin-bottom: 14px; }
.a-input { flex: 1; background: var(--bg-input); border: 1px solid var(--border); border-radius: var(--radius-sm); padding: 10px 14px; color: var(--text); font-size: 0.88rem; outline: none; min-width: 0; }
.a-input:focus { border-color: var(--primary); box-shadow: var(--glow); }
.a-btn { background: var(--bg-user); color: #fff; border: none; border-radius: var(--radius-sm); padding: 0 20px; font-size: 0.86rem; cursor: pointer; font-weight: 600; white-space: nowrap; transition: all 0.15s; }
.a-btn:hover { background: var(--bg-user-deep); }
.a-btn:disabled { opacity: 0.5; cursor: not-allowed; }
.a-btn.ghost { background: transparent; color: var(--text-dim); border: 1px solid var(--border); }
.a-btn.ghost:hover { color: var(--primary-text); border-color: var(--primary); }
.a-btn.run { background: var(--primary); color: var(--text-invert); }
.a-btn.cancel { background: var(--danger-soft); color: var(--danger); }
.a-btn.cancel:hover { background: rgba(224, 138, 109, 0.22); color: var(--danger); border-color: var(--danger); }
.a-list { display: flex; flex-direction: column; gap: 4px; margin-bottom: 14px; }
.a-empty { font-size: 0.82rem; color: var(--text-faint); padding: 8px 0; }
.a-item { display: flex; align-items: center; gap: 8px; padding: 8px 10px; border-radius: var(--radius-sm); cursor: pointer; background: var(--bg-card); border: 1px solid transparent; transition: all 0.15s; }
.a-item:hover { border-color: var(--border-light); }
.a-item.active { border-color: var(--primary); background: var(--primary-soft); }
.a-item-status { font-size: 0.7rem; color: var(--primary-text); background: var(--primary-soft); padding: 1px 8px; border-radius: 10px; white-space: nowrap; }
.a-item-title { font-size: 0.85rem; color: var(--text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.a-detail { border: 1px solid var(--border); border-radius: var(--radius-md); padding: 12px 14px; }
.glass-sub {
  background: var(--bg-card);
  backdrop-filter: blur(10px);
  -webkit-backdrop-filter: blur(10px);
}
.a-detail-head { display: flex; align-items: center; gap: 8px; margin-bottom: 10px; flex-wrap: wrap; }
.a-status { font-size: 0.75rem; font-weight: 700; color: var(--primary-text); }
.a-obj { font-size: 0.9rem; color: var(--text); }
.a-plan { display: flex; flex-direction: column; gap: 8px; }
.a-step { border: 1px solid var(--border); border-radius: var(--radius-sm); padding: 8px 10px; background: var(--bg-card); }
.a-step.allowed { border-left: 3px solid var(--ok); }
.a-step.denied { border-left: 3px solid var(--danger); opacity: 0.7; }
.a-step.running { border-left: 3px solid var(--primary); }
.a-step.done { border-left: 3px solid var(--primary); }
.a-step-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.a-step-idx { width: 20px; height: 20px; border-radius: 50%; background: var(--primary-soft); color: var(--primary-text); font-size: 0.72rem; font-weight: 700; display: inline-flex; align-items: center; justify-content: center; }
.a-step-title { font-size: 0.88rem; font-weight: 600; color: var(--text); }
.a-step-cfg { font-size: 0.7rem; color: var(--text-dim); margin-left: auto; }
.a-step-status { font-size: 0.7rem; color: var(--primary); }
.a-step-detail { font-size: 0.78rem; color: var(--text-dim); margin: 4px 0 2px 28px; }
.a-step-result { font-size: 0.76rem; color: var(--text-dim); margin: 2px 0 2px 28px; white-space: pre-wrap; max-height: 60px; overflow: hidden; }
.a-step-actions { display: flex; gap: 6px; margin-top: 6px; margin-left: 28px; }
.step-btn { border: none; border-radius: 8px; padding: 4px 14px; font-size: 0.75rem; font-weight: 600; cursor: pointer; }
.step-btn.reject { background: var(--danger-soft); color: var(--danger); }
.step-btn.allow { background: var(--ok-soft); color: var(--ok); }
.a-detail-actions { display: flex; gap: 8px; margin-top: 12px; flex-wrap: wrap; align-items: center; }
.a-running { font-size: 0.8rem; color: var(--primary-text); }
.a-result { margin-top: 12px; font-size: 0.84rem; color: var(--text); background: var(--primary-soft); padding: 10px 12px; border-radius: var(--radius-sm); white-space: pre-wrap; }
/* 执行轨迹（§24.3-2） */
.a-trace { margin-top: 12px; }
.a-trace-title { font-size: 0.72rem; font-weight: 700; color: var(--text-dim); margin-bottom: 6px; }
.a-trace-item { display: flex; align-items: baseline; gap: 8px; padding: 3px 0; font-size: 0.74rem; color: var(--text-dim); border-bottom: 1px dashed var(--border); }
.a-trace-item:last-child { border-bottom: none; }
.a-trace-item.err .a-trace-text { color: var(--danger); }
.a-trace-ts { font-family: Consolas, monospace; font-size: 0.66rem; color: var(--text-faint); flex-shrink: 0; }
.a-trace-icon { flex-shrink: 0; }
.a-trace-text { word-break: break-all; }
.a-msg { font-size: 0.8rem; margin-top: 10px; padding: 8px 12px; background: var(--primary-soft); border-radius: var(--radius-sm); color: var(--primary-text); }
.a-msg.err { color: var(--danger); background: var(--danger-soft); }

.a-confirms { display: flex; flex-direction: column; gap: 8px; margin: 0 0 14px; }
.a-confirm-card {
  border-left: 4px solid var(--accent);
  border-radius: var(--radius-md);
  padding: 12px 14px;
  box-shadow: var(--shadow-md);
}
.ac-head { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; }
.ac-danger { font-size: 0.68rem; color: #fff; padding: 2px 8px; border-radius: 20px; font-weight: 600; }
.ac-tool { font-size: 0.8rem; color: var(--text-dim); }
.ac-tool code { background: var(--bg-hover); padding: 1px 6px; border-radius: 4px; font-size: 0.78rem; }
.ac-msg { font-size: 0.85rem; color: var(--text); margin-bottom: 6px; line-height: 1.5; }
.ac-args { display: flex; flex-direction: column; gap: 2px; margin-bottom: 8px; }
.ac-arg { display: flex; gap: 6px; font-size: 0.76rem; }
.ac-k { color: var(--text-faint); min-width: 60px; flex-shrink: 0; }
.ac-v { color: var(--text-dim); word-break: break-all; max-height: 44px; overflow: hidden; }
.ac-actions { display: flex; gap: 8px; justify-content: flex-end; }
.ac-btn { border: none; border-radius: 8px; padding: 6px 16px; font-size: 0.78rem; font-weight: 600; cursor: pointer; }
.ac-btn.reject { background: var(--danger-soft); color: var(--danger); }
.ac-btn.allow { background: var(--primary-soft); color: var(--primary-text); border: 1px solid var(--border-light); }
</style>
