// P3-04 D/E：应用锁客户端（/api/lock*）
import { ApiError, apiGet, apiMessage, apiPost, reraise, type ApiEnvelope } from './client'

export type LockState = 'inactive' | 'unlocked' | 'locked'

export interface LockStatus {
  ok: boolean
  state: LockState
  unlocked: boolean
  key_id: string
  locked_at: number | null
  slots: { initialized: boolean; local_slot: boolean; recovery_slot: boolean }
  data_encrypted: boolean
}

/** `GET /api/lock`：生成 schema 的外壳 + 视图收窄（`KeySlotsInfo` 已是精确 schema）。 */
type LockStatusEnvelope = ApiEnvelope<'LockStatusResponse', LockStatus>

export async function getLockStatus(): Promise<LockStatus> {
  return await apiGet<LockStatusEnvelope>('/api/lock').catch(reraise('锁状态读取失败'))
}

export async function lockNow(): Promise<void> {
  await apiPost<ApiEnvelope<'LockNowResponse'>>('/api/lock').catch(reraise('锁定失败'))
}

export async function unlockLocal(): Promise<void> {
  await apiPost<ApiEnvelope<'LockUnlockResponse'>>('/api/lock/unlock', { method: 'local' })
    .catch(reraise('解锁失败'))
}

export async function unlockRecovery(passphrase: string): Promise<void> {
  try {
    await apiPost<ApiEnvelope<'LockUnlockResponse'>>('/api/lock/unlock', {
      method: 'recovery',
      passphrase,
    })
  } catch (error) {
    if (error instanceof ApiError && error.status === 429) {
      throw new Error(error.detail || '尝试过于频繁，请稍后再试')
    }
    // 统一错误信息来自后端（口令错/槽不可用不区分）
    throw new Error(apiMessage(error, '解锁失败'))
  }
}

export async function initializeKeyslots(passphrase: string, passphraseRepeat: string): Promise<void> {
  await apiPost<ApiEnvelope<'LockInitializeResponse'>>('/api/lock/initialize', {
    passphrase,
    passphrase_repeat: passphraseRepeat,
  }).catch(reraise('初始化失败'))
}
