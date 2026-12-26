// NP-12 数据护栏：手动备份与恢复演习（状态校验）。
import { apiGet, apiPost, reraise, type ApiEnvelope } from './client'

export interface BackupStatus {
  ok: boolean
  has_backup: boolean
  encrypted_mode: boolean
  name?: string
  completed_at?: number
  age_days?: number | null
  verify?: 'pass' | 'fail' | 'skip'
  verify_error?: string
  file_count?: number
  hint?: string
}

/** `GET /api/backup/status`：生成 schema 的外壳 + 视图收窄。 */
type BackupStatusEnvelope = ApiEnvelope<'BackupStatusResponse', BackupStatus>

export async function getBackupStatus(): Promise<BackupStatus> {
  const d = await apiGet<BackupStatusEnvelope>('/api/backup/status').catch(reraise('备份状态读取失败'))
  if (!d.ok) throw new Error(d.error || '备份状态读取失败')
  return d
}

export async function runBackupNow(): Promise<string> {
  const d = await apiPost<ApiEnvelope<'BackupRunResponse'>>('/api/backup/run')
    .catch(reraise('备份失败'))
  if (!d.ok) throw new Error(d.error || '备份失败')
  return String(d.name || '')
}
