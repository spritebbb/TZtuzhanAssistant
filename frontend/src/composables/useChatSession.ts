/**
 * Phase 3 · Slice 3.3 —— 对话会话状态机（从 ChatView.vue 的 860 行 `<script setup>` 抽离）
 *
 * 三条硬约束：
 * 1) 本模块不依赖任何组件与 Pinia：没有 Pinia 时 `useChatSession()` 直接造一份独立实例，
 *    ChatView.test.ts 正是这样挂载的（它没给 global.plugins 注入 Pinia）；
 * 2) 有 Pinia 时由 `useChatStore()` 持有同一份实例，App 级共享（换视图回来不丢会话态）；
 * 3) 网络与持久化只走 api/*，这里不拼 URL、不管鉴权。
 */
import { computed, ref, shallowRef, watch, type ComputedRef, type Ref } from 'vue'
import { defineStore } from 'pinia'

import { apiFetch } from '../api'
import { streamChat, uploadVision, type ToolProgressEvent } from '../api/chat'
import {
  getMessages,
  openInitiativeStream,
  truncateSession,
  type Message,
  type ProactiveMessage,
} from '../api/sessions'
import type { PendingRequest } from '../components/ConfirmPanel.vue'
import { splitBotText, splitMessageForDisplay } from '../utils/botSplit'
import { autoPlayTts, stopTts } from '../utils/tts'
import { refreshVisualState } from '../state/visualState'
import { hasAppPinia } from '../stores/piniaGuard'

/** 气泡在同一条 bot 拆行组里的位置（渲染分组用，不参与后端存储） */
export type GroupPos = 'single' | 'lead' | 'middle' | 'tail'

/**
 * 按连续 bot 组派生每条气泡的位置。
 *
 * 数据口径（勿改 botSplit.ts）：同一轮的拆行组里，前 N-1 行 `continuation: true`，
 * 组尾（承载 explanation / image / draft）`continuation: undefined`。
 * - lead  ：组内第 1 条 = 带 continuation 且前一条不带（组前一行是 user 或上一轮组尾）
 * - middle：组内其余续行 = 带 continuation 且前一条也带（不重复角色名，只做续句）
 * - tail  ：组内最后 1 条 = 自己不带 continuation 且前一条带（承载溯源/操作栏）
 * - single：不拆行的单条（含全部 user 消息）
 */
export function computeMessageGroupPositions(messages: Message[]): GroupPos[] {
  return messages.map((message, index) => {
    const selfContinued = message.continuation === true
    const prevContinued = index > 0 && messages[index - 1].continuation === true
    if (selfContinued) return prevContinued ? 'middle' : 'lead'
    return prevContinued ? 'tail' : 'single'
  })
}

/** 父组件只传"读当前值"的取值器，props 改了会话态自动跟上（不复制快照） */
export interface ChatSessionOptions {
  sessionId?: () => string | null
  reloadKey?: () => number | undefined
  personaId?: () => string | undefined
  personaName?: () => string | undefined
  externalDraft?: () => string | undefined
  externalDraftKey?: () => number | undefined
  /** 生成中（busy / streaming）状态上报：父组件据此禁用归档 */
  onStreamingChange?: (value: boolean) => void
  /** 一轮非临时对话真正落账后回调（情绪感知在回复旁路结算，稍后才能读到） */
  onTurnSettled?: () => void
}

export interface ChatSession {
  messages: Ref<Message[]>
  input: Ref<string>
  ephemeralMode: Ref<boolean>
  busy: Ref<boolean>
  initializing: Ref<boolean>
  streaming: Ref<boolean>
  currentStream: Ref<string>
  toolStatus: Ref<string>
  pendingConfirm: Ref<PendingRequest[]>
  actionError: Ref<string>
  recapReplaying: Ref<boolean>
  dismissArchiveHint: Ref<boolean>
  chatEl: Ref<HTMLElement | null>
  searchOpen: Ref<boolean>
  searchQuery: Ref<string>
  groupPositions: ComputedRef<GroupPos[]>
  canRegenerate: ComputedRef<boolean>
  canEditLastUser: ComputedRef<boolean>
  isGenerating: ComputedRef<boolean>
  showArchiveHint: ComputedRef<boolean>
  matchSummary: ComputedRef<string>
  ttsKey: (message: Message, index: number) => string
  loadMessages: (id: string | null) => Promise<void>
  send: () => Promise<void>
  stop: () => void
  resolveConfirm: (requestId: string) => void
  handleImageFile: (file: File | null) => Promise<void>
  regenerateLast: () => Promise<void>
  editLastUser: () => void
  checkGreeting: (sessionId: string | null) => Promise<void>
  startInitiativeStream: () => void
  stopInitiativeStream: () => void
  replayOfflineRecap: () => Promise<void>
  skipRecap: () => void
  scrollToBottom: () => void
  setMessageEl: (index: number, el: unknown) => void
  setScroller: (el: HTMLElement | null) => void
  openSearch: () => void
  closeSearch: () => void
  runSearch: () => void
  jumpMatch: (dir: 1 | -1) => void
  isMatch: (index: number) => boolean
  isActive: (index: number) => boolean
  onKeydown: (event: KeyboardEvent) => void
  onPrefillInput: (event: Event) => void
  mount: () => Promise<void>
  dispose: () => void
}

