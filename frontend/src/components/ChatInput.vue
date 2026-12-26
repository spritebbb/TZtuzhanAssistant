<script setup lang="ts">
// Phase 3 · Slice 3.3 —— 高透毛玻璃悬浮输入岛（449 行 → 只留输入与工具入口）
// props/emits 与原文件 100% 兼容（ChatInput.test 的 15 条断言逐条不走样）；
// 语音（STT）、连续语音对话与权限处理都在 composables/useChatInputMedia。
import { ref } from 'vue'
import { useChatInputMedia } from '../composables/useChatInputMedia'

const input = defineModel<string>('input', { required: true })
const ephemeral = defineModel<boolean>('ephemeral', { default: false })
const emit = defineEmits<{ send: []; stop: []; file: [f: File | null] }>()
const props = defineProps<{ busy: boolean; streaming: boolean; personaName?: string }>()

const fileInput = ref<HTMLInputElement | null>(null)
const { sttBridge, sttState, sttHint, voiceChat, micTitle, toggleMic, toggleVoiceChat } = useChatInputMedia({
  input,
  onAutoSend: () => emit('send'),
})

// Enter 发送（NP-01/NP-02）：中文输入法组合中的 Enter（选词/上屏）不发送，也不拦截默认行为；
// keyCode 229 兜底旧式 IME。生成期间允许预打字，但 Enter 不发送也不产生换行。
function onEnterKey(e: KeyboardEvent): void {
  if (e.isComposing || e.keyCode === 229) return
  e.preventDefault()
  if (props.busy) return
  emit('send')
}

// 快捷指令面板：一句话说清能干什么，点一下只预填草稿（不替用户发送）
const shortcutsOpen = ref(false)
const SHORTCUTS: ReadonlyArray<{ icon: string; label: string; prompt: string }> = [
  { icon: '⛅', label: '查天气', prompt: '帮我查一下今天襄阳的天气' },
  { icon: '🎨', label: '画张图', prompt: '帮我画一张好看的图' },
  { icon: '🔎', label: '联网搜索', prompt: '帮我搜索一下最新信息：' },
  { icon: '📝', label: '写作文案', prompt: '帮我写一份关于菟丝子的文案' },
  { icon: '📋', label: '整理要点', prompt: '帮我整理一下这段内容的要点：' },
  { icon: '🖥️', label: '查本机状态', prompt: '帮我看看本机的系统状态' },
  { icon: '🌿', label: '聊菟丝子', prompt: '聊聊菟丝子吧' },
  { icon: '🧠', label: '回忆一下', prompt: '你还记得我们之前聊过的什么吗？' },
]
function useShortcut(prompt: string): void {
  input.value = prompt
  shortcutsOpen.value = false
}
function onFileChange(event: Event): void {
  emit('file', (event.target as HTMLInputElement).files?.[0] || null)
}
</script>

