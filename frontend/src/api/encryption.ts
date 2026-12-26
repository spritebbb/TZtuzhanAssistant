// P3-04 E：启用加密 / 迁移状态 / 明文清理（/api/encryption*）
import { apiGet, apiPost, reraise, type ApiEnvelope } from './client'

export interface EncryptionStatus {
  ok: boolean
  data_encrypted: boolean
  slots_initialized: boolean
  journal_state: string | null
  plaintext_keep: string | null
  gate_engaged: boolean
}

export interface MigrationJournal {
  state: string
  plaintext_keep: string
  asset_count: number
  carried_over: string[]
}

/** `GET /api/encryption/status`：生成 schema 的外壳 + 视图收窄。 */
type EncryptionStatusEnvelope = ApiEnvelope<'EncryptionStatusResponse', EncryptionStatus>
/** `POST /api/encryption/enable`：成功分支一定带 journal。 */
type EncryptionJournalEnvelope = ApiEnvelope<'EncryptionJournalResponse', {
  journal: MigrationJournal
}>

export async function getEncryptionStatus(): Promise<EncryptionStatus> {
  return await apiGet<EncryptionStatusEnvelope>('/api/encryption/status')
    .catch(reraise('加密状态读取失败'))
}

export async function enableEncryption(passphrase?: string, passphraseRepeat?: string): Promise<MigrationJournal> {
  const data = await apiPost<EncryptionJournalEnvelope>('/api/encryption/enable', {
    passphrase,
    passphrase_repeat: passphraseRepeat,
  }).catch(reraise('启用失败'))
  if (!data.ok) throw new Error(data.error || '启用失败')
  return data.journal
}

export async function cleanupPlaintext(): Promise<void> {
  await apiPost<ApiEnvelope<'OkResponse'>>('/api/encryption/cleanup').catch(reraise('清理失败'))
}
