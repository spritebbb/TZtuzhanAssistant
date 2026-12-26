// Phase 3 · Slice 3.5 —— 设置面板共享状态与请求加载编排
// 为什么抽到组合式函数：1,128 行的 SettingsPanel.vue 拆成 5 个分类面板后，表单/备份/
// 加密/桌面四件套这些状态是「跨页签共享」的——切页签不能丢编辑中的配置。状态留在
// 壳里、面板只负责渲染，既保住了「切走再切回来草稿还在」，也避免了 5 份重复的加载逻辑。
//
// 加载策略（与旧实现的唯一行为差异，且是有意为之）：
// - open() 只拉「首屏必看」的三件：配置表单、备份状态、加密状态（外加桌面桥回显）。
// - 插件/热重载、MCP、审计日志、功能开关**不在这里**拉——它们分别属于扩展页与诊断页，
//   只有用户真的切到那一页才请求。旧实现「一点开设置就并发打 6 个接口」，其中一个
//   还带 10 秒轮询常驻，这是本片要消灭的后台空转。
// - 弹窗可能以 show=true 直接挂载（ModalHost 用 v-if 懒挂载），也可能 show:false → true
//   打开（单测与常驻挂载场景），两条路径都必须触发加载。
import { computed, onMounted, ref, watch, type ComputedRef, type Ref } from 'vue'

import { apiFetch } from '../api'
import { getBackupStatus, runBackupNow, type BackupStatus } from '../api/backup'
import { cleanupPlaintext, enableEncryption, getEncryptionStatus, type EncryptionStatus } from '../api/encryption'
import { isImmersionMode, setImmersionMode } from '../utils/immersion'
import { notify } from '../utils/notify'

/** 设置表单：全部字段都是字符串（数字也按字符串编辑），布尔项单独标注 */
export interface SettingsForm {
  llm_base_url: string
  llm_model: string
  llm_temperature: string
  llm_max_tokens: string
  llm_price_input_per_mtok: string
  llm_price_output_per_mtok: string
  llm_api_key: string
  search_enabled: boolean
  search_engine: string
  search_api_key: string
  image_base_url: string
  image_model: string
  image_api_key: string
  vision_base_url: string
  vision_model: string
  vision_api_key: string
  mood_city: string
  memory_semantic: boolean
  memory_embed_base_url: string
  memory_embed_model: string
  memory_embed_api_key: string
  memory_rerank_base_url: string
  memory_rerank_model: string
  memory_rerank_api_key: string
  desktop_awareness: boolean
  proactive_new_user_days: string
  proactive_new_user_idle_hours: string
  proactive_surprise_min_gap_days: string
  proactive_surprise_chance_percent: string
  proactive_surprise_idle_minutes: string
}

/** 后端 /api/config 返回的可编辑字段（密钥一律脱敏，不含明文） */
export interface ConfigData {
  llm_base_url?: string
  llm_model?: string
  llm_temperature?: number
  llm_max_tokens?: number
  llm_price_input_per_mtok?: number
  llm_price_output_per_mtok?: number
  llm_api_key_masked?: string
  search_enabled?: boolean
  search_engine?: string
  search_api_key_masked?: string
  image_base_url?: string
  image_model?: string
  image_api_key_masked?: string
  vision_base_url?: string
  vision_model?: string
  vision_api_key_masked?: string
  mood_city?: string
  memory_semantic?: boolean
  memory_embed_base_url?: string
  memory_embed_model?: string
  memory_embed_api_key_masked?: string
  memory_rerank_base_url?: string
  memory_rerank_model?: string
  memory_rerank_api_key_masked?: string
  desktop_awareness?: boolean
  proactive_new_user_days?: number
  proactive_new_user_idle_hours?: number
  proactive_surprise_min_gap_days?: number
  proactive_surprise_chance_percent?: number
  proactive_surprise_idle_minutes?: number
}

