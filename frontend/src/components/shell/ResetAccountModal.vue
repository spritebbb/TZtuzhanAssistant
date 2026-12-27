<script setup lang="ts">
// Phase 3 · Slice 3.2 —— 彻底重置确认弹窗（从 App.vue 底部抽离）
// 保留 id="reset-title"（无障碍名称来源）与「取消按钮默认聚焦」两条既有门禁：
// 关闭键在这里刻意关掉（closable=false），否则 data-autofocus 会先落在右上角的 ✕ 上。
import { computed, ref, watch } from 'vue'

import BaseModal from '../ui/BaseModal.vue'
import BaseButton from '../ui/BaseButton.vue'
import { useShellStore } from '../../stores/shell'
import { usePersonaStore } from '../../stores/persona'

const shell = useShellStore()
const persona = usePersonaStore()

const deepReset = ref(false)
const clearShared = ref(false)
const open = computed(() => shell.activeDrawer === 'reset')
const name = computed(() => persona.activePersona.name)
const resetting = computed(() => persona.resetting)

// 每次重新打开都从「不删归档」开始，避免上次勾选被继承成误删
watch(open, (value) => {
  if (value) {
    deepReset.value = false
    clearShared.value = false
  }
})
watch(deepReset, (value) => { if (!value) clearShared.value = false })

function close(): void {
  if (!resetting.value) shell.closeDrawer()
}

function submitReset(): void {
  void persona.resetAccount(deepReset.value, deepReset.value && clearShared.value)
}
</script>

<template>
  <BaseModal
    :open="open"
    title="重新开始？"
    title-id="reset-title"
    :max-width="420"
    :closable="false"
    @close="close"
  >
    <p>这会清除{{ name }}在本机保存的以下数据</p>
    <ul class="reset-list">
      <li>她对你的好感度、给你的昵称、恋人关系</li>
      <li>{{ name }}的记忆、你告诉对方的事、共同回忆、向量库</li>
      <li>当前这段对话的气泡</li>
      <li>知识库文档和独占原件。其他人格仍在引用的文件会保留。</li>
    </ul>
    <label class="reset-deep">
      <input v-model="deepReset" type="checkbox" :disabled="resetting" />
      <span>
        同时删除{{ name }}的<b>归档对话和语音配置</b>
        <small>其他人格的归档、语音配置及共享的参考清单会保留。</small>
      </span>
    </label>
    <label v-if="deepReset" class="reset-deep">
      <input v-model="clearShared" type="checkbox" :disabled="resetting" />
      <span>
        额外清除<b>所有人格共用的本机文件</b>
        <small>会删除整机备份、语音缓存和旧版 Mem0 目录。另存的导出和外部副本仍可能保留。</small>
      </span>
    </label>
    <p class="reset-note">
      此操作<b>不可撤销</b>。重置前的整库备份即使保留，也无法直接恢复。
    </p>

    <template #footer>
      <BaseButton variant="ghost" size="md" data-autofocus :disabled="resetting" @click="close">取消</BaseButton>
      <BaseButton variant="danger" size="md" :loading="resetting" @click="submitReset">
        {{ resetting ? '重置中…' : '确认重置' }}
      </BaseButton>
    </template>
  </BaseModal>
</template>

<style scoped>
.reset-list {
  margin: var(--space-2) 0;
  padding-left: var(--space-4);
  color: var(--text-secondary);
  font-size: var(--font-sm);
  line-height: 1.7;
}
.reset-deep {
  display: flex;
  align-items: flex-start;
  gap: var(--space-2);
  margin-top: var(--space-3);
  padding: var(--space-2) var(--space-3);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
  background-color: var(--surface-subtle);
  cursor: pointer;
  font-size: var(--font-sm);
}
.reset-deep input { margin-top: 3px; flex: none; accent-color: var(--status-danger); }
.reset-deep span { display: flex; flex-direction: column; gap: 3px; }
.reset-deep small { font-size: var(--font-xs); line-height: 1.5; color: var(--text-muted); }
.reset-note { margin-top: var(--space-3); font-size: var(--font-xs); color: var(--text-muted); }
</style>
