// @vitest-environment jsdom
import { createApp } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import { Quasar, Notify, QBanner, QBtn, QCard, QCardSection, QDialog, QForm, QIcon, QInput, QItem, QItemLabel, QItemSection, QSelect, QSeparator, QToggle } from 'quasar'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))
vi.mock('src/boot/axios', () => ({ api: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() } }))
const confirm = vi.hoisted(() => vi.fn(async () => true))
vi.mock('src/composables/confirm', () => ({ useConfirm: () => ({ confirm }) }))
import { api } from '../src/boot/axios'
import RelaySettingsPage from '../src/features/settings/RelaySettingsPage.vue'
import AutomationWebhookDialog from '../src/features/automations/AutomationWebhookDialog.vue'

let app, root
const relay = { paired: true, publicUrl: 'https://relay.example.org', version: '1', teams: null, oauthEnabled: false, webhooksEnabled: false }
const endpoint = '/automations/automation/webhook'
const options = { source: 'local', auth: 'hmac', action: 'notify', match: { event: 'push' } }
const hook = { ...options, url: 'https://example.org/api/webhooks/first' }

async function mount(component, data, props = {}) {
  vi.stubGlobal('scrollTo', vi.fn())
  api.get.mockResolvedValueOnce({ data })
  app = createApp(component, props)
  app.use(createPinia()).use(Quasar, {
    components: { QBanner, QBtn, QCard, QCardSection, QDialog, QForm, QIcon, QInput, QItem, QItemLabel, QItemSection, QSelect, QSeparator, QToggle }, plugins: { Notify }
  })
  app.config.globalProperties.$q.notify = vi.fn()
  root = document.createElement('div')
  document.body.append(root)
  app.mount(root)
  await vi.waitFor(() => expect(document.querySelector('form')).not.toBeNull())
}

afterEach(() => { app.unmount(); root.remove(); vi.resetAllMocks(); vi.unstubAllGlobals() })

