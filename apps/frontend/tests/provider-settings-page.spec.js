// @vitest-environment jsdom
import { createApp, h, reactive } from 'vue'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, expect, it, vi } from 'vitest'
import { Notify, Quasar } from 'quasar'
import { quasarOptions } from './quasar-options'

vi.mock('quasar', async () => ({ ...await import('quasar/dist/quasar.client.js'), Notify: { create: vi.fn() } }))
vi.mock('src/boot/axios', () => ({ api: { get: vi.fn(), post: vi.fn(), put: vi.fn() } }))
vi.mock('src/composables/confirm', () => ({ useConfirm: () => ({ confirm: async () => true }) }))

import Page from '../src/features/providers/ProviderSettingsPage.vue'
import { api } from 'src/boot/axios'
import { useAuthStore } from '../src/stores/auth'
import { useProviderStore } from '../src/stores/providers'

let app, root
afterEach(() => {
  app?.unmount()
  root?.remove()
  vi.clearAllMocks()
  vi.restoreAllMocks()
})

it('keeps global and personal lists and creation scopes separate when switching pages', async () => {
  vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
  api.get.mockImplementation((url, config) => {
    if (url === '/general-settings') return Promise.resolve({ data: { modelTrustEnabled: true, publicBaseUrl: 'https://mato.test' } })
    if (url === '/providers/personal-policy') return Promise.resolve({ data: { personalProvidersEnabled: false } })
    if (url === '/providers/codex/status') return Promise.resolve({ data: { authenticated: false } })
    if (url === '/providers' && config?.params?.scope === 'instance') return Promise.resolve({ data: {
      providers: [{ id: 'shared', name: 'Team', adapterType: 'openai-compatible', enabled: true, config: { baseUrl: 'https://team.example' } }],
      models: []
    } })
    if (url === '/providers' && config?.params?.scope === 'personal') return Promise.resolve({ data: {
      providers: [
        { id: 'mine', name: 'Privat', adapterType: 'openai-compatible', enabled: true, hasCredential: true,
          config: { baseUrl: 'https://api.openai.com/v1' }, supportsRealtime: true },
        { id: 'mini', name: 'MiniMax', adapterType: 'openai-compatible', enabled: true, hasCredential: true, supportsAccountQuota: true,
          config: { baseUrl: 'https://api.minimax.io/anthropic/v1', apiType: 'messages' } },
        { id: 'claude', name: 'Anthropic', adapterType: 'anthropic', enabled: true, supportsUsageAccounting: true },
        { id: 'copilot', name: 'GitHub Copilot', adapterType: 'github-copilot', enabled: true, supportsUsageAccounting: true },
        { id: 'internal', name: 'Sprachstack', adapterType: 'internal-realtime', enabled: true }
      ],
      models: [
        { id: 'rt', modelId: 'realtime', providerId: 'mine', enabled: true, capabilities: ['realtime_audio'], executableCapabilities: [] },
        { id: 'chat', modelId: 'chat', providerId: 'mine', enabled: true, capabilities: ['chat'], executableCapabilities: ['chat'] },
        { id: 'ready', name: 'Verfügbar', providerId: 'internal', enabled: true, capabilities: ['realtime_audio'], executableCapabilities: ['realtime_audio'] },
        { id: 'broken', name: 'Defekt', providerId: 'internal', enabled: true, capabilities: ['realtime_audio'], executableCapabilities: [] }
      ]
    } })
    if (url === '/providers/mini/quota') return Promise.resolve({ data: { windows: [{ windowSeconds: 18000, remainingPercent: 73 }] } })
    if (url === '/token-usage/me' && config?.params?.providerId === 'claude' && config.params.period === '30') return Promise.resolve({ data: [
      { provider_id: 'claude', provider_usage: { amount: '0.125', unit: 'USD', source: 'estimated', missingAttempts: 0 } }
    ] })
    if (url === '/token-usage/me' && config?.params?.providerId === 'copilot' && config.params.period === '30') return Promise.resolve({ data: [
      { provider_id: 'copilot', provider_usage: { amount: '400.39388', unit: 'github_ai_credit', source: 'reported', missingAttempts: 3568 } },
      { provider_id: 'copilot', provider_usage: { amount: '428', unit: 'github_ai_credit', source: 'reported', missingAttempts: 0 } }
    ] })
    throw new Error(`Unexpected request: ${url}`)
  })
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/', component: { render: () => null } },
    { path: '/settings/personalization', name: 'settings-personalization', component: { render: () => null } }
  ] })
  await router.push('/')
  root = document.createElement('div')
  document.body.append(root)
  const pinia = createPinia()
  const props = reactive({ admin: true })
  app = createApp({ render: () => h(Page, props) })
  app.use(pinia).use(router).use(Quasar, quasarOptions)
  useAuthStore(pinia).isAdmin = true
  app.config.globalProperties.$q.notify = vi.fn()
  app.mount(root)
  const providers = useProviderStore(pinia)
  for (const admin of [true, false]) {
    props.admin = admin
    if (admin) {
      const tabs = [...root.querySelectorAll('[role="tab"]')]
      expect(tabs[0].textContent).toContain('Einstellungen')
      await vi.waitFor(() => expect(root.querySelector('[aria-label="Persönliche Provider erlauben"]')).not.toBeNull())
      expect(root.querySelector('.provider-card-list')).toBeNull()
      expect(root.textContent).not.toContain('Provider hinzufügen')
      const trustToggle = await vi.waitUntil(() => root.querySelector('[aria-label="Modelltrennung"]:not(.disabled)'))
      for (const [label, key, value] of [
        ['Verhindern', 'publicModelSwitch', 'block'],
        ['An Modell anpassen', 'sessionTrustOnSwitch', 'follow'],
        ['Vertrauensstufe in den Session-Einstellungen ausblenden', 'hideSessionTrust', true]
      ]) {
        api.put.mockResolvedValueOnce({ data: { [key]: value } })
        if (key === 'hideSessionTrust') root.querySelector(`[aria-label="${label}"]`).click()
        else {
          const index = key === 'publicModelSwitch' ? 0 : 1
          root.querySelectorAll('[role="combobox"]')[index].click()
          const option = await vi.waitUntil(() => [...document.querySelectorAll('[role="option"]')].find(item => item.textContent.includes(label)))
          option.click()
        }
        await vi.waitFor(() => expect(useAuthStore(pinia)[key]).toBe(value))
        expect(api.put).toHaveBeenLastCalledWith('/general-settings', { [key]: value })
      }
      api.put.mockClear().mockResolvedValueOnce({ data: { modelTrustEnabled: false, publicBaseUrl: 'https://mato.test' } }).mockRejectedValueOnce(new Error('offline'))
      trustToggle.click()
      await vi.waitFor(() => expect(root.querySelector('[role="combobox"]')).toBeNull())
      expect(root.textContent).not.toContain('Vertrauensstufe in den Session-Einstellungen ausblenden')
      expect(api.put).toHaveBeenCalledWith('/general-settings', { modelTrustEnabled: false })
      await vi.waitUntil(() => !trustToggle.classList.contains('disabled'))
      trustToggle.click()
      await vi.waitFor(() => expect(api.put).toHaveBeenCalledTimes(2))
      expect(useAuthStore(pinia)).toMatchObject({ modelTrustEnabled: false, publicModelSwitch: 'block', sessionTrustOnSwitch: 'follow', hideSessionTrust: true })
      tabs.find((tab) => tab.textContent.includes('Verwaltung')).click()
      await vi.waitFor(() => expect(root.textContent).toContain('Team'))
    } else {
      await vi.waitFor(() => expect(root.querySelector('[role="tab"]')).toBeNull())
    }
    await vi.waitFor(() => expect(root.textContent).toContain(admin ? 'Team' : 'Privat'))
    expect(root.textContent).not.toContain(admin ? 'Privat' : 'Team')
    providers.selectScope(admin ? 'personal' : 'instance')
    const create = [...root.querySelectorAll('button')].find((button) => button.textContent.includes('Provider hinzufügen'))
    create.click()
    await vi.waitFor(() => expect(document.querySelector('.provider-dialog')).not.toBeNull())
    expect(providers.scope).toBe(admin ? 'instance' : 'personal')
    expect([...document.querySelectorAll('.provider-dialog .q-checkbox')].some((item) => item.textContent.includes('Global'))).toBe(false)
    document.querySelector('.provider-dialog button[aria-label="Dialog schließen"]').click()
    await vi.waitFor(() => expect(document.querySelector('.provider-dialog')).toBeNull())
  }
  providers.selectScope('instance')
  const dismiss = vi.fn()
  Notify.create.mockReturnValueOnce(dismiss)
  let finishSync
  api.post.mockImplementationOnce(() => new Promise(resolve => { finishSync = resolve }))
  root.querySelector('[aria-label="Modelle für Privat anzeigen"]').click()
  const sync = await vi.waitUntil(() => root.querySelector('[aria-label="Modelle aktualisieren"]:not(:disabled)'))
  const mixedProvider = sync.closest('.provider-card')
  expect(mixedProvider.textContent).toContain('Nicht verfügbar')
  expect(mixedProvider.textContent).toContain('1 aktiv · 2 Modelle')
  sync.click()
  await vi.waitFor(() => expect(Notify.create).toHaveBeenCalledWith(expect.objectContaining({
    message: 'Provider-Modelle werden synchronisiert …', spinner: true
  })))
  expect(sync.disabled).toBe(true)
  expect(root.querySelector('.q-linear-progress, [aria-label="Modelle aktualisieren"] .q-spinner')).toBeNull()
  expect(api.post).toHaveBeenCalledExactlyOnceWith('/providers/configuration/mine/models/sync', null, {
    params: { scope: 'personal' }, suppressErrorToast: true
  })
  finishSync({ data: {} })
  await vi.waitFor(() => expect(Notify.create).toHaveBeenCalledTimes(2))
  expect(Notify.create).toHaveBeenLastCalledWith({ type: 'positive', message: 'Provider-Modelle synchronisiert.' })
  expect(dismiss).toHaveBeenCalledOnce()

  useAuthStore(pinia).userId = 'owner'
  for (const [provider, amount, selector = '.text-subtitle1'] of [
    ['Anthropic', '0,13 US‑$'], ['GitHub Copilot', '8,28 US‑$'], ['MiniMax', '73 % übrig', 'dd']
  ]) {
    root.querySelector(`[aria-label="Aktionen für ${provider}"]`).click()
    const usageAction = await vi.waitUntil(() => [...document.querySelectorAll('.q-menu .q-item')]
      .find(item => item.textContent.includes('Verbrauch & Kosten')))
    usageAction.click()
    const dialog = () => document.querySelector('[aria-labelledby="provider-usage-title"]')
    await vi.waitFor(() => expect(dialog()?.querySelector(selector)?.textContent.trim()).toBe(amount))
    const close = [...dialog().querySelectorAll('button')].find(button => button.textContent === 'Schließen')
    close.click()
    await vi.waitFor(() => expect(dialog()).toBeNull())
  }

  const voiceProvider = root.querySelector('[aria-label="Modelle für Sprachstack anzeigen"]').closest('.provider-card')
  expect(voiceProvider.textContent).toContain('1 aktiv · 2 Modelle')
})
