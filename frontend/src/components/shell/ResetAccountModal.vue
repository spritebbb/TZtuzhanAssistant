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
const open = computed(() => shell.activeDrawer === 'reset')
const name = computed(() => persona.activePersona.name)
const resetting = computed(() => persona.resetting)

// 每次重新打开都从「不删归档」开始，避免上次勾选被继承成误删
watch(open, (value) => { if (value) deepReset.value = false })

function close(): void {
  if (!resetting.value) shell.closeDrawer()
}

function submitReset(): void {
  void persona.resetAccount(deepReset.value)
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
    <p>这会让{{ name }}<b>忘记你积累的一切</b>：</p>
    <ul class="reset-list">
      <li>她对你的好感度、给你的昵称、恋人关系</li>
      <li>{{ name }}的记忆、你告诉对方的事、共同回忆、向量库</li>
      <li>当前这段对话的气泡</li>
    </ul>
    <label class="reset-deep">
      <input v-model="deepReset" type="checkbox" :disabled="resetting" />
      <span>
        连同<b>归档对话</b>、<b>本机备份</b>与语音缓存一起删除
        <small>备份与缓存无法按人格拆分，会一并清掉；本机将不再保留任何可恢复副本。</small>
      </span>
    </label>
    <p class="reset-note">
      回到最开始的「初识」状态。此操作<b>不可撤销</b>（未勾选时已归档的对话仍保留，可在侧栏查看）。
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
