// Phase 3 · Slice 3.2 —— 人格与对话会话状态
// 只放「当前是谁、聊到哪、草稿是什么」这类跨组件共享的状态；
// 拉数据仍在 api/ 层，派发事件仍沿用 tztuzhan:persona-switched 兼容旧组件。
import { computed, ref } from 'vue'
import { defineStore } from 'pinia'

import { CURRENT_SESSION_ID, archiveCurrent, resetUser } from '../api/sessions'
import { listPersonas, updatePersona, type PersonaProfile } from '../api/personas'
import { refreshVisualState, switchVisualPersona, visualState } from '../state/visualState'
import { useShellStore } from './shell'

const DEFAULT_PERSONA: PersonaProfile = {
  id: 'default',
  name: '菟菚',
  subtitle: '细藤缠绕 · 温润坚韧 · 你的拟人助手',
  theme: 'dark',
  voice: 'zh-CN-XiaoxiaoNeural',
  active: true,
  created_at: 0,
}

const PRESENCE_LABELS: Record<string, string> = {
  home: '陪伴中',
  mobile: '在路上',
  announced_offline: '外出中',
  rest: '休息中',
  focus: '专注陪伴中',
}

export const usePersonaStore = defineStore('persona', () => {
  const shell = useShellStore()

  const activePersona = ref<PersonaProfile>({ ...DEFAULT_PERSONA })
  const generating = ref(false)
  const archiving = ref(false)
  const resetting = ref(false)
  const chatReloadKey = ref(0)
  const sessionListKey = ref(0)
  const currentSessionId = ref<string | null>(CURRENT_SESSION_ID)
  const chatDraft = ref('')
  const chatDraftKey = ref(0)

  /** 在场状态：与 visualState.presence 同步（她说自己在哪，界面就照实显示） */
  const presenceLabel = computed(() => PRESENCE_LABELS[visualState.value.presence] || '陪伴中')

  async function loadActivePersona(): Promise<void> {
    try {
      const data = await listPersonas()
      activePersona.value = data.active
      shell.applyPersonaAppearance(data.active.id, data.active.name, data.active.theme)
    } catch {
      // 人格库不可用：保留内置展示，外观仍按内置人格默认值落地（界面不空转）
      shell.applyPersonaAppearance(activePersona.value.id, activePersona.value.name, activePersona.value.theme)
    }
  }

  /** 换人格：外观即时换装 + 视觉状态切换 + 旧组件兼容事件 */
  function switchPersona(profile: PersonaProfile): void {
    activePersona.value = profile
    shell.applyPersonaAppearance(profile.id, profile.name, profile.theme)
    currentSessionId.value = CURRENT_SESSION_ID
    sessionListKey.value += 1
    chatReloadKey.value += 1
    shell.closeDrawer()
    void switchVisualPersona(profile.id).catch(() => {
      // 视觉状态刷新失败保留上一帧：换人格已经生效，不因此回滚
    })
    window.dispatchEvent(new CustomEvent('tztuzhan:persona-switched', { detail: profile }))
  }

  /** 明暗切换后把偏好写回人格档案（旧版把 theme 存在人格上，这里保持兼容） */
  async function syncColorModeToPersona(): Promise<void> {
    const theme = shell.colorMode
    activePersona.value = { ...activePersona.value, theme }
    try {
      await updatePersona(activePersona.value.id, { theme })
    } catch {
      // 人格档案写失败：本地外观已切换，落盘失败只提示一次，不回滚当前界面
      shell.showToast('主题偏好保存失败，重启后可能回到默认外观')
    }
  }

  /** ChatView 上报流式状态：生成中禁用归档，结束后刷新视觉状态 */
  function setStreaming(value: boolean): void {
    generating.value = value
    if (!value) {
      void refreshVisualState(activePersona.value.id).catch(() => {
        // 视觉状态刷新失败保留上一帧（非用户操作失败，不打断聊天）
      })
    }
  }

  /** 主动归档当前对话：成功后侧栏与对话区一起重载 */
  async function archiveNow(): Promise<void> {
    if (archiving.value || generating.value) return
    archiving.value = true
    try {
      const info = await archiveCurrent()
      if (info) {
        sessionListKey.value += 1
        chatReloadKey.value += 1
        currentSessionId.value = CURRENT_SESSION_ID
      } else {
        shell.showToast('当前会话还没有可归档的内容', 'info')
      }
    } catch {
      shell.showToast('归档失败，请稍后重试')
    } finally {
      archiving.value = false
    }
  }

  /** 彻底重置（失忆重开）：清空记忆/好感/昵称/向量 + 当前会话 */
  async function resetAccount(deep = false, clearShared = false): Promise<void> {
    if (resetting.value) return
    resetting.value = true
    try {
      await resetUser(deep, clearShared)
      sessionListKey.value += 1
      chatReloadKey.value += 1
      currentSessionId.value = CURRENT_SESSION_ID
      shell.closeDrawer()
      void refreshVisualState(activePersona.value.id).catch(() => {
        // 重置后视觉状态刷新失败保留上一帧（数据已经清空，界面不报错）
      })
    } catch (error) {
      shell.showToast(error instanceof Error ? error.message : '重置未完成，请检查清理结果')
    } finally {
      resetting.value = false
    }
  }

  /** 动效开关（她的呼吸/点头动作） */
  async function toggleMotion(): Promise<void> {
    const enabled = activePersona.value.motion_enabled !== false
    try {
      activePersona.value = await updatePersona(activePersona.value.id, { motion_enabled: !enabled })
      await refreshVisualState(activePersona.value.id)
    } catch {
      shell.showToast('动效设置保存失败')
    }
  }

  /** 归档列表里点了「归档」后回正当前会话（ChatView 的 archived 事件） */
  function onArchived(): void {
    currentSessionId.value = CURRENT_SESSION_ID
    sessionListKey.value += 1
  }

  /** 活动面板「就这个聊聊」：关闭浮层并把草稿递进输入框 */
  function discuss(draft: string): void {
    shell.closeDrawer()
    chatDraft.value = draft
    chatDraftKey.value += 1
  }

  return {
    activePersona,
    generating,
    archiving,
    resetting,
    chatReloadKey,
    sessionListKey,
    currentSessionId,
    chatDraft,
    chatDraftKey,
    presenceLabel,
    loadActivePersona,
    switchPersona,
    syncColorModeToPersona,
    setStreaming,
    archiveNow,
    resetAccount,
    toggleMotion,
    onArchived,
    discuss,
  }
})
