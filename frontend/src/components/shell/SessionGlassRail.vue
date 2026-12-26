<script setup lang="ts">
// Phase 3 · Slice 3.2 —— 会话毛玻璃导轨（桌面左侧悬浮岛 ⇄ 窄屏顶部胶囊条，同一份 DOM 重排）
// 护栏：四个核心入口 + 命令台的 title 文案保持稳定（E2E 依赖）；样式零裸色值，全部走语义 Token。
import { computed } from 'vue'

import BaseButton from '../ui/BaseButton.vue'
import Portrait from '../Portrait.vue'
import SessionList from '../SessionList.vue'
import { useShellStore, type DrawerId } from '../../stores/shell'
import { usePersonaStore } from '../../stores/persona'
import { useFocusStore } from '../../stores/focus'
import { visualRecentEvents } from '../../state/visualState'

const shell = useShellStore()
const persona = usePersonaStore()
const focus = useFocusStore()

/** 四个核心导航胶囊；hideOnNarrow 的三项在窄屏收进「命令台」（更多功能） */
const NAV_ITEMS = [
  { id: 'activity', label: '共处时光', title: '一起做点什么', hideOnNarrow: false,
    path: 'M4 19.5A2.5 2.5 0 0 1 6.5 17H20M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z' },
  { id: 'memory', label: '记忆与她', title: '记忆与她（可改写/删除）', hideOnNarrow: true,
    path: 'M12 3a7 7 0 0 0-7 7c0 2.4 1.2 4.5 3 5.7V19a2 2 0 0 0 2 2h4a2 2 0 0 0 2-2v-3.3c1.8-1.2 3-3.3 3-5.7a7 7 0 0 0-7-7z' },
  { id: 'knowledge', label: '角落书架', title: '角落书架（投喂文档）', hideOnNarrow: true,
    path: 'M2 4h6a4 4 0 0 1 4 4v12a3 3 0 0 0-3-3H2zM22 4h-6a4 4 0 0 0-4 4v12a3 3 0 0 1 3-3h7z' },
  { id: 'command', label: '命令台', title: '更多功能', hideOnNarrow: false,
    path: 'M4 6h16M4 12h10M4 18h7' },
] as readonly { id: DrawerId; label: string; title: string; hideOnNarrow: boolean; path: string }[]

const lifeEvents = computed(() => visualRecentEvents.value.slice(0, 2))
const presenceLabel = computed(() => persona.presenceLabel)
const collapsed = computed(() => shell.railCollapsed)
const themeGlyph = computed(() => (shell.colorMode === 'light' ? '☾' : '☀'))

function toggleTheme(): void {
  shell.toggleColorMode()
  void persona.syncColorModeToPersona()
}
</script>

<template>
  <div class="rail-shell" :class="{ 'is-collapsed': collapsed }">
    <div class="rail-glass" aria-hidden="true" />
    <div class="rail-body">
      <div class="rail-top">
        <button class="rail-hamburger" type="button" title="切换侧栏" aria-label="切换侧栏"
          :aria-expanded="shell.sidebarOpen" @click="shell.sidebarOpen = !shell.sidebarOpen"><span /><span /></button>
        <button class="rail-persona" type="button" title="切换人格"
          :aria-expanded="shell.activeDrawer === 'persona'" @click="shell.openDrawer('persona')">
          <Portrait :size="34" />
          <span class="rail-persona-copy"><strong>{{ persona.activePersona.name }}</strong><em>PERSONA</em></span>
        </button>
        <button class="rail-fold" type="button" :title="collapsed ? '展开侧栏' : '折叠侧栏'"
          :aria-label="collapsed ? '展开侧栏' : '折叠侧栏'" @click="shell.toggleRail()">{{ collapsed ? '»' : '«' }}</button>
      </div>

      <BaseButton class="rail-new" variant="solid-block" size="md" block
        :disabled="persona.generating || persona.archiving" @click="persona.archiveNow()">+ 开启新对话</BaseButton>

      <nav class="rail-nav" aria-label="主要入口">
        <button v-for="item in NAV_ITEMS" :key="item.id" class="rail-nav-item" type="button" :title="item.title"
          :aria-current="shell.activeDrawer === item.id ? 'true' : undefined"
          :data-narrow-hidden="item.hideOnNarrow ? 'true' : undefined" @click="shell.openDrawer(item.id)">
          <svg class="rail-nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"
            stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path :d="item.path" /></svg>
          <span class="rail-nav-label">{{ item.label }}</span>
        </button>
      </nav>

      <div class="rail-sessions" :class="{ 'is-open': shell.sidebarOpen }">
        <SessionList :key="persona.sessionListKey" :open="shell.sidebarOpen" :current-id="persona.currentSessionId"
          :persona-name="persona.activePersona.name" @close-sidebar="shell.sidebarOpen = false"
          @open-settings="shell.openDrawer('settings')" />
      </div>

      <div v-if="lifeEvents.length" class="rail-life" title="她的虚构日常，与你们的真实互动分开记录">
        <p class="rail-life-now">{{ presenceLabel }}</p>
        <p v-for="(event, index) in lifeEvents" :key="index" class="rail-life-event">{{ event.date.slice(5) }} · {{ event.description }}</p>
      </div>

      <div class="rail-foot">
        <span class="presence" :title="presenceLabel || persona.activePersona.name + '正在陪伴你'">
          <span class="presence-dot" />{{ presenceLabel }}
        </span>
        <button v-if="focus.current" class="rail-chip" type="button" title="专注陪伴中，点击查看"
          @click="shell.openDrawer('activity')">⏱ {{ focus.clockText }}</button>
        <div class="rail-foot-actions">
          <button class="rail-icon rail-theme" type="button" title="切换主题（Ctrl+Shift+T）" aria-label="切换主题"
            @click="toggleTheme">{{ themeGlyph }}</button>
          <button class="rail-icon rail-settings" type="button" title="设置" aria-label="设置"
            @click="shell.openDrawer('settings')">⚙</button>
          <button v-if="shell.lockAvailable" class="rail-icon rail-lock" type="button"
            title="锁定应用（忘掉密钥，需解锁后继续）" aria-label="锁定应用" @click="shell.lockApp()">🔒</button>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
