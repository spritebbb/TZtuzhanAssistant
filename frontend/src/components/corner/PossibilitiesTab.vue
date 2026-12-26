<script setup lang="ts">
// Phase 3 · Slice 3.4 —— 平行可能 Tab（梦境 / 平行可能的虚构片段：探针 / 草稿 / 收录）
// 只在本 Tab 激活时挂载 → 只发 probePossibilities 一个轻探针；
// 草稿阶段绝不落库，显式「收藏」是唯一的持久化点（与旧口径一致）。
import { onMounted, ref } from 'vue'

import {
  collectPossibility,
  generatePossibilityDraft,
  probePossibilities,
  type PossibilityMode,
} from '../../api/possibilities'

const available = ref(true)
const composing = ref(false)
const busy = ref(false)
const error = ref('')
const mode = ref<PossibilityMode>('dream')
const title = ref('')
const premise = ref('')
const draft = ref('')
const hasDraft = ref(false)

function resetForm() {
  mode.value = 'dream'
  title.value = ''
  premise.value = ''
  draft.value = ''
  hasDraft.value = false
  error.value = ''
}

function toggleCompose() {
  composing.value = !composing.value
  if (!composing.value) resetForm()
}

async function probe() {
  try {
    await probePossibilities()
    available.value = true
  } catch {
    // flag 关闭或接口不可用：静默隐藏虚构创作区，不影响其他区块
    available.value = false
  }
}

async function generate() {
  if (busy.value) return
  error.value = ''
  const name = title.value.trim()
  const setup = premise.value.trim()
  if (!name) {
    error.value = '给这段虚构起个名字'
    return
  }
  if (!setup) {
    error.value = '先写一句虚构前提'
    return
  }
  busy.value = true
  try {
    draft.value = await generatePossibilityDraft(mode.value, name, setup)
    hasDraft.value = true
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '草稿没有生成'
  } finally {
    busy.value = false
  }
}

async function collect() {
  if (busy.value) return
  error.value = ''
  const content = draft.value.trim()
  if (!content) {
    error.value = '正文还空着，先生成或写点什么再收藏'
    return
  }
  busy.value = true
  try {
    await collectPossibility(mode.value, title.value.trim(), content)
    composing.value = false
    resetForm()
    // 收藏成功后本 Tab 即收工；回到「共同产物」Tab 时列表会重新拉取，自然带上新片段
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '收藏没有成功'
  } finally {
    busy.value = false
  }
}

onMounted(() => { void probe() })
</script>

<template>
  <div class="panel-tab">
    <section v-if="available" class="possibilities" aria-label="梦境与平行可能">
      <div class="section-head">
        <h3>梦境与平行可能</h3>
        <button class="ghost" @click="toggleCompose()">{{ composing ? '不写了' : '编一段' }}</button>
      </div>
      <p class="fiction-note">虚构内容，不会当作现实记忆——一场梦，或「如果当初」的平行可能。</p>

      <div v-if="composing" class="compose">
        <div class="unlock-picker" role="radiogroup" aria-label="虚构模式">
          <label><input v-model="mode" type="radio" value="dream">梦境</label>
          <label><input v-model="mode" type="radio" value="parallel">平行可能</label>
        </div>
        <input v-model="title" class="line" maxlength="60" placeholder="给这段虚构起个名字">
        <textarea
          v-model="premise" rows="2" maxlength="2000"
          placeholder="虚构前提：比如「如果那年我们都去了另一个城市……」"
        />
        <p v-if="error" class="form-error" role="alert">{{ error }}</p>
        <button class="primary" :disabled="busy" @click="generate">
          {{ busy ? '她在编…' : '生成草稿' }}
        </button>
        <template v-if="hasDraft">
          <textarea v-model="draft" rows="5" maxlength="5000" aria-label="虚构片段正文" />
          <button class="primary" :disabled="busy || !draft.trim()" @click="collect">收藏这个虚构片段</button>
          <small class="fiction-hint">只有点了收藏才会留下来；留下的也仍是虚构，不会变成现实回忆。</small>
        </template>
      </div>
    </section>
  </div>
</template>