<template>
  <div class="inputbar">
    <div v-if="shortcutsOpen" class="shortcuts glass-island">
      <div class="sc-head">
        <span>快捷指令</span>
        <button class="sc-close" aria-label="收起快捷指令" @click="shortcutsOpen = false">✕</button>
      </div>
      <div class="sc-grid">
        <button v-for="item in SHORTCUTS" :key="item.label" class="sc-item" @click="useShortcut(item.prompt)">
          <span class="sc-ic">{{ item.icon }}</span><span class="sc-label">{{ item.label }}</span>
        </button>
      </div>
      <button
        class="privacy-toggle"
        :class="{ active: ephemeral }"
        :aria-pressed="ephemeral"
        :disabled="busy || streaming"
        title="仅本轮生效：消息和回复不进入会话、记忆、画像、日记或关系状态"
        @click="ephemeral = !ephemeral"
      >{{ ephemeral ? '本轮不留痕 · 已开启' : '本轮不留痕' }}</button>
    </div>

    <div class="input-box glass-island">
      <input ref="fileInput" type="file" accept="image/*" class="sr-only" @change="onFileChange" />
      <button class="icon-btn" title="快捷指令" @click="shortcutsOpen = !shortcutsOpen">
        <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M4 6h16M4 12h16M4 18h16" /></svg>
      </button>
      <button class="icon-btn" :disabled="ephemeral" :title="ephemeral ? '不留痕模式不上传图片' : '识图：上传图片让' + (personaName || '助手') + '看看'" @click="fileInput?.click()">
        <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="4" /><circle cx="8.5" cy="8.5" r="1.5" /><path d="M21 15l-5-5L5 21" /></svg>
      </button>
      <button class="icon-btn mic-btn" :class="{ recording: sttState === 'recording' }" :disabled="!sttBridge || busy || sttState === 'busy'" :title="micTitle" aria-label="语音输入" @click="toggleMic">
        <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="2" width="6" height="12" rx="3" /><path d="M5 10v1a7 7 0 0 0 14 0v-1" /><path d="M12 18v4" /></svg>
      </button>
      <button v-if="sttBridge" class="voice-mode-btn" :class="{ on: voiceChat }" :aria-pressed="voiceChat" :title="voiceChat ? '语音对话中：说完自动发送，回复自动朗读。再点一次退出' : '开启语音对话：说完自动发送、回复自动朗读'" aria-label="语音对话模式" @click="toggleVoiceChat">◈</button>
      <span v-if="sttHint" class="stt-hint">{{ sttHint }}</span>
      <textarea v-model="input" rows="1" :aria-label="'给' + (personaName || '助手') + '的消息'" :placeholder="'和' + (personaName || '助手') + '说点什么…（Enter 发送，Shift+Enter 换行）'" @keydown.enter.exact="onEnterKey"></textarea>
      <button v-if="streaming" class="btn stop" aria-label="停止生成" @click="emit('stop')">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><rect x="6" y="6" width="12" height="12" rx="2" /></svg>
      </button>
      <button class="btn send" :disabled="busy" @click="emit('send')">
        <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M22 2L11 13" /><path d="M22 2l-7 20-4-9-9-4 20-7z" /></svg>
        <span>发送</span>
      </button>
    </div>
    <div class="inputbar-foot">
      <span class="foot-status" :class="{ live: streaming }"><span class="dot"></span>{{ streaming ? '正在输入…' : '菟丝缠绕' }}</span>
    </div>
  </div>
</template>

