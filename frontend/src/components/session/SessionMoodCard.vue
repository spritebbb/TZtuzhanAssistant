<script setup lang="ts">
// Phase 3 · Slice 3.6 —— 心情卡片：展示 + 沉浸模式隐藏数值 + 负面情绪「去哄哄」入口
defineProps<{
  mood: { value: number; label: string; emoji: string }
  negativeMood: { active: boolean; kind: string; level: string }
  immersion: boolean
}>()

function coaxHer() {
  // 预填道歉语走正常发送——修复由后端道歉意图完成（每天一次），不搞机械按钮
  window.dispatchEvent(new CustomEvent('tztuzhan:prefill-input', {
    detail: '刚才是我不好，别生气啦——如果是哪里委屈了你，想听你说说',
  }))
}
</script>

<template>
  <!-- 沉浸模式：隐藏数值与进度条，只留叙事化表达 -->
  <div class="moodcard glass" :title="immersion ? mood.label : '心情数值：' + mood.value + ' / 100'">
    <div v-if="!immersion" class="moodnum">{{ mood.value }}</div>
    <div class="moodinfo">
      <div class="moodlabel">心情 · {{ mood.label }}<span v-if="immersion" class="mood-immersion-mark">沉浸中</span></div>
      <div v-if="!immersion" class="moodbar"><div class="moodfill" :style="{ width: mood.value + '%' }"></div></div>
      <!-- 哄好玩法：负面情绪高时给一条「去哄」的路径（预填道歉语，由用户亲手发） -->
      <button
        v-if="negativeMood.active"
        class="coax-chip"
        :class="negativeMood.level"
        title="真诚道歉能让她消气（每天最多生效一次）"
        @click="coaxHer"
      >她{{ negativeMood.kind }}——去哄哄</button>
    </div>
  </div>
</template>