/** 非密钥字符串字段：始终提交（允许把城市/端点等可选项明确清空） */
const PLAIN_FIELDS: (keyof SettingsForm)[] = [
  'llm_base_url', 'llm_model', 'llm_temperature', 'llm_max_tokens',
  'llm_price_input_per_mtok', 'llm_price_output_per_mtok', 'search_engine',
  'image_base_url', 'image_model', 'vision_base_url', 'vision_model', 'mood_city',
  'memory_embed_base_url', 'memory_embed_model',
  'memory_rerank_base_url', 'memory_rerank_model',
  'proactive_new_user_days', 'proactive_new_user_idle_hours',
  'proactive_surprise_min_gap_days', 'proactive_surprise_chance_percent',
  'proactive_surprise_idle_minutes',
]

/** 清空即忽略（保留后端原值）的数值字段，避免发送空串触发强转异常 */
const NUMERIC_FIELDS = new Set<keyof SettingsForm>([
  'llm_temperature', 'llm_max_tokens',
  'llm_price_input_per_mtok', 'llm_price_output_per_mtok',
  'proactive_new_user_days', 'proactive_new_user_idle_hours',
  'proactive_surprise_min_gap_days', 'proactive_surprise_chance_percent',
  'proactive_surprise_idle_minutes',
])
const NONEMPTY_REQUIRED_FIELDS = new Set<keyof SettingsForm>(['llm_base_url', 'llm_model'])

/** 密钥字段：留空 = 保持后端现值（脱敏值不回填，避免把掩码写回去） */
const SECRET_FIELDS: (keyof SettingsForm)[] = [
  'llm_api_key', 'search_api_key', 'image_api_key', 'vision_api_key',
  'memory_embed_api_key', 'memory_rerank_api_key',
]

function emptyForm(): SettingsForm {
  return {
    llm_base_url: '', llm_model: '', llm_temperature: '0.8', llm_max_tokens: '500',
    llm_price_input_per_mtok: '2', llm_price_output_per_mtok: '8', llm_api_key: '',
    search_enabled: true, search_engine: 'deepseek', search_api_key: '',
    image_base_url: '', image_model: '', image_api_key: '',
    vision_base_url: '', vision_model: '', vision_api_key: '',
    mood_city: '', memory_semantic: true, desktop_awareness: false,
    memory_embed_base_url: '', memory_embed_model: '', memory_embed_api_key: '',
    memory_rerank_base_url: '', memory_rerank_model: '', memory_rerank_api_key: '',
    proactive_new_user_days: '3', proactive_new_user_idle_hours: '2',
    proactive_surprise_min_gap_days: '7', proactive_surprise_chance_percent: '50',
    proactive_surprise_idle_minutes: '120',
  }
}

function formFromConfig(c: ConfigData): SettingsForm {
  return {
    llm_base_url: c.llm_base_url || '',
    llm_model: c.llm_model || '',
    llm_temperature: String(c.llm_temperature ?? 0.8),
    llm_max_tokens: String(c.llm_max_tokens ?? 500),
    llm_price_input_per_mtok: String(c.llm_price_input_per_mtok ?? 2),
    llm_price_output_per_mtok: String(c.llm_price_output_per_mtok ?? 8),
    llm_api_key: '',
    search_enabled: c.search_enabled !== false,
    search_engine: c.search_engine || 'deepseek',
    search_api_key: '',
    image_base_url: c.image_base_url || '',
    image_model: c.image_model || '',
    image_api_key: '',
    vision_base_url: c.vision_base_url || '',
    vision_model: c.vision_model || '',
    vision_api_key: '',
    mood_city: c.mood_city || '',
    memory_semantic: c.memory_semantic !== false,
    memory_embed_base_url: c.memory_embed_base_url || '',
    memory_embed_model: c.memory_embed_model || '',
    memory_embed_api_key: '',
    memory_rerank_base_url: c.memory_rerank_base_url || '',
    memory_rerank_model: c.memory_rerank_model || '',
    memory_rerank_api_key: '',
    desktop_awareness: c.desktop_awareness === true,
    proactive_new_user_days: String(c.proactive_new_user_days ?? 3),
    proactive_new_user_idle_hours: String(c.proactive_new_user_idle_hours ?? 2),
    proactive_surprise_min_gap_days: String(c.proactive_surprise_min_gap_days ?? 7),
    proactive_surprise_chance_percent: String(c.proactive_surprise_chance_percent ?? 50),
    proactive_surprise_idle_minutes: String(c.proactive_surprise_idle_minutes ?? 120),
  }
}

