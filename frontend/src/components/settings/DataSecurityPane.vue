<script setup lang="ts">
// Phase 3 · Slice 3.5 —— 数据与安全分类面板
// 三块：① 手动备份 / 恢复演习（NP-12 数据护栏）；② SQLCipher 整库加密状态机（P3-04 E）；
// ③ 危险操作区——「重新开始 / 失忆重置」的入口**收口到这里**（只发事件请求确认弹窗，
//    真正的销毁逻辑仍由 shell/ResetAccountModal.vue → persona.resetAccount 承担）。
import { ref } from 'vue'

import ConfirmDialog from '../ConfirmDialog.vue'
import { useConfirmAction } from '../../composables/useConfirmAction'
import type { SettingsState } from '../../composables/useSettingsState'

const props = defineProps<{ state: SettingsState }>()
const emit = defineEmits<{ (e: 'request-reset'): void }>()

const s = props.state
const { confirmShow, confirmTitle, confirmBody, ask, settle } = useConfirmAction()
const cleanupBusy = ref(false)

async function onEnableEncryption(): Promise<void> {
  if (s.encPassphrase.value !== s.encRepeat.value) {
    s.encMsg.value = '✗ 两次输入的恢复口令不一致'
    return
  }
  if (!(await ask('启用加密？', '会对整个数据目录做一次迁移：期间应用暂停响应，完成后自动恢复。'))) return
  await s.runEnableEncryption()
}

async function onCleanup(): Promise<void> {
  if (!(await ask('确定删除明文目录？', '删除后无法恢复（密文数据不受影响）。'))) return
  cleanupBusy.value = true
  try {
    await s.runCleanup()
  } finally {
    cleanupBusy.value = false
  }
}
</script>

<template>
  <div class="settings-pane">
    <h3 class="settings-group">手动备份 / 恢复演习</h3>
    <p class="settings-hint">
      聊天、记忆、关系都在本机数据目录里。升级或覆盖前先备份一份；重要时刻建议把备份文件夹
      拷贝到本机其他位置。
    </p>
    <div class="settings-btn-row">
      <button type="button" class="settings-btn" :disabled="s.backupBusy.value" @click="s.onBackupNow">
        {{ s.backupBusy.value ? '备份中…' : '立即备份' }}
      </button>
      <button type="button" class="settings-btn" :disabled="s.backupBusy.value" @click="s.onDrillBackup">
        {{ s.backupBusy.value ? '校验中…' : '恢复演习' }}
      </button>
    </div>
    <p
      v-if="s.backupStatusLine.value"
      class="settings-hint"
      :class="{ 'is-stale': s.backupStale.value }"
      :role="s.backupStatusLine.value.startsWith('✗') ? 'alert' : 'status'"
    >{{ s.backupStatusLine.value }}</p>

    <h3 class="settings-group">整库加密</h3>
    <p v-if="s.encBusy.value" class="settings-hint" role="status">
      正在进行加密迁移，请稍候（期间其他操作会暂停）…
    </p>
    <template v-else-if="s.encStatus.value?.data_encrypted">
      <p class="settings-hint" role="status">
        ✓ 数据已加密。明文目录保留在：<code>{{ s.encStatus.value.plaintext_keep }}</code>
      </p>
      <div class="settings-row is-wide">
        <label>确认一切正常后删除明文目录（不可恢复）</label>
        <button type="button" class="settings-btn is-danger" :disabled="cleanupBusy" @click="onCleanup">
          删除明文目录
        </button>
      </div>
    </template>
    <template v-else>
      <p class="settings-hint">
        为整个数据目录启用加密：本机自动解锁，恢复口令用于换机。<b>口令丢失将无法找回</b>，请离线抄写。
      </p>
      <div class="settings-row">
        <label>恢复口令（至少 8 字符）</label>
        <input v-model="s.encPassphrase.value" type="password" autocomplete="new-password" aria-label="加密恢复口令">
      </div>
      <div class="settings-row">
        <label>再输入一次确认</label>
        <input v-model="s.encRepeat.value" type="password" autocomplete="new-password" aria-label="加密恢复口令确认">
      </div>
      <div class="settings-btn-row">
        <button
          type="button" class="settings-btn" :disabled="s.encBusy.value || !s.encPassphrase.value"
          @click="onEnableEncryption"
        >{{ s.encBusy.value ? '迁移中…' : '启用加密' }}</button>
      </div>
    </template>
    <p
      v-if="s.encMsg.value"
      class="settings-msg" :class="{ 'is-error': s.encMsg.value.startsWith('✗') }"
      :role="s.encMsg.value.startsWith('✗') ? 'alert' : 'status'"
    >{{ s.encMsg.value }}</p>

    <h3 class="settings-group">危险操作</h3>
    <div class="settings-danger">
      <strong>重新开始 / 失忆重置</strong>
      <p class="settings-hint">
        让{{ s.displayName.value }}忘记你积累的一切（好感、昵称、记忆、共同回忆与当前对话）。
        此操作不可撤销，未勾选「连归档一起删」时已归档的对话仍保留在侧栏。
      </p>
      <div class="settings-btn-row">
        <button type="button" class="settings-btn is-danger" @click="emit('request-reset')">
          重新开始 / 失忆重置…
        </button>
      </div>
    </div>

    <ConfirmDialog
      :show="confirmShow" :title="confirmTitle" :body="confirmBody" danger
      @confirm="settle(true)" @cancel="settle(false)"
    />
  </div>
</template>