/* 外壳本身不带 filter/transform：窄屏抽屉的 position:fixed 才能始终相对视口，不被包含块裁掉 */
.rail-shell {
  position: fixed; top: var(--space-1); bottom: var(--space-1); left: var(--space-1);
  width: 268px; z-index: var(--z-rail);
}
.rail-glass {
  position: absolute; inset: 0; border: 1px solid var(--border-glass); border-radius: var(--radius-xl);
  background-color: var(--surface-glass-rail);
  box-shadow: inset 0 1px 0 var(--glass-inner-highlight), var(--shadow-glass-md);
  -webkit-backdrop-filter: blur(var(--glass-blur)) saturate(var(--glass-saturate));
  backdrop-filter: blur(var(--glass-blur)) saturate(var(--glass-saturate));
}
.rail-body {
  position: relative; z-index: 1; display: flex; flex-direction: column; gap: var(--space-2);
  height: 100%; min-width: 0; padding: var(--space-3);
}
.rail-top { display: flex; align-items: center; gap: var(--space-2); }
.rail-persona {
  display: flex; flex: 1; align-items: center; gap: var(--space-2); min-width: 0; padding: var(--space-1);
  border: 1px solid var(--border-subtle); border-radius: var(--radius-md);
  background-color: var(--surface-glass-island); color: var(--text-primary);
  font: inherit; text-align: left; cursor: pointer;
}
.rail-persona:hover { border-color: var(--border-strong); }
.rail-persona-copy { display: flex; flex-direction: column; min-width: 0; }
.rail-persona-copy strong {
  font-size: var(--font-sm); font-weight: 700; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.rail-persona-copy em { font-size: var(--font-xs); font-style: normal; letter-spacing: 0.1em; color: var(--text-muted); }
.rail-hamburger {
  display: none; flex-direction: column; align-items: center; justify-content: center; gap: 4px;
  width: 32px; height: 32px; border: 1px solid var(--border-subtle); border-radius: var(--radius-sm);
  background-color: transparent; color: var(--text-secondary); cursor: pointer;
}
.rail-hamburger span { width: 14px; height: 2px; border-radius: var(--radius-full); background-color: currentColor; }
.rail-icon {
  display: inline-flex; align-items: center; justify-content: center; width: 32px; height: 32px;
  border: 1px solid transparent; border-radius: var(--radius-sm);
  background-color: transparent; color: var(--text-secondary); font: inherit; cursor: pointer;
}
.rail-fold {
  flex: none; width: 32px; height: 32px; border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm); background-color: transparent;
  color: var(--text-secondary); font: inherit; cursor: pointer;
}
.rail-hamburger:hover, .rail-fold:hover, .rail-icon:hover { background-color: var(--surface-hover); color: var(--text-primary); }
.rail-new { flex: none; }
.rail-nav { display: flex; flex-direction: column; gap: 2px; }
.rail-nav-item {
  display: flex; align-items: center; gap: var(--space-2); padding: var(--space-2);
  border: 1px solid transparent; border-radius: var(--radius-md); background-color: transparent;
  color: var(--text-secondary); font: inherit; font-size: var(--font-sm); text-align: left; cursor: pointer;
}
.rail-nav-item:hover { background-color: var(--surface-hover); color: var(--text-primary); }
.rail-nav-item[aria-current='true'] {
  border-color: var(--border-glass); background-color: var(--brand-soft); color: var(--text-brand);
}
.rail-nav-icon { flex: none; width: 18px; height: 18px; }
.rail-nav-label { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rail-sessions { flex: 1; min-height: 0; overflow: hidden; }
/* 归档列表嵌进悬浮岛：容器已提供玻璃，内部不再叠一层模糊（省合成开销） */
.rail-sessions :deep(.sidebar) {
  width: 100%; height: 100%; background: transparent; border-right: none; box-shadow: none;
  -webkit-backdrop-filter: none; backdrop-filter: none;
}
.rail-life { flex: none; padding: 0 var(--space-1); font-size: var(--font-xs); line-height: 1.5; color: var(--text-muted); }
.rail-life-now { color: var(--text-brand); font-weight: 600; }
.rail-life-event { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rail-foot { display: flex; flex: none; align-items: center; gap: var(--space-1); }
.presence {
  display: inline-flex; align-items: center; gap: 6px; padding: 4px 8px;
  border: 1px solid var(--border-subtle); border-radius: var(--radius-full);
  color: var(--text-secondary); font-size: var(--font-xs); white-space: nowrap;
}
.presence-dot { width: 6px; height: 6px; border-radius: var(--radius-full); background-color: var(--status-ok); }
.rail-chip {
  padding: 4px 8px; border: 1px solid var(--border-subtle); border-radius: var(--radius-full);
  background-color: transparent; color: var(--text-secondary); font: inherit; font-size: var(--font-xs);
  font-variant-numeric: tabular-nums; white-space: nowrap; cursor: pointer;
}
.rail-foot-actions { display: flex; align-items: center; gap: 2px; margin-left: auto; }

/* 折叠态：只留 64px 图标条 */
.rail-shell.is-collapsed { width: 64px; }
.rail-shell.is-collapsed .rail-persona-copy, .rail-shell.is-collapsed .rail-nav-label,
.rail-shell.is-collapsed .rail-new, .rail-shell.is-collapsed .rail-life,
.rail-shell.is-collapsed .presence, .rail-shell.is-collapsed .rail-chip { display: none; }
.rail-shell.is-collapsed .rail-body { padding: var(--space-2); }
.rail-shell.is-collapsed .rail-nav-item, .rail-shell.is-collapsed .rail-foot-actions { justify-content: center; }

/* 窄屏（< 960px，含 360×640 与 640×450 E2E 视口）：同一份 DOM 重排成顶部胶囊条 */
@media (max-width: 959px) {
  .rail-shell { right: var(--space-1); bottom: auto; width: auto; height: 52px; }
  .rail-glass { border-radius: var(--radius-full); }
  .rail-body { flex-direction: row; align-items: center; padding: var(--space-1) var(--space-2); }
  .rail-hamburger { display: inline-flex; }
  .rail-persona { flex: none; }
  .rail-nav { flex-direction: row; }
  .rail-new, .rail-fold, .rail-life, .rail-nav-item[data-narrow-hidden], .rail-theme, .rail-settings { display: none; }
  .rail-sessions {
    position: fixed; top: 0; bottom: 0; left: 0; width: 280px; max-width: 86vw; z-index: var(--z-drawer);
    transform: translateX(-105%); transition: transform 240ms var(--ease-out-expo);
  }
  .rail-sessions.is-open { transform: none; }
}

/* ≤768px：归档列表交回 SessionList 自己的抽屉规则（它按 .open 做 fixed 抽屉） */
@media (max-width: 768px) {
  .rail-sessions { display: contents; }
  .rail-sessions :deep(.sidebar) {
    width: 280px; background-color: var(--surface-glass-drawer); border-right: 1px solid var(--border-subtle);
    box-shadow: var(--shadow-glass-lg);
    -webkit-backdrop-filter: blur(var(--glass-blur)) saturate(var(--glass-saturate));
    backdrop-filter: blur(var(--glass-blur)) saturate(var(--glass-saturate));
  }
}
</style>
