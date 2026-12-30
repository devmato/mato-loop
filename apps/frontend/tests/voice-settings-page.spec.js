// @vitest-environment jsdom
import { createApp } from 'vue'
import { Dialog, Quasar } from 'quasar'
import { expect, it, vi } from 'vitest'
import { quasarOptions } from './quasar-options'
import VoiceSettingsPage from '../src/features/settings/VoiceSettingsPage.vue'
import { settingsNavigation } from '../src/features/settings/navigation'
import { device } from 'src/mobile/client'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))
vi.mock('src/mobile/client', () => ({ device: {
  addListener: vi.fn().mockResolvedValue(null),
  getDeviceState: async () => ({ carPlayAvailable: true, carPlayEnabled: false }),
  setCarPlay: vi.fn(async ({ enabled }) => ({ carPlayAvailable: true, carPlayEnabled: enabled }))
} }))

it('places app settings right after general settings in the native client', () => {
  const menu = settingsNavigation(false, { groupPermissions: {} })
  expect(menu.slice(0, 2).map(item => item.label)).toEqual(['Allgemein', 'App-Einstellungen'])
  expect(menu[1].to.name).toBe('settings-voice')
})

it('requires explicit consent for CarPlay voice access and disables it with one switch', async () => {
  vi.stubGlobal('scrollTo', vi.fn())
  const root = document.body.appendChild(document.createElement('div'))
  const app = createApp(VoiceSettingsPage).use(Quasar, { ...quasarOptions, plugins: { Dialog } })
  const choose = async label => {
    const button = await vi.waitUntil(() => [...document.querySelectorAll('.q-dialog button')]
      .find(item => item.textContent.trim() === label))
    expect(document.querySelector('.q-dialog').textContent).toContain('MatoLoop prüft nicht, wer spricht.')
    expect(device.setCarPlay).not.toHaveBeenCalled()
    button.click()
    await vi.waitUntil(() => !document.querySelector('.q-dialog'))
  }
  try {
    app.mount(root)
    const toggle = await vi.waitUntil(() => root.querySelector('[role="switch"]'))
    toggle.click()
    await choose('Abbrechen')
    expect(device.setCarPlay).not.toHaveBeenCalled()
    toggle.click()
    await choose('Aktivieren')
    expect(device.setCarPlay).toHaveBeenCalledExactlyOnceWith({ enabled: true, scope: 'voice' })
    expect(root.querySelectorAll('[role="switch"]')).toHaveLength(1)
    toggle.click()
    expect(device.setCarPlay).toHaveBeenLastCalledWith({ enabled: false })
  } finally {
    app.unmount()
    root.remove()
    vi.unstubAllGlobals()
  }
})