export interface SettingsState {
  /* 通用 */
  displayName: ComputedRef<string>
  panelLoadError: Ref<string>
  open: () => Promise<void>
  /* 配置表单与保存 */
  config: Ref<ConfigData>
  form: Ref<SettingsForm>
  saving: Ref<boolean>
  saveOk: Ref<boolean>
  saveNote: Ref<string>
  save: () => Promise<void>
  /* 数据护栏（NP-12） */
  backupBusy: Ref<boolean>
  backupStatusLine: Ref<string>
  backupStale: ComputedRef<boolean>
  refreshBackupStatus: () => Promise<void>
  onBackupNow: () => Promise<void>
  onDrillBackup: () => Promise<void>
  /* 整库加密（P3-04 E） */
  encStatus: Ref<EncryptionStatus | null>
  encBusy: Ref<boolean>
  encMsg: Ref<string>
  encPassphrase: Ref<string>
  encRepeat: Ref<string>
  runEnableEncryption: () => Promise<void>
  runCleanup: () => Promise<void>
  /* 桌面四件套（NP-10） */
  desktopAvailable: boolean
  alwaysOnTop: Ref<boolean>
  launchAtLogin: Ref<boolean>
  mainHotkey: Ref<string>
  hotkeyChoices: Ref<string[]>
  hotkeyNote: Ref<string>
  toggleAlwaysOnTop: () => Promise<void>
  toggleLaunchAtLogin: () => Promise<void>
  onHotkeyChange: () => Promise<void>
  /* 沉浸 */
  immersionMode: Ref<boolean>
  onImmersionChange: () => void
  /* 桌面宠物（L10） */
  petAvailable: boolean
  petOn: Ref<boolean>
  togglePet: () => Promise<void>
}