// 工具名 → 中文描述（进度展示用）
const TOOL_LABELS: Record<string, string> = {
  web_search: '正在联网搜索…',
  web_fetch: '正在抓取网页…',
  memory_search: '正在回想记忆…',
  memory_add: '正在记下来…',
  todo_create: '正在记待办…',
  run_python: '正在跑代码…',
  run_command: '正在执行命令…',
  read_file: '正在读文件…',
  write_file: '正在写文件…',
  glob: '正在找文件…',
  grep: '正在搜代码…',
  agent_run: '正在派子代理…',
  skill_load: '正在加载技能…',
  generate_image: '正在画图…',
}

/** 造一份独立会话态（无 Pinia 环境、单测、以及 useChatStore 内部都用它） */
export function createChatSession(options: ChatSessionOptions = {}): ChatSession {
  const messages = ref<Message[]>([])
  const input = ref('')
  const ephemeralMode = ref(false)
  const busy = ref(false)
  const initializing = ref(true)
  const streaming = ref(false)
  const currentStream = ref('')
  const toolStatus = ref('')
  const pendingConfirm = ref<PendingRequest[]>([])
  const actionError = ref('')
  const recapReplaying = ref(false)
  const dismissArchiveHint = ref(false)
  const chatEl = ref<HTMLElement | null>(null)
  const messageEls = ref<HTMLElement[]>([])

  let controller: AbortController | null = null
  let currentRequestId: string | null = null
  let curSessionId = options.sessionId?.() ?? null
  let loadSeq = 0
  let recapSkip = false
  let unsubscribeInitiativeIpc: (() => void) | undefined
  let unsubscribeShotIpc: (() => void) | undefined
  let initiativeSource: EventSource | null = null
  // busy/streaming 期间收到的主动消息暂存，流结束后补插（避免静默丢失展示）
  let pendingProactive: ProactiveMessage[] = []

  function ttsKey(message: Message, index: number): string {
    return `${message.ts}:${index}`
  }

  const groupPositions = computed(() => computeMessageGroupPositions(messages.value))

  // 归档提示条：消息数达到阈值时，在对话上方轻量提示可归档
  const showArchiveHint = computed(() => (
    !dismissArchiveHint.value && messages.value.filter(message => !message.ephemeral).length >= 40
  ))

  const isGenerating = computed(() => busy.value || streaming.value)
  watch(isGenerating, (value) => options.onStreamingChange?.(value))

  // 共同活动只把讨论话题带回输入框，由用户自己确认发送。
  watch(() => options.externalDraftKey?.(), () => {
    const draft = options.externalDraft?.()?.trim()
    if (!draft) return
    input.value = input.value.trim() ? `${input.value.trim()}\n${draft}` : draft
  })

  function scrollToBottom(): void {
    requestAnimationFrame(() => {
      if (chatEl.value) chatEl.value.scrollTop = chatEl.value.scrollHeight
    })
  }

  function setScroller(el: HTMLElement | null): void {
    chatEl.value = el
  }

  function setMessageEl(index: number, el: unknown): void {
    if (el) messageEls.value[index] = el as HTMLElement
  }

  // ---- 对话内搜索（Ctrl+F） ----
  const searchOpen = ref(false)
  const searchQuery = ref('')
  const searchMatches = ref<{ index: number; count: number }[]>([])
  const activeMatch = ref(-1)

  function resetSearch(): void {
    searchQuery.value = ''
    searchMatches.value = []
    activeMatch.value = -1
  }
  function openSearch(): void { searchOpen.value = true; resetSearch() }
  function closeSearch(): void { searchOpen.value = false; resetSearch() }

  function jumpMatch(dir: 1 | -1): void {
    if (!searchMatches.value.length) return
    const next = (activeMatch.value + dir + searchMatches.value.length) % searchMatches.value.length
    activeMatch.value = next
    const idx = searchMatches.value[next].index
    requestAnimationFrame(() => {
      const el = messageEls.value[idx]
      if (!el || !chatEl.value) return
      el.scrollIntoView({ behavior: 'smooth', block: 'center' })
      el.classList.remove('hl-flash')
      void el.offsetWidth
      el.classList.add('hl-flash')
    })
  }

  function runSearch(): void {
    const q = searchQuery.value.trim().toLowerCase()
    searchMatches.value = []
    activeMatch.value = -1
    if (!q) return
    for (const [i, message] of messages.value.entries()) {
      const content = (message.content || '') + (message.image ? ' [图片]' : '')
      const count = content.toLowerCase().split(q).length - 1
      if (count > 0) searchMatches.value.push({ index: i, count })
    }
    if (searchMatches.value.length) jumpMatch(1)
  }

  const matchSummary = computed(() => (
    searchMatches.value.length ? `${activeMatch.value + 1}/${searchMatches.value.length}` : '0/0'
  ))

  function isMatch(index: number): boolean {
    if (!searchQuery.value.trim()) return false
    return searchMatches.value.some(match => match.index === index)
  }
  function isActive(index: number): boolean {
    return searchMatches.value[activeMatch.value]?.index === index
  }

  // ---- 加载会话历史 ----
  async function loadMessages(id: string | null): Promise<void> {
    curSessionId = id
    const seq = ++loadSeq
    messages.value = []
    if (id) {
      const msgs = await getMessages(id)
      // 拆行显示（botSplit.ts 模块头）：加载历史与当场生成走同一拆分口径，
      // 刷新/切会话回来不会从「多条气泡」变回「一条长消息」
      if (seq === loadSeq) messages.value = msgs.flatMap(splitMessageForDisplay)
    }
    closeSearch()
    scrollToBottom()
  }

  // 数据消息计数：拆行续条（continuation）不是独立数据消息，重发/编辑的
  // truncate keep_count 必须按数据库真实条数算，否则拆行后会把历史多截掉。
  const dataMessageCount = (): number => messages.value.filter(message => !message.continuation).length

  // 末组完整文本：续行 join('\n') 拼回组尾——regenerate 要把整段原话「再说一遍」，
  // 不是只重说拆行后的最后一截。
  function lastGroupText(): string {
    const arr = messages.value
    if (!arr.length) return ''
    const parts: string[] = [arr[arr.length - 1].content]
    for (let i = arr.length - 2; i >= 0; i--) {
      if (!arr[i].continuation) break
      parts.unshift(arr[i].content)
    }
    return parts.join('\n')
  }

  // 移除末组（组头到组尾）：regenerate 截断后前端同步清掉整组气泡
  function popLastGroup(): void {
    while (messages.value.length && messages.value[messages.value.length - 1].continuation) {
      messages.value.pop()
    }
    messages.value.pop()
  }

  // NP-08 重发切片：仅当最后一条是 bot（且非临时）时可重新生成。
  // DF-15：带图消息不参与重发——regenerate 只回填文字描述，图片本体丢失，语义变质。
  const canRegenerate = computed(() => {
    const last = messages.value[messages.value.length - 1]
    return !busy.value && !initializing.value && !!last
      && last.role === 'bot' && !last.ephemeral && !last.image
  })
  const canEditLastUser = computed(() => {
    const last = messages.value[messages.value.length - 1]
    return !busy.value && !initializing.value && !!last
      && last.role === 'user' && !last.ephemeral && !last.image
  })

  async function send(): Promise<void> {
    const text = input.value.trim()
    if (!text || busy.value || initializing.value) return
    // 清空可能残留的旧确认请求
    pendingConfirm.value = []
    input.value = ''
    const sendEphemeral = ephemeralMode.value
    ephemeralMode.value = false
    const userMsg: Message = { role: 'user', content: text, ephemeral: sendEphemeral, ts: Date.now() / 1000 }
    messages.value.push(userMsg)
    busy.value = true
    await runBotStream(text, { ephemeral: sendEphemeral })
  }

  /** 追加 bot 占位并流式生成（send 与 regenerateLast 共用的骨架）。 */
  async function runBotStream(text: string, opts: { ephemeral: boolean; regenerate?: boolean }) {
    const sendEphemeral = opts.ephemeral
    const botMsg: Message = { role: 'bot', content: '', ephemeral: sendEphemeral, ts: Date.now() / 1000 }
    messages.value.push(botMsg)

    const botIndex = messages.value.length - 1
    currentStream.value = ''
    toolStatus.value = ''
    const ctrl = new AbortController()
    const requestId = crypto.randomUUID()
    controller = ctrl
    currentRequestId = requestId
    streaming.value = true
    scrollToBottom()

    // 气泡守卫：切会话/清空后组已失效，回调直接丢弃。拆行组模型下原消息对象恒为
    // 组尾（数组最后一条）——流式期间 proactive 会被 busy 暂存不会插入，末条即本组。
    // 不能用对象引用相等判定：reactive 数组读出的是 Proxy 包装，原始 botMsg 永不 ===。
    let tailIndex = botIndex
    const bubble = (): Message | undefined => {
      const last = messages.value[tailIndex]
      return messages.value.length - 1 === tailIndex && last && last.role === 'bot' ? last : undefined
    }
    // 拆行状态：tailLine 是尚未写完的当前行（显示在组尾气泡），已完成的整行
    // 定型为续条插到组尾之前——模拟「一句一发」的节奏（botSplit.ts 模块头）。
    let tailLine = ''
    const resetGroup = (): void => {
      tailLine = ''
      messages.value.splice(botIndex, messages.value.length - botIndex, botMsg)
      botMsg.content = ''
      tailIndex = messages.value.length - 1
    }
    // 以最终全文权威重拆整组：流式期间的逐步拆行只是视觉预览，done 才是后端落库的最终文本。
    const rebuildGroup = (fullText: string): void => {
      tailLine = ''
      const lines = splitBotText(fullText)
      if (!lines) {
        messages.value.splice(botIndex, messages.value.length - botIndex, botMsg)
        botMsg.content = fullText
        tailIndex = messages.value.length - 1
        return
      }
      const parts: Message[] = lines.slice(0, -1).map(line => ({
        role: 'bot' as const, content: line, ephemeral: sendEphemeral, ts: botMsg.ts, continuation: true,
      }))
      botMsg.content = lines[lines.length - 1]
      messages.value.splice(botIndex, messages.value.length - botIndex, ...parts, botMsg)
      tailIndex = messages.value.length - 1
    }
    const pushFinishedLine = (line: string, ephemeral: boolean, ts: number): void => {
      messages.value.splice(messages.value.length - 1, 0, {
        role: 'bot', content: line, ephemeral, ts, continuation: true,
      })
      tailIndex += 1
    }

    try {
      await streamChat(text, curSessionId, ctrl.signal, {
        onPiece: (piece) => {
          const b = bubble()
          if (!b) return
          currentStream.value += piece
          tailLine += piece
          const lines = tailLine.split('\n')
          tailLine = lines.pop() ?? ''
          for (const line of lines) {
            if (line.trim()) pushFinishedLine(line.trim(), sendEphemeral, botMsg.ts)
          }
          b.content = tailLine
          scrollToBottom()
        },
        onTool: ev => handleToolEvent(ev, bubble, resetGroup),
        onDone: (done) => {
          const b = bubble()
          if (!b) return
          if (!done && !b.image && !b.draft) {
            messages.value.splice(botIndex, messages.value.length - botIndex)
            currentStream.value = ''
            streaming.value = false
            scrollToBottom()
            return
          }
          rebuildGroup(done)
          currentStream.value = done
          streaming.value = false
          autoPlayTts(done, ttsKey(b, messages.value.length - 1))
          scrollToBottom()
        },
        onError: (err) => {
          const b = bubble()
          if (!b) return
          b.content = '⚠️ ' + err
          streaming.value = false
        },
        onReset: () => {
          if (!bubble()) return
          currentStream.value = ''
          resetGroup()
        },
        onImageStart: () => {
          const b = bubble()
          if (b) b.content = '🎨 正在画图，稍等一下…'
        },
        onImageUrl: (url) => {
          const b = bubble()
          if (!b) return
          // 与后端持久化格式保持一致：图片挂在当前 bot 消息上（后端只存一条
          // content+image 的 bot 消息），不再额外 push 一条气泡，避免刷新后布局变化。
          b.image = url
          scrollToBottom()
        },
        onExplanation: (value) => {
          const b = bubble()
          if (b) b.explanation = value
        },
        onDraft: (value) => {
          const b = bubble()
          if (b) b.draft = value
        },
        onConfirmRequest: (req) => { pendingConfirm.value.push(req) },
      }, null, requestId, sendEphemeral, opts.regenerate === true)
    } catch (e: unknown) {
      const b = bubble()
      if ((e as Error).name === 'AbortError' && b && !b.content) b.content = '（已停止）'
      else if ((e as Error).name !== 'AbortError' && b) b.content = '（网络错误：' + (e as Error).message + '）'
    } finally {
      busy.value = false
      streaming.value = false
      toolStatus.value = ''
      if (controller === ctrl) controller = null
      if (currentRequestId === requestId) currentRequestId = null
      flushPendingProactive()
      if (!sendEphemeral) {
        options.onTurnSettled?.()
        void refreshVisualState(options.personaId?.() || '').catch(() => {
          // 视觉状态刷新失败保留上一帧：回复已经落地，不因此回滚会话
        })
      }
    }
  }

  function onKeydown(e: KeyboardEvent): void {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'f' && e.shiftKey) {
      e.preventDefault()
      openSearch()
      return
    }
    if (e.key === 'Escape' && searchOpen.value) closeSearch()
  }

  function stop(): void {
    const requestId = currentRequestId
    if (requestId) void apiFetch(`/api/chat/${encodeURIComponent(requestId)}/cancel`, { method: 'POST' })
    controller?.abort()
  }

  function handleToolEvent(ev: ToolProgressEvent, bubble?: () => Message | undefined, onGroupReset?: () => void): void {
    // 过渡语：工具选择轮模型说的话先上屏（等价 onPiece），消灭「正在思考…」盲等
    if (ev.type === 'interim') {
      const b = bubble?.()
      if (!b || !ev.text) return
      currentStream.value += ev.text
      b.content = currentStream.value
      scrollToBottom()
      return
    }
    // 最终正文流式前清空过渡语；拆行组下同时把组重置回单条空原对象，
    // 否则过渡语期间拆出的续行会与新正文拼接错位。
    if (ev.type === 'interim_reset') {
      if (!bubble?.()) return
      currentStream.value = ''
      onGroupReset?.()
      return
    }
    if (ev.type === 'thinking') toolStatus.value = '正在思考…'
    else if (ev.type === 'tool') toolStatus.value = TOOL_LABELS[ev.name || ''] || `正在调用 ${ev.name}…`
    else if (ev.type === 'tool_done') toolStatus.value = '正在整理回复…'
  }

  function resolveConfirm(requestId: string): void {
    pendingConfirm.value = pendingConfirm.value.filter(item => item.request_id !== requestId)
  }

  async function regenerateLast(): Promise<void> {
    if (!canRegenerate.value) return
    const original = lastGroupText()
    busy.value = true
    actionError.value = ''
    // 只截掉最后那条 bot 回复（保留 user 消息）；连点由后端 60s 节流挡住（DF-8）。
    const removed = await truncateSession(dataMessageCount() - 1)
    if (removed === null) {
      busy.value = false
      actionError.value = '重新生成失败：截断没有成功，稍后再试'
      return
    }
    popLastGroup()
    await runBotStream(original, { ephemeral: false, regenerate: true })
  }

  function editLastUser(): void {
    if (!canEditLastUser.value) return
    const last = messages.value[messages.value.length - 1]
    const text = last.content
    void truncateSession(dataMessageCount() - 1).then((removed) => {
      if (removed === null) {
        actionError.value = '编辑失败：截断没有成功，稍后再试'
        return
      }
      messages.value.pop()
      // 文本填回输入框，用户改完手动发送（走完全正常的发送路径）
      input.value = text
    })
  }

  async function handleImageFile(file: File | null): Promise<void> {
    if (!file || busy.value || initializing.value) return
    busy.value = true
    // 占位：先放一张空 user 气泡，识图结果返回后再填充完整文案，
    // 保证「当场显示」与「后端落库」用的是同一句文案（刷新/归档后一致，不产生错位）。
    const userMsg: Message = { role: 'user', content: '（发送了一张图片）', ts: Date.now() / 1000 }
    messages.value.push(userMsg)
    const botMsg: Message = { role: 'bot', content: '', ts: Date.now() / 1000 }
    messages.value.push(botMsg)
    const botIndex = messages.value.length - 1
    // 每流独立 AbortController，但统一挂到 controller 供 stop()/切会话 abort；
    // finally 用「controller === ctrl」守卫，避免本流结束时误清其他流的引用。
    const ctrl = new AbortController()
    const requestId = crypto.randomUUID()
    controller = ctrl
    currentRequestId = requestId
    streaming.value = true
    toolStatus.value = ''
    let tailIndex = botIndex
    const bubble = (): Message | undefined => {
      const last = messages.value[tailIndex]
      return messages.value.length - 1 === tailIndex && last && last.role === 'bot' ? last : undefined
    }
    let tailLine = ''
    const resetGroup = (): void => {
      tailLine = ''
      messages.value.splice(botIndex, messages.value.length - botIndex, botMsg)
      botMsg.content = ''
      tailIndex = messages.value.length - 1
    }
    const rebuildGroup = (fullText: string): void => {
      tailLine = ''
      const lines = splitBotText(fullText)
      if (!lines) {
        messages.value.splice(botIndex, messages.value.length - botIndex, botMsg)
        botMsg.content = fullText
        tailIndex = messages.value.length - 1
        return
      }
      const parts: Message[] = lines.slice(0, -1).map(line => ({
        role: 'bot' as const, content: line, ts: botMsg.ts, continuation: true,
      }))
      botMsg.content = lines[lines.length - 1]
      messages.value.splice(botIndex, messages.value.length - botIndex, ...parts, botMsg)
      tailIndex = messages.value.length - 1
    }
    try {
      const { description: desc, imageUrl } = await uploadVision(file)
      if (!bubble()) return
      // 识图成功：把图片挂到 user 消息上（缩略图），文案与后端持久化一致。
      if (imageUrl) userMsg.image = imageUrl
      // 当场展示的 user 文案 = 后端落库的文案：描述按人格卡第 12 条标为背景参考，
      // 引用转义保留内容边界；不把模型的操作指令当作用户说的话。
      const text = `（我发了一张图片。视觉模型提供的图片背景参考，可能不准确：${JSON.stringify(desc)}）`
      userMsg.content = text
      // 用整体替换强制触发重渲染：否则改的是 push 进去的原始对象引用，
      // 要等 bot 第一条流式片段到达才会"刷"成完整描述。
      const userIndex = messages.value.indexOf(userMsg)
      if (userIndex >= 0) messages.value[userIndex] = { ...userMsg }
      await streamChat(text, curSessionId, ctrl.signal, {
        onPiece: (piece) => {
          const b = bubble()
          if (!b) return
          tailLine += piece
          const lines = tailLine.split('\n')
          tailLine = lines.pop() ?? ''
          for (const line of lines) {
            if (line.trim()) {
              messages.value.splice(messages.value.length - 1, 0, {
                role: 'bot', content: line.trim(), ts: botMsg.ts, continuation: true,
              })
              tailIndex += 1
            }
          }
          b.content = tailLine
          scrollToBottom()
        },
        onTool: ev => handleToolEvent(ev, bubble, resetGroup),
        onDone: (done) => {
          const b = bubble()
          if (!b) return
          if (!done && !b.image && !b.draft) {
            messages.value.splice(botIndex, messages.value.length - botIndex)
            streaming.value = false
            scrollToBottom()
            return
          }
          rebuildGroup(done)
          streaming.value = false
          autoPlayTts(done, ttsKey(b, messages.value.length - 1))
          scrollToBottom()
        },
        onError: (err) => {
          const b = bubble()
          if (!b) return
          b.content = '⚠️ ' + err
          streaming.value = false
        },
        onReset: () => {
          if (!bubble()) return
          resetGroup()
        },
        onExplanation: (value) => {
          const b = bubble()
          if (b) b.explanation = value
        },
        onDraft: (value) => {
          const b = bubble()
          if (b) b.draft = value
        },
      }, imageUrl, requestId)
    } catch (e: unknown) {
      const b = bubble()
      if ((e as Error).name === 'AbortError' && b && !b.content) b.content = '（已停止）'
      else if ((e as Error).name !== 'AbortError' && b) b.content = '⚠️ ' + (e as Error).message
    } finally {
      busy.value = false
      streaming.value = false
      toolStatus.value = ''
      if (controller === ctrl) controller = null
      if (currentRequestId === requestId) currentRequestId = null
      flushPendingProactive()
      options.onTurnSettled?.()
      void refreshVisualState(options.personaId?.() || '').catch(() => {
        // 视觉状态刷新失败保留上一帧（识图轮已落账，不打断会话）
      })
    }
  }

  // 久别问候：挂载时问后端「是否久别归来」，返回问候语则作为 bot 消息即时展示。
  // 后端已持久化该问候到会话历史，这里只负责当场显示，刷新后仍能读到。
  async function checkGreeting(sessionId: string | null): Promise<void> {
    if (!sessionId) return
    const seq = loadSeq
    try {
      const r = await apiFetch(`/api/greeting?session_id=${encodeURIComponent(sessionId)}`)
      const d = await r.json()
      if (!d.ok || !d.greeting) return
      // P3-48：问候请求要等后端 LLM 生成（可达数秒）——归档/切会话（loadSeq 已变）
      // 或正在流式回复时不再直接插入视图；消息已落库，重开会话仍可见。
      if (seq !== loadSeq || busy.value || streaming.value) return
      const message: Message = { role: 'bot', content: d.greeting, ts: Date.now() / 1000 }
      messages.value.push(...splitMessageForDisplay(message))
      autoPlayTts(message.content, ttsKey(messages.value[messages.value.length - 1], messages.value.length - 1))
      scrollToBottom()
    } catch {
      // 问候失败不影响主流程（不是用户操作失败，不占错误提示位）
    }
  }

  // ---- 主动性 SSE 长连接（菟菚主动开口 + 桌面通知）----
  function startInitiativeStream(): void {
    stopInitiativeStream()
    if (!curSessionId) return
    initiativeSource = openInitiativeStream(
      curSessionId,
      message => handleProactiveMessage(message),
      () => {
        // SSE 断开（网络抖动/服务重启）：EventSource 会自动重连，这里仅留白，
        // 不做额外处理，避免与自动重连冲突
      },
    )
  }

  function stopInitiativeStream(): void {
    if (!initiativeSource) return
    initiativeSource.close()
    initiativeSource = null
  }

  // 与消息列表最后一条 content 比对去重（与数据库端「最后一条 bot content 相同
  // 则跳过」的幂等逻辑一致），避免组件重挂载后同一条消息被 SSE 首帧 + 主进程转发推成两条。
  function isDuplicateProactive(message: ProactiveMessage): boolean {
    const last = messages.value[messages.value.length - 1]
    return !!last
      && last.role === 'bot'
      && lastGroupText() === message.text
      && (last.image ?? null) === (message.image ?? null)
  }

  function handleProactiveMessage(input: ProactiveMessage | string): void {
    const message: ProactiveMessage = typeof input === 'string'
      ? { text: input, image: null }
      : { text: input.text, image: input.image ?? null }
    if (!message.text) return
    if (isDuplicateProactive(message)) return
    // 生成中（busy/streaming）：不打断当前流，暂存到 pendingProactive，
    // 流结束或 busy 释放后补插气泡；消息已落库，刷新也不会丢。
    if (busy.value || streaming.value) {
      const dup = pendingProactive.some(
        item => item.text === message.text && (item.image ?? null) === (message.image ?? null),
      )
      if (!dup) pendingProactive.push(message)
      return
    }
    // 追加为 bot 消息气泡。主动消息后端已写入会话 messages 表（落库 + 幂等），
    // 这里即时展示；拆行显示与回复/问候同口径（botSplit.ts 模块头）。
    const botMessage: Message = {
      role: 'bot', content: message.text, image: message.image ?? null, ts: Date.now() / 1000,
    }
    messages.value.push(...splitMessageForDisplay(botMessage))
    autoPlayTts(botMessage.content, ttsKey(messages.value[messages.value.length - 1], messages.value.length - 1))
    scrollToBottom()
    // 桌面通知：页面隐藏时 SSE 会先消费消息，主进程轮询再取时就已空 → 通知丢失。
    // 这里主动请求一次系统通知，主进程 notify 里按 lastNotifiedText 去重，不会双弹。
    if (document.hidden) {
      void window.electronAPI?.notify(options.personaName?.() || '助手', message.text)
    }
  }

  // 流结束 / busy 释放后，若有暂存的主动消息则补插（避免静默丢失展示）
  function flushPendingProactive(): void {
    if (!pendingProactive.length || busy.value || streaming.value) return
    const queued = pendingProactive
    pendingProactive = []
    for (const message of queued) handleProactiveMessage(message)
  }

  // ---- D11 离线补算回放（逐条、可跳过）----
  function skipRecap(): void { recapSkip = true }

  async function replayOfflineRecap(): Promise<void> {
    try {
      const r = await apiFetch('/api/offline-recap')
      const d = await r.json()
      if (!d?.ok || !d.pending || !Array.isArray(d.events) || !d.events.length) return
      recapSkip = false
      recapReplaying.value = true
      const sleep = (ms: number) => new Promise<void>(resolve => setTimeout(resolve, ms))
      try {
        if (d.opening) {
          handleProactiveMessage(String(d.opening))
          await sleep(1500)
        }
        for (const ev of d.events) {
          if (recapSkip) break
          const line = ev.summary
            ? String(ev.text)
            : `（${String(ev.at || '').slice(5, 16)}）${String(ev.text)}`
          handleProactiveMessage(line)
          await sleep(1200)
        }
      } finally {
        recapReplaying.value = false
      }
      void apiFetch('/api/offline-recap/ack', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action: recapSkip ? 'skip' : 'delivered' }),
      })
    } catch {
      // 离线补算是锦上添花，失败静默（不占错误提示位，下次启动再试）
    }
  }

  // NP-06：首次运行向导完成后的输入预填（与 tztuzhan:config-saved 同款轻量事件通道）
  function onPrefillInput(event: Event): void {
    const text = (event as CustomEvent<string>).detail
    if (!text) return
    input.value = text
    requestAnimationFrame(() => document.querySelector<HTMLTextAreaElement>('.inputbar textarea')?.focus())
  }

  watch(() => options.sessionId?.(), (value) => {
    // 单一会话：sessionId 恒为 'current'，切到同值直接跳过，避免打断流式生成
    if (value === curSessionId) return
    if (streaming.value) {
      controller?.abort()
      streaming.value = false
    }
    pendingConfirm.value = []
    void loadMessages(value ?? null)
    // 切会话后重建 SSE 长连接（订阅新会话的主动消息）
    startInitiativeStream()
    // 同步主进程的当前会话（关窗后主进程据此轮询主动消息）
    void window.electronAPI?.setActiveSession(value ?? null)
  })

  // 归档成功后（父组件 reloadKey 自增）强制清空并重载当前会话
  watch(() => options.reloadKey?.(), () => {
    if (streaming.value) {
      controller?.abort()
      streaming.value = false
    }
    pendingConfirm.value = []
    currentStream.value = ''
    void loadMessages(curSessionId)
  })

  async function mount(): Promise<void> {
    const sessionId = options.sessionId?.() ?? null
    try {
      await loadMessages(sessionId)
    } finally {
      // 历史加载前不允许发消息，避免极速输入被稍后返回的空历史覆盖。
      initializing.value = false
    }
    // 久别问候可以慢慢生成，不阻塞用户输入
    void checkGreeting(sessionId)
    // 主动性 SSE 长连接 + 主进程轮询兜底
    startInitiativeStream()
    void window.electronAPI?.setActiveSession(sessionId)
    unsubscribeInitiativeIpc = window.electronAPI?.onInitiativeMessage(message => handleProactiveMessage(message))
    // 38项#25 截图求助热键：主进程抓屏推送 PNG → 转 File 走既有识图发送链路。
    unsubscribeShotIpc = window.electronAPI?.onHotkeyScreenshot((shot) => {
      ;(window as Window & { __pendingShot?: unknown }).__pendingShot = null
      void handleImageFile(new File([shot.buffer], shot.name, { type: 'image/png' }))
    })
    // 不在聊天页时由 App 暂存，挂载时在此消费——按了热键切回来截图不丢。
    const pendingShot = (window as Window & { __pendingShot?: { buffer: ArrayBuffer; name: string } | null }).__pendingShot
    if (pendingShot) {
      ;(window as Window & { __pendingShot?: unknown }).__pendingShot = null
      void handleImageFile(new File([pendingShot.buffer], pendingShot.name, { type: 'image/png' }))
    }
    // D11 离线补算：重开后把她离线期间的日子逐条说给你（可跳过）；不阻塞输入
    void replayOfflineRecap()
    document.addEventListener('keydown', onKeydown)
    window.addEventListener('tztuzhan:prefill-input', onPrefillInput)
  }

  function dispose(): void {
    stopTts()
    stopInitiativeStream()
    unsubscribeInitiativeIpc?.()
    unsubscribeInitiativeIpc = undefined
    unsubscribeShotIpc?.()
    unsubscribeShotIpc = undefined
    document.removeEventListener('keydown', onKeydown)
    window.removeEventListener('tztuzhan:prefill-input', onPrefillInput)
  }

  return {
    messages,
    input,
    ephemeralMode,
    busy,
    initializing,
    streaming,
    currentStream,
    toolStatus,
    pendingConfirm,
    actionError,
    recapReplaying,
    dismissArchiveHint,
    chatEl,
    searchOpen,
    searchQuery,
    groupPositions,
    canRegenerate,
    canEditLastUser,
    isGenerating,
    showArchiveHint,
    matchSummary,
    ttsKey,
    loadMessages,
    send,
    stop,
    resolveConfirm,
    handleImageFile,
    regenerateLast,
    editLastUser,
    checkGreeting,
    startInitiativeStream,
    stopInitiativeStream,
    replayOfflineRecap,
    skipRecap,
    scrollToBottom,
    setMessageEl,
    setScroller,
    openSearch,
    closeSearch,
    runSearch,
    jumpMatch,
    isMatch,
    isActive,
    onKeydown,
    onPrefillInput,
    mount,
    dispose,
  }
}

/** 应用级共享的会话态（Pinia 包装）：只在真有 Pinia 时被 useChatSession 采用 */
export const useChatStore = defineStore('chat', () => {
  const session = shallowRef<ChatSession | null>(null)

  function ensure(options: ChatSessionOptions = {}): ChatSession {
    if (!session.value) session.value = createChatSession(options)
    return session.value
  }

  function reset(): void {
    session.value?.dispose()
    session.value = null
  }

  return { session, ensure, reset }
})

/**
 * ChatView 唯一入口：真的注入了 Pinia（应用运行态）就复用应用级共享实例，
 * 否则（单测 / 独立挂载）就地造一份独立实例——两种环境返回值形状完全一致。
 */
export function useChatSession(options: ChatSessionOptions = {}): ChatSession {
  if (hasAppPinia()) return useChatStore().ensure(options)
  return createChatSession(options)
}