function input(field, value) {
  field.value = value
  field.dispatchEvent(new Event('input', { bubbles: true }))
}
const button = label => [...document.querySelectorAll('button')].find(item => item.textContent.trim().endsWith(label))
const submit = () => document.querySelector('form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))

it('pairs only over HTTPS and sends the selected features in the initial request', async () => {
  await mount(RelaySettingsPage, { ...relay, paired: false, publicUrl: null })
  const [url, code] = root.querySelectorAll('input')
  input(url, 'http://relay.example.org')
  input(code, 'ABCD-EFGH-JKLM')
  root.querySelectorAll('.q-toggle')[1].click()
  submit()
  await vi.waitFor(() => expect(root.textContent).toContain('HTTPS-Basisadresse'))
  expect(api.post).not.toHaveBeenCalled()
  api.post.mockResolvedValueOnce({ data: { ...relay, webhooksEnabled: true } })
  input(url, relay.publicUrl + '/')
  submit()
  await vi.waitFor(() => expect(api.post).toHaveBeenCalledWith('/relay/pair', {
    publicUrl: relay.publicUrl, code: 'ABCD-EFGH-JKLM', config: { oauthEnabled: false, webhooksEnabled: true, teams: null }
  }))
  expect(root.querySelector('input[type=password]')).toBeNull()
})

it('keeps unchanged Teams credentials out of relay updates and confirms disconnect before removing routes', async () => {
  const teams = { appId: '00000000-0000-4000-8000-000000000001', tenantId: '00000000-0000-4000-8000-000000000002' }
  await mount(RelaySettingsPage, { ...relay, teams })
  api.put.mockResolvedValueOnce({ data: { ...relay, teams, oauthEnabled: true } })
  root.querySelector('.q-toggle').click()
  submit()
  await vi.waitFor(() => expect(api.put).toHaveBeenCalledWith('/relay/config', { teams, oauthEnabled: true, webhooksEnabled: false }))
  confirm.mockResolvedValueOnce(false)
  button('Relay trennen').click()
  await vi.waitFor(() => expect(confirm.mock.calls[0][0]).toContain('Lokale Webhooks bleiben erhalten'))
  expect(api.delete).not.toHaveBeenCalled()
})

it('requires separate confirmation to forget an unreachable relay without revoking remote access', async () => {
  await mount(RelaySettingsPage, relay)
  expect(button('Relay nur lokal vergessen')).toBeUndefined()
  api.delete.mockRejectedValueOnce({ response: { data: { error: { code: 'relay.unavailable' } } } })
  button('Relay trennen').click()
  await vi.waitFor(() => expect(button('Relay nur lokal vergessen')).toBeTruthy())
  expect(api.delete).toHaveBeenCalledWith('/relay/pair')
  confirm.mockResolvedValueOnce(false)
  button('Relay nur lokal vergessen').click()
  await vi.waitFor(() => expect(confirm.mock.calls[1][0]).toContain('Endpunkte auf dem Relay bestehen'))
  expect(api.delete).toHaveBeenCalledOnce()
  api.delete.mockResolvedValueOnce({ data: { ...relay, paired: false } })
  button('Relay nur lokal vergessen').click()
  await vi.waitFor(() => expect(button('Relay koppeln')).toBeTruthy())
  expect(api.delete).toHaveBeenLastCalledWith('/relay/pair?localOnly=true')
})

it('confirms queue deletion and Teams setup before saving only the Microsoft credentials', async () => {
  await mount(RelaySettingsPage, { ...relay, webhooksEnabled: true })
  const [, webhooks, teamsToggle] = root.querySelectorAll('.q-toggle')
  webhooks.click()
  teamsToggle.click()
  await vi.waitFor(() => expect(root.querySelectorAll('input[type=password]')).toHaveLength(1))
  const teams = { appId: '00000000-0000-4000-8000-000000000001', tenantId: '00000000-0000-4000-8000-000000000002', clientSecret: 'example' }
  const fields = root.querySelectorAll('input[type=text], input[type=password]')
  Object.values(teams).forEach((value, i) => input(fields[i], value))
  confirm.mockResolvedValueOnce(false)
  submit()
  await vi.waitFor(() => expect(confirm.mock.calls[0][0]).toMatch(/Webhook-Ereignisse.*Teams-Kopplungen/))
  expect(api.put).not.toHaveBeenCalled()
  api.put.mockResolvedValueOnce({ data: { ...relay, teams: { appId: teams.appId, tenantId: teams.tenantId } } })
  submit()
  await vi.waitFor(() => expect(api.put).toHaveBeenCalledWith('/relay/config', { teams, oauthEnabled: false, webhooksEnabled: false }))
})

it('validates string filters separately from test objects and shows the generated key only once', async () => {
  await mount(AutomationWebhookDialog, { hook: null, history: [] }, { automationId: 'automation' })
  const filter = document.querySelector('form textarea')
  input(filter, '{"event":true}')
  submit()
  await vi.waitFor(() => expect(document.body.textContent).toContain('Nur ein JSON-Objekt'))
  expect(api.put).not.toHaveBeenCalled()
  input(filter, JSON.stringify(options.match))
  api.put.mockResolvedValueOnce({ data: { hook, history: [], secret: 'example' } })
  submit()
  await vi.waitFor(() => expect(button('Schlüssel gesichert')).toBeTruthy())
  expect(api.put).toHaveBeenCalledWith(endpoint, options)
  expect([...document.querySelectorAll('.q-dialog textarea')].map(field => field.value)).toEqual([hook.url, 'example'])
  button('Schlüssel gesichert').click()
  await vi.waitFor(() => expect(button('Filter testen')).toBeTruthy())
  expect([...document.querySelectorAll('.q-dialog textarea')].some(field => field.value === 'example')).toBe(false)
  const testInput = document.querySelector('textarea[aria-label="Testdaten (JSON-Objekt)"]')
  input(testInput, '[]')
  await vi.waitFor(() => expect(button('Filter testen').disabled).toBe(true))
  const payload = { event: 'other', nested: { ids: [1, 2] } }
  input(testInput, JSON.stringify(payload))
  await vi.waitFor(() => expect(button('Filter testen').disabled).toBe(false))
  api.post.mockResolvedValueOnce({ data: { hook, history: [], test: { matched: false } } })
  button('Filter testen').click()
  expect(api.post).toHaveBeenCalledWith(endpoint + '/test', { payload })
  await vi.waitFor(() => expect(app.config.globalProperties.$q.notify).toHaveBeenCalledWith(expect.objectContaining({ message: expect.stringContaining('Filter passt nicht') })))
})

it('replaces the displayed webhook URL on confirmed rotation', async () => {
  await mount(AutomationWebhookDialog, { hook, history: [] }, { automationId: 'automation' })
  const url = 'https://example.org/api/webhooks/next'
  api.put.mockResolvedValueOnce({ data: { hook: { ...hook, url }, history: [], secret: 'rotated' } })
  button('Schlüssel erneuern').click()
  await vi.waitFor(() => expect(document.querySelector('.q-dialog textarea').value).toBe(url))
  expect(confirm).toHaveBeenCalledOnce()
  expect(api.put).toHaveBeenCalledWith(endpoint, { ...options, rotate: true })
})