export function useSettingsState(props: { show: boolean; personaName?: string }): SettingsState {
  const displayName = computed(() => props.personaName || '助手')

  // NP-09：面板打开期的加载失败提示（此前 catch 吞掉，用户面对空白表单无解释）
  const panelLoadError = ref('')

  /* ─────────── 配置表单 ─────────── */
  const config = ref<ConfigData>({})
  const form = ref<SettingsForm>(emptyForm())
  const saving = ref(false)
  const saveOk = ref(false)
  const saveNote = ref('')

  async function loadConfig(): Promise<void> {
    try {
      const r = await apiFetch('/api/config')
      const d = await r.json()
      if (d.config) {
        config.value = d.config as ConfigData
        form.value = formFromConfig(config.value)
      }
    } catch {
      panelLoadError.value = '配置读取失败：下方表单不是当前生效值，请关闭后重开设置'
    }
  }

  async function save(): Promise<void> {
    if (saving.value) return
    saving.value = true
    const body: Record<string, string> = {}
    const f = form.value
    let skippedRequiredBlank = false
    for (const field of PLAIN_FIELDS) {
      const v = String(f[field] ?? '').trim()
      if ((NUMERIC_FIELDS.has(field) || NONEMPTY_REQUIRED_FIELDS.has(field)) && !v) {
        if (NONEMPTY_REQUIRED_FIELDS.has(field)) skippedRequiredBlank = true
        continue
      }
      body[field] = v
    }
    for (const field of SECRET_FIELDS) {
      const v = String(f[field] ?? '').trim()
      // 密钥留空表示保持后端现值，不覆盖
      if (v) body[field] = v
    }
    body.search_enabled = f.search_enabled ? '1' : '0'
    body.memory_semantic = f.memory_semantic ? '1' : '0'
    body.desktop_awareness = f.desktop_awareness ? '1' : '0'

    try {
      const r = await apiFetch('/api/config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      const d = await r.json()
      if (!r.ok || !d.ok) throw new Error(d.error || '保存失败')
      saveOk.value = true
      saveNote.value = skippedRequiredBlank
        ? '已保存其他设置；对话模型地址或模型为空，已保留原有值。'
        : '已保存并热重载。记忆/生图相关模型变更建议重启后端后生效。'
      setTimeout(() => { saveOk.value = false }, 2000)
      // 通知 ToolBar 等组件刷新工具开关状态（联网/天气/生图/识图等可能因配置变化）
      window.dispatchEvent(new CustomEvent('tztuzhan:config-saved'))
    } catch (e: unknown) {
      notify('保存失败：' + ((e as Error).message || e))
    } finally {
      saving.value = false
    }
  }

  /* ─────────── 数据护栏（NP-12：手动备份 + 恢复演习） ─────────── */
  const backupBusy = ref(false)
  const backupStatusLine = ref('')
  const backupStatus = ref<BackupStatus | null>(null)
  // 超 3 天未备份黄色提醒（任务书阈值）。
  // DF-15：完全没有备份（裸奔态）才是最需要黄色提醒的场景——此前 age_days
  // 为空时恒不提醒，最危险的状态反而只有一行小字。
  const backupStale = computed(() =>
    !backupStatus.value?.has_backup || (backupStatus.value?.age_days ?? 0) > 3)

  async function refreshBackupStatus(): Promise<void> {
    try {
      backupStatus.value = await getBackupStatus()
      const s = backupStatus.value
      if (!s.has_backup) {
        backupStatusLine.value = '⚠ ' + (s.hint || '还没有备份')
        return
      }
      const age = s.age_days != null ? `（${s.age_days < 1 ? '今天' : `${Math.floor(s.age_days)} 天前`}）` : ''
      if (s.verify === 'pass') backupStatusLine.value = `✓ 最新备份校验通过${age} · ${s.file_count ?? 0} 个文件`
      else if (s.verify === 'skip') backupStatusLine.value = `✓ 最新备份${age}；${s.verify_error || '内容校验需解锁态'}`
      else backupStatusLine.value = `✗ 最新备份校验失败${age}：${s.verify_error || '文件损坏'}——请立即重新备份`
    } catch {
      backupStatusLine.value = ''
    }
  }

  async function onBackupNow(): Promise<void> {
    if (backupBusy.value) return
    backupBusy.value = true
    try {
      const name = await runBackupNow()
      backupStatusLine.value = `✓ 已备份：${name}`
      await refreshBackupStatus()
    } catch (e: unknown) {
      notify('备份失败：' + ((e as Error).message || e))
    } finally {
      backupBusy.value = false
    }
  }

  async function onDrillBackup(): Promise<void> {
    if (backupBusy.value) return
    backupBusy.value = true
    try {
      await refreshBackupStatus()
      if (backupStatus.value?.verify === 'fail') {
        notify('恢复演习未通过：最新备份可能损坏，请重新备份')
      }
    } finally {
      backupBusy.value = false
    }
  }

  /* ─────────── 整库加密（P3-04 E） ─────────── */
  const encStatus = ref<EncryptionStatus | null>(null)
  const encBusy = ref(false)
  const encMsg = ref('')
  const encPassphrase = ref('')
  const encRepeat = ref('')

  async function loadEncryptionStatus(): Promise<void> {
    try {
      encStatus.value = await getEncryptionStatus()
    } catch {
      // 状态读取失败不打扰设置页：加密区退化为「未启用」以外的只读提示
    }
  }

  async function runEnableEncryption(): Promise<void> {
    if (encPassphrase.value !== encRepeat.value) {
      encMsg.value = '✗ 两次输入的恢复口令不一致'
      return
    }
    encBusy.value = true
    encMsg.value = ''
    try {
      await enableEncryption(encPassphrase.value, encRepeat.value)
      encPassphrase.value = ''
      encRepeat.value = ''
      encMsg.value = '✓ 加密已启用。请正常使用，确认无误后再删除明文目录'
      await loadEncryptionStatus()
    } catch (e) {
      encMsg.value = '✗ ' + ((e as Error).message || e)
    } finally {
      encBusy.value = false
    }
  }

  async function runCleanup(): Promise<void> {
    encBusy.value = true
    encMsg.value = ''
    try {
      await cleanupPlaintext()
      encMsg.value = '✓ 明文目录已删除'
      await loadEncryptionStatus()
    } catch (e) {
      encMsg.value = '✗ ' + ((e as Error).message || e)
    } finally {
      encBusy.value = false
    }
  }

  /* ─────────── 桌面四件套（NP-10，仅桌面壳） ─────────── */
  const desktopAvailable = typeof window !== 'undefined' && !!window.electronAPI?.setAlwaysOnTop
  const alwaysOnTop = ref(false)
  const launchAtLogin = ref(false)
  const mainHotkey = ref('')
  const hotkeyChoices = ref<string[]>([])
  const hotkeyNote = ref('')

  async function initDesktopBasics(): Promise<void> {
    if (!desktopAvailable) return
    const bridge = window.electronAPI!
    try {
      alwaysOnTop.value = await bridge.getAlwaysOnTop()
      launchAtLogin.value = await bridge.getLaunchAtLogin()
      mainHotkey.value = await bridge.getMainHotkey()
      hotkeyChoices.value = await bridge.getHotkeyChoices()
    } catch {
      // 主进程查询失败保持默认值：设置页照常可用
    }
  }

  async function toggleAlwaysOnTop(): Promise<void> {
    if (!desktopAvailable) return
    try {
      alwaysOnTop.value = await window.electronAPI!.setAlwaysOnTop(!alwaysOnTop.value)
    } catch (e: unknown) {
      notify('置顶设置失败：' + ((e as Error).message || e))
    }
  }

  async function toggleLaunchAtLogin(): Promise<void> {
    if (!desktopAvailable) return
    try {
      launchAtLogin.value = await window.electronAPI!.setLaunchAtLogin(!launchAtLogin.value)
    } catch (e: unknown) {
      notify('开机自启设置失败：' + ((e as Error).message || e))
    }
  }

  async function onHotkeyChange(): Promise<void> {
    if (!desktopAvailable) return
    try {
      const effective = await window.electronAPI!.setMainHotkey(mainHotkey.value)
      if (!effective) hotkeyNote.value = `该快捷键被其他软件占用，已回退到 ${effective || '默认键'}`
      else hotkeyNote.value = ''
    } catch (e: unknown) {
      notify('快捷键设置失败：' + ((e as Error).message || e))
    }
  }

  /* ─────────── 沉浸（即改即生效，不走保存按钮） ─────────── */
  const immersionMode = ref(isImmersionMode())

  function onImmersionChange(): void {
    setImmersionMode(immersionMode.value)
  }

  /* ─────────── 桌面宠物（L10 骨架，仅桌面版可见） ─────────── */
  const petAvailable = typeof window !== 'undefined' && !!window.tuzhanPet
  const petOn = ref(false)

  async function togglePet(): Promise<void> {
    if (!window.tuzhanPet) return
    petOn.value = await window.tuzhanPet.togglePet()
  }

  /* ─────────── 打开即加载 ─────────── */
  async function open(): Promise<void> {
    immersionMode.value = isImmersionMode()
    panelLoadError.value = ''
    // 首屏必看的三件事并发拉：配置 / 备份 / 加密状态互不依赖
    await Promise.all([loadConfig(), refreshBackupStatus(), loadEncryptionStatus()])
    // NP-10：桌面四件套状态回显（仅桌面壳）
    void initDesktopBasics()
    // NP-06：宠物开关回显真实状态（此前恒 false，宠物开着时显示关闭、再点会误关）
    if (window.tuzhanPet) {
      try {
        petOn.value = await window.tuzhanPet.getPetState()
      } catch {
        // 查询失败保持现状：不阻塞设置页打开
      }
    }
    saveOk.value = false
    saveNote.value = ''
  }

  // 两条打开路径都要加载：v-if 懒挂载（show=true 首次挂载）与常驻挂载（false→true）
  onMounted(() => { if (props.show) void open() })
  watch(() => props.show, (v) => { if (v) void open() })

  return {
    displayName, panelLoadError, open,
    config, form, saving, saveOk, saveNote, save,
    backupBusy, backupStatusLine, backupStale, refreshBackupStatus, onBackupNow, onDrillBackup,
    encStatus, encBusy, encMsg, encPassphrase, encRepeat, runEnableEncryption, runCleanup,
    desktopAvailable, alwaysOnTop, launchAtLogin, mainHotkey, hotkeyChoices, hotkeyNote,
    toggleAlwaysOnTop, toggleLaunchAtLogin, onHotkeyChange,
    immersionMode, onImmersionChange,
    petAvailable, petOn, togglePet,
  }
}
