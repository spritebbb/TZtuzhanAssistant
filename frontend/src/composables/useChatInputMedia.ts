/**
 * Phase 3 · Slice 3.3 —— 输入岛的语音 / 媒体能力（从 ChatInput.vue 抽离）
 *
 * 桌面版走 preload 注入的 tuzhanStt 桥 + 本地 worker 转写（音频不出本机）；
 * PWA/网页无桥 → 麦克风按钮禁用并说明是桌面能力。
 * 硬约束：识别结果只回填草稿（连续语音模式除外），绝不直接喂意图/工具。
 */
import { computed, onBeforeUnmount, ref, type ComputedRef, type Ref } from 'vue'

import { desktopSttBridge, PcmRecorder } from '../utils/stt'
import { setTtsAutoPlay, stopTts } from '../utils/tts'

export type SttState = 'idle' | 'recording' | 'busy' | 'denied'

export interface ChatInputMediaOptions {
  /** 草稿 ref（v-model:input）：识别结果写回这里 */
  input: Ref<string>
  /** 连续语音模式：说完立刻发（父层 send 读已更新的 v-model） */
  onAutoSend: () => void
}

export interface ChatInputMedia {
  sttBridge: ReturnType<typeof desktopSttBridge>
  sttState: Ref<SttState>
  sttHint: Ref<string>
  voiceChat: Ref<boolean>
  micTitle: ComputedRef<string>
  toggleMic: () => Promise<void>
  toggleVoiceChat: () => void
}

const VOICE_CHAT_KEY = 'tuzhan-voice-chat'

export function useChatInputMedia(options: ChatInputMediaOptions): ChatInputMedia {
  const sttBridge = desktopSttBridge()
  const sttState = ref<SttState>('idle')
  const sttHint = ref('')
  let recorder: PcmRecorder | null = null
  let sttGen = 0 // 迟到结果丢弃：卸载/重开后旧请求的结果不再回填

  // 连续语音对话：开启后说完自动发送；开始录音时停掉正在播的 TTS（v1 打断规则）；
  // 回复自动朗读联动开启（关闭模式不动用户已有的朗读偏好）。
  const voiceChat = ref(false)
  try {
    voiceChat.value = localStorage.getItem(VOICE_CHAT_KEY) === '1'
  } catch {
    // 存储不可用（隐私模式）：本次会话按关闭处理，不打断语音按钮
  }

  function toggleVoiceChat(): void {
    if (!sttBridge) return
    voiceChat.value = !voiceChat.value
    try {
      localStorage.setItem(VOICE_CHAT_KEY, voiceChat.value ? '1' : '0')
    } catch {
      // 存储不可用：开关本次会话内仍生效，只是下次启动不记得
    }
    if (voiceChat.value) setTtsAutoPlay(true) // 语音对话没有朗读就不闭环
  }

  if (sttBridge) {
    sttBridge.onEvent((ev) => {
      if (ev.op === 'final' && ev.text) {
        options.input.value = options.input.value ? `${options.input.value}${ev.text}` : ev.text
        sttState.value = 'idle'
        if (voiceChat.value && options.input.value.trim()) options.onAutoSend()
        return
      }
      if (ev.op === 'error') {
        sttState.value = 'idle'
        sttHint.value = ev.message || '本地转写失败'
      }
    })
  }

  const micTitle = computed(() => {
    if (!sttBridge) return '语音输入是桌面版本地能力，网页版不可用'
    if (sttState.value === 'recording') return '说完点这里：转成文字草稿（不自动发送）'
    if (sttState.value === 'denied') return '麦克风权限被拒绝'
    return '语音输入（本地转写，音频不出本机）'
  })

  async function toggleMic(): Promise<void> {
    if (!sttBridge) return
    if (sttState.value === 'recording') {
      sttState.value = 'busy'
      sttHint.value = ''
      await recorder?.stop()
      recorder = null
      await sttBridge.stop() // final 经事件回填草稿
      return
    }
    if (sttState.value === 'busy') return
    if (voiceChat.value) stopTts() // 连续语音：说话时停掉她正在播的语音（v1 打断规则）
    sttGen += 1
    const gen = sttGen
    try {
      recorder = new PcmRecorder()
      // 先拿麦克风权限，再开 worker 请求：权限失败不创建空请求
      await recorder.start((chunk) => {
        if (gen === sttGen) sttBridge?.pushAudio(chunk)
      })
    } catch {
      await recorder?.stop()
      recorder = null
      sttState.value = 'denied'
      return
    }
    const started = await sttBridge.start({ language: 'zh', modelRef: 'base' })
    if (!started.ok) {
      await recorder?.stop()
      recorder = null
      sttHint.value = started.error || '本地语音识别不可用（需先在设置下载模型）'
      return
    }
    sttState.value = 'recording'
  }

  onBeforeUnmount(() => {
    sttGen += 1
    void recorder?.stop()
    recorder = null
    void sttBridge?.cancel()
  })

  return { sttBridge, sttState, sttHint, voiceChat, micTitle, toggleMic, toggleVoiceChat }
}
