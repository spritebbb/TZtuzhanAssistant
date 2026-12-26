// Phase 3 · Slice 3.5（用户实测反馈后简化）—— 模型页首屏精简回归
// 三条断言对应三个「做错就会让用户多花时间」的点：
// 1. 服务商预设只能改「地址 + 模型名」，**绝不能**清掉已经填好的 API Key；
// 2. 低频项收进 <details> 且默认闭合，首屏不该被生图/识图/记忆检索淹没；
// 3. 高频核心四项（地址 / 模型 / Key / 联网开关）必须首屏可见且可编辑。
import { mount } from '@vue/test-utils'
import { ref } from 'vue'
import { describe, expect, it } from 'vitest'

import ModelConfigPane from '../ModelConfigPane.vue'
import type { SettingsForm, SettingsState } from '../../../composables/useSettingsState'

function baseForm(overrides: Partial<SettingsForm> = {}): SettingsForm {
  return {
    llm_base_url: '', llm_model: '', llm_temperature: '0.8', llm_max_tokens: '500',
    llm_price_input_per_mtok: '2', llm_price_output_per_mtok: '8', llm_api_key: '',
    search_enabled: true, search_engine: 'deepseek', search_api_key: '',
    image_base_url: '', image_model: '', image_api_key: '',
    vision_base_url: '', vision_model: '', vision_api_key: '',
    mood_city: '', memory_semantic: true, desktop_awareness: false,
    memory_embed_base_url: '', memory_embed_model: '', memory_embed_api_key: '',
    memory_rerank_base_url: '', memory_rerank_model: '', memory_rerank_api_key: '',
    proactive_new_user_days: '3', proactive_new_user_idle_hours: '2',
    proactive_surprise_min_gap_days: '7', proactive_surprise_chance_percent: '50',
    proactive_surprise_idle_minutes: '120',
    ...overrides,
  }
}

/** 只喂面板真正用到的那两个 ref（form / config），其余状态置空并断言式转型。 */
function makeState(form: SettingsForm): SettingsState {
  return {
    form: ref(form),
    config: ref({
      llm_base_url: 'https://api.deepseek.com/v1',
      llm_model: 'deepseek-chat',
      llm_api_key_masked: 'sk-**** 已配置',
      search_enabled: true,
    }),
  } as unknown as SettingsState
}

function mountPane(form: SettingsForm) {
  const state = makeState(form)
  const wrapper = mount(ModelConfigPane, { props: { state } })
  return { wrapper, form: state.form.value }
}

function clickPreset(wrapper: ReturnType<typeof mountPane>['wrapper'], label: string): void {
  const button = wrapper.findAll('.settings-presets button').find(item => item.text() === label)
  expect(button, `缺少预设按钮「${label}」`).toBeTruthy()
  void button!.trigger('click')
}

describe('ModelConfigPane · 服务商快捷预设', () => {
  it('DeepSeek 官方 / 硅基流动 / 清空自定义 只填地址与模型，绝不清空已填 API Key', () => {
    const { wrapper, form } = mountPane(baseForm({ llm_api_key: 'sk-user-already-typed' }))

    clickPreset(wrapper, 'DeepSeek 官方')
    expect(form.llm_base_url).toBe('https://api.deepseek.com/v1')
    expect(form.llm_model).toBe('deepseek-chat')
    expect(form.llm_api_key).toBe('sk-user-already-typed')

    clickPreset(wrapper, '硅基流动')
    expect(form.llm_base_url).toBe('https://api.siliconflow.cn/v1')
    expect(form.llm_model).toBe('deepseek-ai/DeepSeek-V3')
    expect(form.llm_api_key).toBe('sk-user-already-typed')

    clickPreset(wrapper, '清空自定义')
    expect(form.llm_base_url).toBe('')
    expect(form.llm_model).toBe('')
    expect(form.llm_api_key).toBe('sk-user-already-typed')
  })
})

describe('ModelConfigPane · 低频项折叠', () => {
  it('4 组高级项默认全部闭合，且标题与需求一一对应', () => {
    const { wrapper } = mountPane(baseForm())
    const folds = wrapper.findAll('details.settings-fold')

    expect(folds).toHaveLength(4)
    const titles = folds.map(fold => fold.find('summary').text())
    expect(titles[0]).toContain('高级对话参数')
    expect(titles[1]).toContain('图像生成')
    expect(titles[2]).toContain('识图')
    expect(titles[3]).toContain('记忆检索')

    for (const fold of folds) {
      expect(fold.attributes('open'), `${fold.find('summary').text()} 应默认闭合`).toBeUndefined()
    }
  })
})

describe('ModelConfigPane · 首屏核心字段', () => {
  it('API 地址 / 模型 / API Key / 启用联网搜索 都在首屏可见且可编辑', async () => {
    const { wrapper, form } = mountPane(baseForm())

    const labels = ['对话模型 API 地址', '对话模型名称', '对话模型 API Key', '启用联网搜索']
    for (const label of labels) {
      const field = wrapper.find(`[aria-label="${label}"]`)
      expect(field.exists(), `首屏缺少字段「${label}」`).toBe(true)
      // 首屏 = 不在任何折叠块里（折叠后不可见就等于没放在首屏）
      expect(field.element.closest('details'), `「${label}」不该塞进折叠块`).toBeNull()
    }

    await wrapper.get('[aria-label="对话模型 API 地址"]').setValue('https://api.deepseek.com/v1')
    await wrapper.get('[aria-label="对话模型名称"]').setValue('deepseek-chat')
    await wrapper.get('[aria-label="对话模型 API Key"]').setValue('sk-typed-in-pane')
    await wrapper.get('[aria-label="启用联网搜索"]').setValue(false)

    expect(form.llm_base_url).toBe('https://api.deepseek.com/v1')
    expect(form.llm_model).toBe('deepseek-chat')
    expect(form.llm_api_key).toBe('sk-typed-in-pane')
    expect(form.search_enabled).toBe(false)
  })

  it('联网搜索说明点明「主 Key 自动复用」与「扩展 → 联网搜索」两条路', () => {
    const { wrapper } = mountPane(baseForm())
    const text = wrapper.text()
    expect(text).toContain('复用')
    expect(text).toContain('「扩展 → 联网搜索」')
    expect(wrapper.find('[aria-label="搜索引擎"]').exists()).toBe(true)
  })
})
