// 微内核插件基建 Slice 3 —— 插件自描述配置表单回归
// 覆盖四件事：
//  1) boolean / string / number / select 四种控件都按 schema 渲染，带 label、description 与 GET 拿到的初始值；
//  2) 保存只提交改动过的 key（后端契约是「增量 values」，多带未改动的键等于替用户拍板）；
//  3) 后端 400 的 error 原样透出；数字项空值/非数字由前端拦下，根本不发 PUT；
//  4) 状态隔离：父组件每 10 秒轮询会整份替换 plugins 数组（schema 换引用），
//     dirty 的键绝不能被重置——否则用户打到一半的字会被一次轮询抹掉。
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const apiFetchMock = vi.hoisted(() => vi.fn())

vi.mock('../../../api', () => ({ apiFetch: apiFetchMock }))

import PluginConfigForm from '../PluginConfigForm.vue'
import type { PluginConfigField } from '../PluginConfigForm.vue'

const SCHEMA: PluginConfigField[] = [
  { key: 'verbose', type: 'boolean', label: '详细日志', description: '开启后记录每条工具调用' },
  { key: 'greeting', type: 'string', label: '问候语', description: '插件首次回复时使用', max_length: 40 },
  { key: 'retries', type: 'number', label: '重试次数', min: 0, max: 10, step: 1 },
  {
    key: 'mode',
    type: 'select',
    label: '运行模式',
    options: [
      { value: 'fast', label: '快速' },
      { value: 'safe', label: '谨慎' },
    ],
  },
]

const VALUES = { verbose: true, greeting: '你好呀', retries: 3, mode: 'safe' }
const DEFAULTS = { verbose: false, greeting: 'hi', retries: 1, mode: 'fast' }

function reply(body: unknown, ok = true, status = 200) {
  return { ok, status, json: async () => body }
}

function configBody(values: Record<string, unknown> = VALUES, ok = true) {
  return { ok, name: 'demo', config_schema: SCHEMA, values, defaults: DEFAULTS }
}

beforeEach(() => {
  vi.clearAllMocks()
  apiFetchMock.mockImplementation(async (_path: string, init?: RequestInit) => (
    init?.method === 'PUT'
      ? reply(configBody({ ...VALUES, ...JSON.parse(String(init.body)).values }))
      : reply(configBody())
  ))
})

async function mountForm(schema: PluginConfigField[] = SCHEMA) {
  const wrapper = mount(PluginConfigForm, { props: { pluginName: 'demo', schema } })
  await flushPromises()
  return wrapper
}

function putCalls(): RequestInit[] {
  return apiFetchMock.mock.calls
    .filter(call => call[1]?.method === 'PUT')
    .map(call => call[1] as RequestInit)
}

