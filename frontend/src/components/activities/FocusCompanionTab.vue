<script setup lang="ts">
// Phase 3 · Slice 3.4 —— 专注陪伴 Tab（番茄钟，M3.2）
// 状态在 useFocusMode 的单例里：面板关掉、Tab 切走，计时与安静模式都还在。
// 本 Tab 不额外发请求（倒计时与后端每 30 秒对表由全局单例负责）。
import { computed } from 'vue'

import { exportFocusUrl } from '../../api/focus'
import { useFocusMode } from '../../utils/focusMode'

const focusMode = useFocusMode()

const countdown = computed(() => {
  const total = focusMode.remainingSec.value
  const mm = String(Math.floor(total / 60)).padStart(2, '0')
  const ss = String(total % 60).padStart(2, '0')
  return `${mm}:${ss}`
})
</script>

<template>
  <div class="panel-tab">
    <section class="shelf-section focus-section">
      <div class="section-title"><span>QUIET TIME</span><h3>专注陪伴</h3></div>
      <div v-if="focusMode.current.value" class="focus-card">
        <div class="focus-clock">
          <strong>{{ countdown }}</strong>
          <span>{{ focusMode.current.value.title }} · {{ focusMode.paused.value ? '已暂停' : '安静陪伴中' }}</span>
        </div>
        <p class="focus-hint">这段时间她会安静一些，不主动打扰你</p>
        <div class="focus-actions">
          <button v-if="focusMode.active.value" :disabled="focusMode.busy.value" @click="focusMode.pauseSession()">暂停</button>
          <button v-else :disabled="focusMode.busy.value" @click="focusMode.resumeSession()">继续</button>
          <button :disabled="focusMode.busy.value" @click="focusMode.completeSession()">结束</button>
          <button class="plain" :disabled="focusMode.busy.value" @click="focusMode.cancelSession()">中断</button>
        </div>
        <a class="goal-export" :href="exportFocusUrl(focusMode.current.value.id)" download>导出计时记录</a>
      </div>
      <div v-else class="focus-card">
        <p class="focus-hint">定一段安静的时间，她陪你各做各的事，结束了她叫你</p>
        <div class="focus-actions">
          <button :disabled="focusMode.busy.value" @click="focusMode.startSession(25)">25 分钟</button>
          <button :disabled="focusMode.busy.value" @click="focusMode.startSession(50)">50 分钟</button>
        </div>
      </div>
    </section>
  </div>
</template>