<style scoped>
.inputbar { padding: var(--space-3) var(--space-5) 14px; flex-shrink: 0; position: relative; }
.input-box {
  display: flex; align-items: flex-end; gap: 6px; padding: 9px 11px;
  border-radius: var(--radius-xl); border: 1px solid var(--border-glass);
  box-shadow: inset 0 1px 0 var(--glass-inner-highlight), var(--shadow-glass-md);
  transition: border-color 200ms var(--ease-out-expo), box-shadow 200ms var(--ease-out-expo);
}
/* 聚焦：外溢一圈品牌光环（不靠换底色，暗亮两套主题都成立） */
.input-box:focus-within {
  border-color: var(--ring-focus);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--ring-focus) 42%, transparent), var(--shadow-glass-md);
}
.sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
.icon-btn {
  display: flex; align-items: center; justify-content: center; width: 36px; height: 36px;
  flex-shrink: 0; border-radius: var(--radius-sm); background: none; border: none;
  color: var(--text-secondary); cursor: pointer; transition: background-color 180ms var(--ease-out-expo), color 180ms var(--ease-out-expo);
}
.icon-btn:hover { background: var(--brand-soft); color: var(--text-brand); }
.icon-btn:disabled { opacity: 0.35; cursor: not-allowed; }
.mic-btn.recording { color: var(--text-brand); background: var(--brand-soft); }
.mic-btn.recording svg { animation: micPulse 1.4s ease-in-out infinite; }
.voice-mode-btn {
  width: 28px; height: 36px; flex-shrink: 0; cursor: pointer; font-size: var(--font-sm);
  border: 1px solid transparent; border-radius: var(--radius-sm); background: none; color: var(--text-muted);
}
.voice-mode-btn:hover { color: var(--text-brand); background: var(--brand-soft); }
.voice-mode-btn.on { color: var(--text-brand); border-color: var(--ring-focus); background: var(--brand-soft); }
.stt-hint { font-size: var(--font-xs); color: var(--text-muted); max-width: 160px; align-self: center; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
textarea {
  flex: 1; min-width: 0; background: transparent; border: none; outline: none; resize: none;
  padding: var(--space-2) 6px; color: var(--text-primary); font: inherit;
  font-size: var(--font-md); line-height: 1.55; max-height: 140px;
}
textarea::placeholder { color: var(--text-muted); }
.btn {
  display: inline-flex; align-items: center; justify-content: center; gap: 6px; flex-shrink: 0;
  border: none; border-radius: var(--radius-md); cursor: pointer; font-weight: 600;
  transition: background-color 180ms var(--ease-out-expo), transform 180ms var(--ease-out-expo);
}
/* 撞色实心发送按钮 */
.send { background: var(--brand-solid); color: var(--text-on-brand); padding: 0 20px; height: 38px; font-size: var(--font-md); }
.send:hover { background: var(--brand-solid-hover); transform: translateY(-1px); }
.send:disabled { opacity: 0.5; cursor: not-allowed; transform: none; }
.stop { background: var(--status-danger-soft); color: var(--status-danger); width: 38px; height: 38px; }
.stop:hover { background: color-mix(in srgb, var(--status-danger) 26%, transparent); }
.inputbar-foot { display: flex; align-items: center; justify-content: flex-end; padding: 6px 6px 0; }
.foot-status { display: inline-flex; align-items: center; gap: 5px; font-size: var(--font-xs); color: var(--text-muted); }
.foot-status .dot { width: 7px; height: 7px; border-radius: var(--radius-full); background-color: var(--brand-solid); }
.foot-status.live { color: var(--text-brand); }
.foot-status.live .dot { animation: micPulse 1.2s ease-in-out infinite; }
.shortcuts {
  position: absolute; left: var(--space-5); right: var(--space-5); bottom: calc(100% - 6px); z-index: var(--z-popover);
  border-radius: var(--radius-md); padding: var(--space-3); box-shadow: var(--shadow-glass-lg);
  animation: islandIn 220ms var(--ease-out-expo) both;
}
.sc-head { display: flex; align-items: center; justify-content: space-between; font-size: var(--font-sm); font-weight: 700; color: var(--text-secondary); margin-bottom: 10px; }
.sc-close { border: none; background: none; color: var(--text-muted); cursor: pointer; padding: 2px 6px; border-radius: var(--radius-xs); }
.sc-close:hover { background: var(--status-danger-soft); color: var(--status-danger); }
.sc-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(120px, 1fr)); gap: var(--space-2); }
.sc-item {
  display: flex; align-items: center; gap: var(--space-2); padding: 9px 12px; font: inherit;
  font-size: var(--font-sm); border-radius: var(--radius-sm); border: 1px solid var(--border-subtle);
  background: var(--surface-subtle); color: var(--text-secondary); cursor: pointer;
  transition: transform 160ms var(--ease-out-expo), color 160ms var(--ease-out-expo);
}
.sc-item:hover { border-color: var(--ring-focus); color: var(--text-brand); background: var(--brand-soft); transform: translateY(-1px); }
.sc-label { white-space: nowrap; }
.privacy-toggle {
  margin-top: 10px; padding: 3px 8px; border-radius: var(--radius-full); font: inherit; cursor: pointer;
  font-size: var(--font-xs); border: 1px solid transparent; background: transparent; color: var(--text-muted);
}
.privacy-toggle:hover { color: var(--text-secondary); border-color: var(--border-subtle); }
.privacy-toggle.active { color: var(--text-brand); border-color: var(--ring-focus); background: var(--brand-soft); }
.privacy-toggle:disabled { opacity: 0.55; cursor: default; }
@keyframes micPulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.45; } }
@keyframes islandIn { from { opacity: 0; transform: translateY(8px); } to { opacity: 1; transform: none; } }
@media (max-width: 768px) {
  .inputbar { padding: var(--space-2) 10px 10px; }
  .send span { display: none; }
  .send { padding: 0 14px; }
  .shortcuts { left: 10px; right: 10px; }
}
@media (prefers-reduced-motion: reduce) {
  .mic-btn.recording svg, .foot-status.live .dot, .shortcuts { animation: none; }
  .icon-btn, .send, .sc-item, .input-box { transition: none; }
}
</style>
