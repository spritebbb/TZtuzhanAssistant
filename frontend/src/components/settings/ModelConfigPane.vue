<script setup lang="ts">
// Phase 3 · Slice 3.5 —— 模型配置分类面板（默认激活）
// 只渲染表单，不持有状态：字段值全部来自 composables/useSettingsState.ts 的 form，
// 因此切到别的分类再切回来，正在编辑的内容不会丢。
// 说明：配置接口目前只有「对话模型（LLM）」一套端点，没有独立的「强模型」字段，
// 这里如实只渲染后端真实支持的字段，不凭空造一个保存不了的下拉框。
import type { SettingsState } from '../../composables/useSettingsState'

const props = defineProps<{ state: SettingsState }>()
const s = props.state
</script>

<template>
  <div class="settings-pane">
    <h3 class="settings-group">对话模型</h3>

    <div class="settings-row">
      <label>API 地址</label>
      <input v-model="s.form.value.llm_base_url" type="text" aria-label="对话模型 API 地址"
        :placeholder="s.config.value.llm_base_url || ''">
    </div>
    <div class="settings-row">
      <label>模型</label>
      <input v-model="s.form.value.llm_model" type="text" aria-label="对话模型名称"
        :placeholder="s.config.value.llm_model || 'deepseek-chat'">
    </div>
    <div class="settings-row">
      <label>温度</label>
      <input v-model="s.form.value.llm_temperature" type="number" aria-label="对话模型温度"
        step="0.1" min="0" max="2" :placeholder="String(s.config.value.llm_temperature ?? 0.8)">
    </div>
    <div class="settings-row">
      <label>最大 tokens</label>
      <input v-model="s.form.value.llm_max_tokens" type="number" aria-label="对话模型最大 tokens"
        min="1" step="50" :placeholder="String(s.config.value.llm_max_tokens ?? 500)">
    </div>
    <div class="settings-row">
      <label>输入单价</label>
      <input v-model="s.form.value.llm_price_input_per_mtok" type="number"
        aria-label="输入单价（元每百万token）" min="0.01" step="0.5"
        :placeholder="String(s.config.value.llm_price_input_per_mtok ?? 2)">
    </div>
    <div class="settings-row">
      <label>输出单价</label>
      <input v-model="s.form.value.llm_price_output_per_mtok" type="number"
        aria-label="输出单价（元每百万token）" min="0.01" step="0.5"
        :placeholder="String(s.config.value.llm_price_output_per_mtok ?? 8)">
    </div>
    <p class="settings-hint">单价用于账本的金额估算（元/百万 tokens，按服务商价格填）。</p>
    <div class="settings-row">
      <label>API Key</label>
      <input v-model="s.form.value.llm_api_key" type="password" aria-label="对话模型 API Key"
        :placeholder="s.config.value.llm_api_key_masked || '留空保持当前'" autocomplete="off">
    </div>

    <h3 class="settings-group">联网搜索</h3>
    <div class="settings-row">
      <label>启用搜索</label>
      <input v-model="s.form.value.search_enabled" type="checkbox" aria-label="启用联网搜索">
    </div>
    <div class="settings-row">
      <label>引擎</label>
      <select v-model="s.form.value.search_engine" aria-label="搜索引擎">
        <option value="bing">Bing</option>
        <option value="ddg">DuckDuckGo</option>
        <option value="bocha">博查</option>
      </select>
    </div>
    <div class="settings-row">
      <label>搜索 API Key</label>
      <input v-model="s.form.value.search_api_key" type="password" aria-label="搜索 API Key"
        :placeholder="s.config.value.search_api_key_masked || '留空保持当前'" autocomplete="off">
    </div>

    <h3 class="settings-group">图像生成</h3>
    <div class="settings-row">
      <label>API 地址</label>
      <input v-model="s.form.value.image_base_url" type="text" aria-label="图像生成 API 地址"
        :placeholder="s.config.value.image_base_url || ''">
    </div>
    <div class="settings-row">
      <label>模型</label>
      <input v-model="s.form.value.image_model" type="text" aria-label="图像生成模型名称"
        :placeholder="s.config.value.image_model || 'Qwen/Qwen-Image'">
    </div>
    <div class="settings-row">
      <label>API Key</label>
      <input v-model="s.form.value.image_api_key" type="password" aria-label="图像生成 API Key"
        :placeholder="s.config.value.image_api_key_masked || '留空保持当前'" autocomplete="off">
    </div>

    <h3 class="settings-group">识图（视觉模型）</h3>
    <div class="settings-row">
      <label>API 地址</label>
      <input v-model="s.form.value.vision_base_url" type="text" aria-label="视觉模型 API 地址"
        :placeholder="s.config.value.vision_base_url || '留空则用 LLM 端点'">
    </div>
    <div class="settings-row">
      <label>模型</label>
      <input v-model="s.form.value.vision_model" type="text" aria-label="视觉模型名称"
        :placeholder="s.config.value.vision_model || 'Qwen/Qwen2.5-VL-72B-Instruct'">
    </div>
    <div class="settings-row">
      <label>API Key</label>
      <input v-model="s.form.value.vision_api_key" type="password" aria-label="视觉模型 API Key"
        :placeholder="s.config.value.vision_api_key_masked || '留空保持当前'" autocomplete="off">
    </div>

    <h3 class="settings-group">记忆检索</h3>
    <div class="settings-row is-wide">
      <label>语义检索</label>
      <input v-model="s.form.value.memory_semantic" type="checkbox" aria-label="启用语义检索">
    </div>
    <p class="settings-hint">开启后换了说法也能想起来（按意思匹配）；关闭则只按字面精确匹配。</p>

    <h4 class="settings-group">Embedding（向量化）</h4>
    <div class="settings-row">
      <label>API 地址</label>
      <input v-model="s.form.value.memory_embed_base_url" type="text"
        aria-label="记忆 Embedding API 地址"
        :placeholder="s.config.value.memory_embed_base_url || '留空则用本地模型'">
    </div>
    <div class="settings-row">
      <label>模型</label>
      <input v-model="s.form.value.memory_embed_model" type="text" aria-label="记忆 Embedding 模型名称"
        :placeholder="s.config.value.memory_embed_model || 'BAAI/bge-m3'">
    </div>
    <div class="settings-row">
      <label>API Key</label>
      <input v-model="s.form.value.memory_embed_api_key" type="password" aria-label="记忆 Embedding API Key"
        :placeholder="s.config.value.memory_embed_api_key_masked || '留空则复用对话模型 Key'" autocomplete="off">
    </div>
    <p class="settings-hint">接口地址与模型留空则使用本地/默认模式（本地 BGE 模型，失败再退回词面检索）。</p>

    <h4 class="settings-group">Rerank（召回重排）</h4>
    <div class="settings-row">
      <label>API 地址</label>
      <input v-model="s.form.value.memory_rerank_base_url" type="text"
        aria-label="记忆 Rerank API 地址"
        :placeholder="s.config.value.memory_rerank_base_url || '留空则不重排'">
    </div>
    <div class="settings-row">
      <label>模型</label>
      <input v-model="s.form.value.memory_rerank_model" type="text" aria-label="记忆 Rerank 模型名称"
        :placeholder="s.config.value.memory_rerank_model || 'BAAI/bge-reranker-v2-m3'">
    </div>
    <div class="settings-row">
      <label>API Key</label>
      <input v-model="s.form.value.memory_rerank_api_key" type="password" aria-label="记忆 Rerank API Key"
        :placeholder="s.config.value.memory_rerank_api_key_masked || '留空则复用上面的 Key'" autocomplete="off">
    </div>
    <p class="settings-hint">留空则跳过重排，直接按本地融合顺序取记忆（重排失败也会自动退回原顺序）。</p>
  </div>
</template>