describe('PluginConfigForm（Slice 3）', () => {
  it('四种控件按 schema 渲染，带 label / description / GET 初始值', async () => {
    const wrapper = await mountForm()

    // GET 打到了正确的地址
    expect(apiFetchMock.mock.calls[0][0]).toBe('/api/plugins/demo/config')

    const check = wrapper.find('input[type="checkbox"]')
    const text = wrapper.find('input[type="text"]')
    const number = wrapper.find('input[type="number"]')
    const select = wrapper.find('select')

    expect(check.exists()).toBe(true)
    expect(text.exists()).toBe(true)
    expect(number.exists()).toBe(true)
    expect(select.exists()).toBe(true)

    // 初始值来自 GET 的 values（不是默认值）
    expect((check.element as HTMLInputElement).checked).toBe(true)
    expect((text.element as HTMLInputElement).value).toBe('你好呀')
    expect((number.element as HTMLInputElement).value).toBe('3')
    expect((select.element as HTMLSelectElement).value).toBe('safe')
    expect(text.attributes('maxlength')).toBe('40')

    // label 与 description 都在，且 label 用 for 指到控件 id
    expect(wrapper.text()).toContain('详细日志')
    expect(wrapper.text()).toContain('开启后记录每条工具调用')
    expect(wrapper.text()).toContain('问候语')
    expect(wrapper.text()).toContain('插件首次回复时使用')
    expect(wrapper.text()).toContain('重试次数')
    expect(wrapper.text()).toContain('运行模式')
    expect(wrapper.find('label[for="plugin-config-demo-greeting"]').exists()).toBe(true)
    expect(text.attributes('id')).toBe('plugin-config-demo-greeting')
    // select 的可选项来自 options
    expect(select.findAll('option').map(option => option.text())).toEqual(['快速', '谨慎'])
    wrapper.unmount()
  })

  it('保存只提交改动过的 key，成功后提示 ✓ 已保存', async () => {
    const wrapper = await mountForm()

    await wrapper.find('input[type="text"]').setValue('晚安')
    await wrapper.find('select').setValue('fast')
    await flushPromises()

    const button = wrapper.find('button')
    expect(button.text()).toContain('2')
    await button.trigger('click')
    await flushPromises()

    const calls = putCalls()
    expect(calls).toHaveLength(1)
    // 只带 dirty 的两个键：verbose / retries 一律不出现
    expect(JSON.parse(String(calls[0].body))).toEqual({ values: { greeting: '晚安', mode: 'fast' } })
    expect(new Headers(calls[0].headers).get('Content-Type')).toBe('application/json')
    expect(apiFetchMock.mock.calls[1][0]).toBe('/api/plugins/demo/config')

    expect(wrapper.find('.settings-msg').text()).toBe('✓ 已保存')
    expect(wrapper.find('.settings-msg').classes()).not.toContain('is-error')
    // 保存成功后脏标记清空，按钮重新回落到「暂无改动」
    expect(wrapper.find('button').attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('后端 400 的 error 原样展示为 ✗ <error>', async () => {
    const wrapper = await mountForm()
    apiFetchMock.mockImplementationOnce(async () => (
      reply({ ok: false, error: 'mode 不在可选项内：turbo' }, false, 400)
    ))

    await wrapper.find('input[type="text"]').setValue('随便')
    await flushPromises()
    await wrapper.find('button').trigger('click')
    await flushPromises()

    const msg = wrapper.find('.settings-msg')
    expect(msg.text()).toBe('✗ mode 不在可选项内：turbo')
    expect(msg.classes()).toContain('is-error')
    expect(msg.attributes('role')).toBe('alert')
    // 失败不清脏标记：用户改的内容还在，可以改完再存
    expect(wrapper.find('button').text()).toContain('1')
    wrapper.unmount()
  })

  it('数字项空值/非数字由前端拦下，不发 PUT', async () => {
    const wrapper = await mountForm()

    await wrapper.find('input[type="text"]').setValue('改一下')
    await wrapper.find('input[type="number"]').setValue('')
    await flushPromises()

    expect(wrapper.find('.settings-msg').text()).toContain('重试次数 需要填写有效数字')
    await wrapper.find('button').trigger('click')
    await flushPromises()

    expect(putCalls()).toHaveLength(0)
    expect(wrapper.find('.settings-msg').text()).toContain('已拦下未提交')
    wrapper.unmount()
  })

  it('父组件 10 秒轮询替换 schema 引用时，用户正在编辑的值不被冲掉', async () => {
    const wrapper = await mountForm()

    await wrapper.find('input[type="text"]').setValue('编辑中的内容')
    await flushPromises()

    // 模拟轮询：plugins 数组整份换新，schema 每一项都是新对象、引用全新
    const repolled: PluginConfigField[] = SCHEMA.map(field => ({ ...field }))
    await wrapper.setProps({ schema: repolled })
    await flushPromises()
    // 再换一次，确认不是只挡住第一轮
    await wrapper.setProps({ schema: SCHEMA.map(field => ({ ...field })) })
    await flushPromises()

    expect((wrapper.find('input[type="text"]').element as HTMLInputElement).value).toBe('编辑中的内容')
    // 没被碰过的键仍按服务端值走
    expect((wrapper.find('input[type="number"]').element as HTMLInputElement).value).toBe('3')
    // 轮询不该触发任何额外请求（只有挂载那一次 GET）
    expect(apiFetchMock.mock.calls).toHaveLength(1)

    // dirty 仍在，保存依旧只提交这一个键
    await wrapper.find('button').trigger('click')
    await flushPromises()
    expect(JSON.parse(String(putCalls()[0].body))).toEqual({ values: { greeting: '编辑中的内容' } })
    wrapper.unmount()
  })

  it('secret 字段渲染为 password 且只显示占位符，编辑提交后恢复空值', async () => {
    const secretSchema: PluginConfigField[] = [
      { key: 'api_key', type: 'string', secret: true, label: 'API Key', max_length: 128 },
      { key: 'mode', type: 'string', label: '模式' },
    ]
    apiFetchMock.mockImplementation(async (_path: string, init?: RequestInit) => (
      init?.method === 'PUT'
        ? reply({ ok: true, name: 'web_search', config_schema: secretSchema, values: { api_key: '****', mode: 'tools' }, defaults: { api_key: '', mode: 'tools' } })
        : reply({ ok: true, name: 'web_search', config_schema: secretSchema, values: { api_key: '****', mode: 'tools' }, defaults: { api_key: '', mode: 'tools' } })
    ))

    const wrapper = mount(PluginConfigForm, { props: { pluginName: 'web_search', schema: secretSchema } })
    await flushPromises()

    const pwd = wrapper.find('input[type="password"]')
    expect(pwd.exists()).toBe(true)
    expect((pwd.element as HTMLInputElement).value).toBe('')
    expect(pwd.attributes('placeholder')).toContain('****')

    await pwd.setValue('sk-fresh-key')
    await flushPromises()
    await wrapper.find('button').trigger('click')
    await flushPromises()

    expect(JSON.parse(String(putCalls()[0].body))).toEqual({ values: { api_key: 'sk-fresh-key' } })
    expect((wrapper.find('input[type="password"]').element as HTMLInputElement).value).toBe('')
    wrapper.unmount()
  })
})
