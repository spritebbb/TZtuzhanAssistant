import { mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import AgentPanel from '../AgentPanel.vue'
import SettingsPanel from '../SettingsPanel.vue'

vi.mock('../../api', () => ({
  apiFetch: vi.fn(async () => ({ ok: true, json: async () => ({ ok: true }) })),
}))
vi.mock('../../utils/tts', () => ({
  getTtsAutoPlay: vi.fn(() => false), setTtsAutoPlay: vi.fn(), stopTts: vi.fn(),
}))

afterEach(() => { document.body.innerHTML = '' })

describe('Q5 panel accessibility', () => {
  it('exposes settings and agent panels as named modal dialogs', () => {
    const settings = mount(SettingsPanel, { props: { show: true }, attachTo: document.body })
    expect(document.querySelector('[role="dialog"][aria-label="设置"]')).not.toBeNull()
    expect(document.querySelector('[aria-label="关闭设置"]')).not.toBeNull()
    for (const control of Array.from(document.querySelectorAll<HTMLInputElement | HTMLSelectElement>('.settings input:not([type="hidden"]), .settings select'))) {
      expect(control.getAttribute('aria-label') || control.getAttribute('placeholder')).toBeTruthy()
    }
    settings.unmount()

    const agent = mount(AgentPanel, { props: { show: true }, attachTo: document.body })
    expect(document.querySelector('[role="dialog"][aria-label="任务代理"]')).not.toBeNull()
    expect(document.querySelector('[aria-label="关闭任务代理"]')).not.toBeNull()
    agent.unmount()
  })
})
