// @vitest-environment jsdom
import { createApp, h, nextTick } from 'vue'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { afterEach, expect, it, vi } from 'vitest'
import {
  Quasar, QAvatar, QBadge, QBanner, QBtn, QCard, QCardActions, QCardSection, QCheckbox,
  QChip, QDialog, QForm, QIcon, QInnerLoading, QInput, QItem, QItemLabel, QLinearProgress,
  QItemSection, QList, QSelect, QSeparator, QSpace, QTab, QTabPanel, QTabPanels,
  QTable, QTd, QTabs, QToggle, QTooltip, Ripple, ClosePopup, Dialog, Notify, copyToClipboard
} from 'quasar'

vi.mock('quasar', async () => ({
  ...await import('quasar/dist/quasar.client.js'),
  copyToClipboard: vi.fn().mockResolvedValue(undefined)
}))
vi.mock('src/boot/axios', () => ({ api: { get: vi.fn(), patch: vi.fn(), post: vi.fn(), put: vi.fn() } }))

import ExecutionAgentSettingsPage from '../src/features/computers/ExecutionAgentSettingsPage.vue'
import ComputerSettingsPage from '../src/features/computers/ComputerSettingsPage.vue'
import ComputerAdminPage from '../src/features/computers/ComputerAdminPage.vue'
import AutomaticAgentUpdateNotice from '../src/features/computers/AutomaticAgentUpdateNotice.vue'
import { useExecutionAgentStore } from '../src/stores/execution-agents'
import { notifyError } from 'src/utils/notifications'
import { api } from 'src/boot/axios'

let app, root
afterEach(() => {
  app?.unmount()
  root?.remove()
  document.querySelectorAll('.q-dialog').forEach(dialog => dialog.remove())
  vi.clearAllMocks()
})

function mountPage(component = ExecutionAgentSettingsPage, router) {
  window.scrollTo = vi.fn()
  root = document.createElement('div')
  document.body.append(root)
  const pinia = createPinia()
  app = createApp({ render: () => h(component) })
  app.use(pinia)
  if (router) app.use(router)
  app.use(Quasar, {
    components: {
      QAvatar, QBadge, QBanner, QBtn, QCard, QCardActions, QCardSection, QCheckbox,
      QChip, QDialog, QForm, QIcon, QInnerLoading, QInput, QItem, QItemLabel, QLinearProgress,
      QItemSection, QList, QSelect, QSeparator, QSpace, QTab, QTabPanel, QTabPanels,
      QTable, QTd, QTabs, QToggle, QTooltip
    },
    directives: { Ripple, ClosePopup },
    plugins: { Dialog, Notify }
  })
  app.mount(root)
  return pinia
}

it('links the automatic update notice directly to the existing device manager', async () => {
  api.get.mockResolvedValue({ data: { items: [] } })
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/settings/execution-agents', name: 'settings-execution-agents', component: ComputerSettingsPage }
  ] })
  await router.push({ name: 'settings-execution-agents' })
  const store = useExecutionAgentStore(mountPage(() => [h(AutomaticAgentUpdateNotice), h(RouterView)], router))
  store.items = [{ id: 'one', maintenance: {
    automatic: true, jobId: 'update', status: 'running', startedAt: new Date().toISOString()
  } }]
  await nextTick()
  expect(root.querySelector('input[type="number"]')).not.toBeNull()
  root.querySelector('.app-notice a').click()
  await vi.waitFor(() => expect(root.textContent).toContain('Computer hinzufügen'))
})

it.each([
  [{ loading: true, loaded: false, loadFailed: false }, 'Computer werden geladen …'],
  [{ loading: false, loaded: false, loadFailed: true }, 'Die Computer konnten nicht geladen werden.'],
  [{ loading: false, loaded: true, loadFailed: false }, 'Noch kein Computer eingerichtet']
])('shows only the matching inventory state for %j', async (state, expected) => {
  api.get.mockResolvedValue({ data: { items: [] } })
  const store = useExecutionAgentStore(mountPage())
  await store.fetchAll()
  Object.assign(store, state)
  await nextTick()
  const messages = ['Computer werden geladen …', 'Die Computer konnten nicht geladen werden.', 'Noch kein Computer eingerichtet']
  expect(messages.filter(message => root.textContent.includes(message))).toEqual([expected])
})

it('retains the offline setting and applies only confirmed changes to computer access', async () => {
  const current = { integratedComputerEnabled: true, integratedComputerStatus: 'offline', personalComputersAllowed: true }
  api.get.mockResolvedValue({ data: current })
  api.put.mockImplementation(async (_, values) => ({ data: { ...current, ...values, integratedComputerStatus: 'online' } }))
  mountPage(ComputerAdminPage)
  const toggle = label => root.querySelector(`[aria-label="${label}"]`)
  const dialogButton = label => [...document.querySelectorAll('.q-dialog button')].find(button => button.textContent.trim() === label)
  const integrated = await vi.waitUntil(() => toggle('Integrierten Computer bereitstellen'))
  expect(integrated.getAttribute('aria-checked')).toBe('true')
  expect(integrated.classList.contains('disabled')).toBe(true)
  const action = label => [...root.querySelectorAll('button')].find(button => button.textContent.trim() === label)
  action('Not-Aus auslösen').click()
  await vi.waitFor(() => expect(document.querySelector('.q-dialog')?.textContent).toContain('Not-Aus für eigene Computer auslösen?'))
  dialogButton('Not-Aus auslösen').click()
  await vi.waitUntil(() => !document.querySelector('.q-dialog') && !integrated.classList.contains('disabled'))
  integrated.click()
  await vi.waitFor(() => expect(document.querySelector('.q-dialog')?.textContent).toContain('Prozesse'))
  dialogButton('Abbrechen').click()
  await vi.waitUntil(() => !document.querySelector('.q-dialog'))
  expect(api.put).toHaveBeenCalledExactlyOnceWith('/general-settings', { personalComputersAllowed: false })
  action('Sperre aufheben').click()
  await vi.waitUntil(() => dialogButton('Sperre aufheben'))
  dialogButton('Sperre aufheben').click()
  await vi.waitFor(() => expect(api.put).toHaveBeenLastCalledWith('/general-settings', { personalComputersAllowed: true }))
})

it('saves zero as always on but rejects invalid idle times', async () => {
  api.get.mockResolvedValueOnce({ data: { integratedComputerIdleMinutes: 45 } })
  api.put.mockResolvedValueOnce({ data: { integratedComputerIdleMinutes: 0 } })
  mountPage(ComputerAdminPage)
  const input = await vi.waitUntil(() => root.querySelector('input[type="number"]'))
  expect(input.value).toBe('45')
  for (const value of ['', '-1', '1.5', '10081', '0']) {
    input.value = value
    input.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    root.querySelector('[aria-label="Leerlaufzeit speichern"]').click()
  }
  expect(api.put).toHaveBeenCalledExactlyOnceWith('/general-settings', { integratedComputerIdleMinutes: 0 })
})

it('allows integrated computer preferences without onboarding, maintenance or credential access', async () => {
  const policies = { homeFilesystemPolicy: 'auto', externalFilesystemPolicy: 'deny', homeShellEnabled: true, externalShellEnabled: false }
  const agent = { id: 'managed', alias: 'Linux', integrated: true, pairingState: 'paired', connected: true, ...policies }
  api.get.mockResolvedValue({ data: { items: [agent], personalComputersAllowed: false } })
  api.patch.mockResolvedValue({ data: { ...agent, alias: 'Projekt' } })
  api.put.mockResolvedValue({ data: { defaultExecutionAgentId: agent.id } })
  mountPage()
  await vi.waitFor(() => expect(root.textContent).toContain('Linux (Integriert)'))
  expect(root.querySelector('header button').disabled).toBe(true)
  expect(root.querySelector('[aria-label$=" entfernen"]')).toBeNull()
  root.querySelector('[aria-label$=" verwalten"]').click()
  const settings = await vi.waitUntil(() => [...document.querySelectorAll('.q-tab')].find(tab => tab.textContent === 'Einstellungen'))
  settings.click()
  const alias = await vi.waitUntil(() => document.querySelector('input[aria-label="Alias (optional)"]'))
  expect(document.querySelector('.q-dialog').textContent).not.toMatch(/sudo-Passwort|Automatische Agent-Updates|Kopplungstoken/)
  expect(api.get).toHaveBeenCalledExactlyOnceWith('/execution-agents')
  alias.value = 'Projekt'
  alias.dispatchEvent(new Event('input', { bubbles: true }))
  document.querySelector('.q-dialog .q-checkbox').click()
  document.querySelector('.q-dialog button[type="submit"]').click()
  await vi.waitFor(() => expect(api.put).toHaveBeenCalledWith('/execution-agents/default', { defaultExecutionAgentId: agent.id }))
  expect(api.patch).toHaveBeenCalledWith('/execution-agents/managed', { alias: 'Projekt', ...policies })
  await vi.waitUntil(() => !document.querySelector('.q-dialog'))
})

it('requires the exact typed phrase and keeps an accepted integrated reset pending until refreshed', async () => {
  const agent = { id: 'managed', integrated: true, connected: true, revision: 5, resetPending: false }
  api.get.mockResolvedValue({ data: { items: [agent], personalComputersAllowed: false } })
  api.post.mockResolvedValueOnce({ status: 202, data: { ...agent, revision: 6, resetPending: true } })
  const store = useExecutionAgentStore(mountPage())
  const button = label => [...document.querySelectorAll('.q-dialog button')].find(el => el.textContent.endsWith(label))
  const manage = await vi.waitUntil(() => root.querySelector('[aria-label$=" verwalten"]'))
  manage.click()
  const actions = await vi.waitUntil(() => [...document.querySelectorAll('.q-tab')].find(tab => tab.textContent === 'Aktionen'))
  expect(button('Computer zurücksetzen')).toBeUndefined()
  actions.click()
  const reset = await vi.waitUntil(() => button('Computer zurücksetzen'))
  expect(document.querySelector('.q-dialog').textContent).not.toMatch(/Kopplungstoken|entkoppeln|entfernen|aktualisieren|deinstallieren/)
  reset.click()
  const input = await vi.waitUntil(() => document.querySelector('input[aria-label="Bestätigung"]'))
  expect(input.value).toBe('')
  const submit = button('Zurücksetzen')
  for (const value of ['zurücksetzen', 'ZURÜCKSETZEN ', 'ZURÜCKSETZEN']) {
    input.value = value
    input.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    expect(submit.disabled).toBe(value !== 'ZURÜCKSETZEN')
    submit.click()
  }
  await vi.waitFor(() => expect(root.querySelector('.q-badge').textContent).toBe('Zurücksetzen ausstehend'))
  expect(api.post).toHaveBeenCalledExactlyOnceWith('/execution-agents/managed/reset', { confirmation: 'ZURÜCKSETZEN', revision: 5 })
  expect(button('Computer zurücksetzen')).toBeUndefined()
  api.get.mockResolvedValueOnce({ data: { items: [{ ...agent, revision: 7 }] } })
  await store.fetchAll()
  expect(button('Computer zurücksetzen')).toBeDefined()
})

it('shares settings with creation, preserves tab drafts and copies the selected platform command', async () => {
  const agent = {
    id: 'computer-1', alias: 'Notebook', connected: true, pairingState: 'paired',
    agentVersion: '2026-10-07-bbbbbbbb', operations: ['maintenance.update', 'maintenance.update.interrupt'],
    homeDirectory: '/home/user', autoUpdateEnabled: null, sudoCredentialId: null
  }
  const payload = {
    items: [agent], backendVersion: '2026-10-09-cccccccc', autoUpdateDefault: true,
    installationTarget: { version: '2026-10-08-aaaaaaaa', revision: 'a'.repeat(40) }
  }
  api.get.mockImplementation(async url => ({ data: url === '/personal-variables'
    ? [{ id: 'sudo-secret', name: 'Computer-Passwort', secret: true }, { id: 'plain', name: 'Normale Variable', secret: false }]
    : url.endsWith('pairing-policy')
    ? { defaultDurationSeconds: 1800, maximumDurationSeconds: 86400 } : payload }))
  const pinia = mountPage()
  const click = label => [...document.querySelectorAll('button, .q-item--clickable, .q-tab, .q-chip--clickable')]
    .find(element => element.textContent.includes(label) || element.getAttribute('aria-label')?.includes(label)).click()
  await vi.waitFor(() => expect(root.textContent).toContain('Notebook'))
  expect(root.querySelector('table thead').textContent).toContain('Agent-Version')
  expect(root.textContent).not.toContain('MatoLoop einrichten')
  click('Notebook verwalten')
  await vi.waitFor(() => expect(document.querySelector('.q-tab--active').textContent).toBe('Übersicht'))
  expect(document.querySelector('.q-dialog').textContent).toContain('/home/user')
  click('Einstellungen')
  await vi.waitFor(() => expect(document.querySelector('input[aria-label="Alias (optional)"]').value).toBe('Notebook'))
  expect(document.querySelector('.q-tab--active').textContent).toBe('Einstellungen')
  expect(document.querySelector('.q-dialog').textContent).toContain('Instanzstandard (aktuell an)')
  document.querySelector('[aria-label="sudo-Passwort"]').click()
  await vi.waitFor(() => expect(document.querySelector('.q-menu')?.textContent).toContain('Computer-Passwort'))
  expect(document.querySelector('.q-menu').textContent).not.toContain('Normale Variable')
  ;[...document.querySelectorAll('.q-menu .q-item__label')].find(item => item.textContent === 'Computer-Passwort').click()
  await vi.waitFor(() => expect(document.querySelector('.q-menu')).toBeNull())
  document.querySelector('[aria-label="Automatische Agent-Updates"]').click()
  await vi.waitFor(() => expect(document.querySelector('.q-menu')).not.toBeNull())
  const offOption = [...document.querySelectorAll('.q-menu .q-item__label')].find(item => item.textContent === 'Aus')
  offOption.click()
  const alias = document.querySelector('input[aria-label="Alias (optional)"]')
  alias.value = 'Notebook bearbeitet'
  alias.dispatchEvent(new Event('input', { bubbles: true }))
  click('Aktionen')
  await vi.waitFor(() => expect(document.querySelector('.q-dialog').textContent).toContain('Agent aktualisieren'))
  expect(document.querySelector('.q-dialog').textContent).not.toContain('Computer zurücksetzen')
  expect(document.querySelector('.q-dialog').textContent).not.toContain('Agent deinstallieren')
  click('Agent aktualisieren')
  await vi.waitFor(() => expect(document.body.textContent).toContain('auch aus anderen Chats'))
  ;[...document.querySelectorAll('.q-dialog button')].find(button => button.textContent.trim() === 'Abbrechen').click()
  await vi.waitFor(() => expect(document.querySelectorAll('.q-dialog')).toHaveLength(1))
  expect(api.post).not.toHaveBeenCalled()
  api.get.mockResolvedValueOnce({ data: { items: [{
    id: agent.id, connected: true, updateRequired: true, operations: ['maintenance.start', 'maintenance.update.interrupt']
  }] } })
  await useExecutionAgentStore(pinia).fetchStatus()
  expect(root.querySelector('.q-badge').textContent).toBe('Update erforderlich')
  expect(document.querySelector('.q-dialog').textContent).not.toContain('Agent deinstallieren')
  api.post.mockResolvedValue({ data: { maintenance: null } })
  click('Agent aktualisieren')
  await vi.waitFor(() => expect(document.body.textContent).toContain('auch aus anderen Chats'))
  ;[...document.querySelectorAll('.q-dialog button')].find(button => button.textContent.trim() === 'Aktualisieren').click()
  await vi.waitFor(() => expect(api.post).toHaveBeenCalledWith('/execution-agents/computer-1/maintenance', { action: 'update' }, { suppressErrorToast: true }))
  await vi.waitFor(() => expect(document.querySelectorAll('.q-dialog')).toHaveLength(1))

  payload.items = [{ ...agent, alias: 'Notebook aktualisiert', agentVersion: payload.installationTarget.version }]
  await useExecutionAgentStore(pinia).fetchAll()
  click('Übersicht')
  await vi.waitFor(() => expect(document.querySelector('.q-dialog').textContent).toContain('Versionen stimmen überein'))
  expect(document.querySelector('.q-dialog').textContent).toContain('Notebook aktualisiert')
  click('Einstellungen')
  await vi.waitFor(() => expect(document.querySelector('input[aria-label="Alias (optional)"]').value).toBe('Notebook bearbeitet'))
  expect(document.querySelectorAll('.q-dialog')).toHaveLength(1)
  api.patch.mockResolvedValue({ data: { ...payload.items[0], alias: 'Notebook bearbeitet', sudoCredentialId: 'sudo-secret' } })
  click('Änderungen speichern')
  await vi.waitFor(() => expect(api.patch).toHaveBeenCalledWith('/execution-agents/computer-1', expect.objectContaining({ alias: 'Notebook bearbeitet', autoUpdateEnabled: false, sudoCredentialId: 'sudo-secret' })))
  await vi.waitFor(() => expect(document.querySelector('.q-dialog')).toBeNull())
  click('Notebook bearbeitet verwalten')
  await vi.waitFor(() => expect(document.querySelector('.q-tab--active').textContent).toBe('Übersicht'))
  click('Einstellungen')
  await vi.waitFor(() => expect(document.querySelector('.q-tab--active').textContent).toBe('Einstellungen'))
  document.querySelector('[aria-label="sudo-Passwort"]').click()
  await vi.waitFor(() => expect(document.querySelector('.q-menu')?.textContent).toContain('Kein Secret zugeordnet'))
  ;[...document.querySelectorAll('.q-menu .q-item__label')].find(item => item.textContent === 'Kein Secret zugeordnet').click()
  api.patch.mockResolvedValue({ data: { ...payload.items[0], sudoCredentialId: null } })
  click('Änderungen speichern')
  await vi.waitFor(() => expect(api.patch).toHaveBeenLastCalledWith('/execution-agents/computer-1', expect.objectContaining({ sudoCredentialId: null })))
  await vi.waitFor(() => expect(document.querySelector('.q-dialog')).toBeNull())
  click('Computer hinzufügen')
  await vi.waitFor(() => expect(document.body.textContent).toContain('Gültigkeitsdauer des Kopplungstokens'))
  expect(document.querySelector('input[aria-label="Alias (optional)"]').value).toBe('')
  expect(document.querySelector('.q-tabs')).toBeNull()
  const command = () => document.querySelector('textarea[aria-label="Installationsbefehl"]').value
  const shellCommand = `curl -fsSL ${window.location.origin}/install.sh | sh`
  expect(command()).toBe(shellCommand)
  document.querySelector('button[aria-label="Installationsbefehl kopieren"]').click()
  await vi.waitFor(() => expect(copyToClipboard).toHaveBeenLastCalledWith(command()))
  const newAlias = document.querySelector('input[aria-label="Alias (optional)"]')
  newAlias.value = 'Neuer Computer'
  newAlias.dispatchEvent(new Event('input', { bubbles: true }))
  click('Windows')
  await vi.waitFor(() => expect(command()).toBe(`irm ${window.location.origin}/install.ps1 | iex`))
  click('Windows')
  expect(document.querySelectorAll('.q-chip[aria-pressed="true"]')).toHaveLength(1)
  expect(command()).not.toBe(shellCommand)
  expect(document.querySelector('input[aria-label="Alias (optional)"]').value).toBe('Neuer Computer')
  document.querySelector('button[aria-label="Installationsbefehl kopieren"]').click()
  await vi.waitFor(() => expect(copyToClipboard).toHaveBeenLastCalledWith(command()))
  click('macOS (Apple Silicon)')
  await vi.waitFor(() => expect(command()).toBe(shellCommand))
  newAlias.value = ''
  newAlias.dispatchEvent(new Event('input', { bubbles: true }))
  const created = { id: '12345678-0000-4000-8000-000000000000', alias: '', displayName: 'Computer 12345678', pairingState: 'pending' }
  api.post.mockResolvedValue({ data: { agent: created, pairingToken: 'new-token', websocketUrl: '/api/execution-agents/connect' } })
  document.querySelector('.q-dialog button[type="submit"]').click()
  await vi.waitFor(() => expect(api.post).toHaveBeenCalledWith('/execution-agents', expect.objectContaining({ alias: '' })))
  await vi.waitFor(() => expect(root.textContent).toContain('Computer 12345678'))
})

it('groups bulk update progress and confirmed results without red interruption toasts for the updating computer', async () => {
  const currentVersion = '2026-10-08-aaaaaaaa'
  const agent = { connected: true, pairingState: 'paired', agentVersion: '2026-10-07-bbbbbbbb', operations: ['maintenance.start', 'maintenance.update.interrupt'] }
  const running = { jobId: 'update-job', action: 'update', status: 'running', startedAt: new Date().toISOString() }
  const items = [
    { ...agent, id: 'desktop', alias: 'Desktop' },
    { ...agent, id: 'laptop', alias: 'Laptop' },
    { ...agent, id: 'managed', alias: 'Linux', integrated: true },
    { ...agent, id: 'current', alias: 'Aktuell', agentVersion: currentVersion },
    { ...agent, id: 'offline', alias: 'Offline', connected: false },
    { ...agent, id: 'unsupported', alias: 'Ohne Updates', operations: [] },
    { ...agent, id: 'busy', alias: 'Wartung', maintenance: running },
    { ...agent, id: 'unknown', alias: 'Unbestätigt', maintenance: { ...running, status: 'unknown' } }
  ]
  api.get.mockImplementation(async url => ({ data: url.endsWith('pairing-policy')
    ? { defaultDurationSeconds: 1800, maximumDurationSeconds: 86400 }
    : { items, backendVersion: agent.agentVersion, installationTarget: null } }))
  const store = useExecutionAgentStore(mountPage())
  await vi.waitFor(() => expect(store.loaded).toBe(true))
  expect(root.querySelector('header').textContent).not.toContain('Agents aktualisieren')
  store.installationTarget = { version: currentVersion, revision: 'a'.repeat(40) }
  const updateButton = () => [...root.querySelectorAll('header button')].find(button => button.textContent.includes('Agents aktualisieren'))
  await vi.waitFor(() => expect(updateButton()?.textContent).toContain('(2)'))
  expect(root.querySelector('header button')).toBe(updateButton())
  updateButton().click()
  await vi.waitFor(() => expect(document.querySelector('.q-dialog')?.textContent).toContain('„Desktop“, „Laptop“'))
  expect(document.querySelector('.q-dialog').textContent).toContain('auch aus anderen Chats')
  const dialogButton = label => [...document.querySelectorAll('.q-dialog button')].find(button => button.textContent.trim() === label)
  dialogButton('Abbrechen').click()
  await vi.waitFor(() => expect(document.querySelector('.q-dialog')).toBeNull())
  expect(api.post).not.toHaveBeenCalled()

  api.post.mockRejectedValueOnce({ response: { data: { error: { code: 'maintenance.failed' } } } })
    .mockRejectedValueOnce({ response: { data: { error: { code: 'process.sudoAuthRequired' } } } })
    .mockResolvedValueOnce({ data: { maintenance: running } })
  updateButton().click()
  await vi.waitFor(() => expect(dialogButton('Aktualisieren')).toBeTruthy())
  dialogButton('Aktualisieren').click()
  await vi.waitFor(() => expect(document.querySelector('input[type="password"]')).not.toBeNull())
  expect(updateButton().disabled).toBe(true)
  expect([root.querySelector('[aria-label="Aktuell verwalten"]').disabled,
    [...root.querySelectorAll('header button')].find(button => button.textContent.includes('Computer hinzufügen')).disabled]).toEqual([false, false])
  const password = document.querySelector('input[type="password"]')
  expect(password.closest('.q-dialog').textContent).toContain('„Laptop“')
  password.value = 'one-time password'
  password.dispatchEvent(new Event('input', { bubbles: true }))
  await vi.waitFor(() => expect(dialogButton('Wartung starten').disabled).toBe(false))
  dialogButton('Wartung starten').click()
  await vi.waitFor(() => expect(store.byId('laptop').maintenance).toEqual(running))
  const notices = () => [...document.querySelectorAll('.q-notification')].map(element => element.textContent)
  await vi.waitFor(() => expect(notices().filter(text => text.includes('2 Agents werden aktualisiert …'))).toHaveLength(1))
  notifyError({ error: { code: 'executionAgent.protocolError' } }, undefined, 'laptop')
  notifyError({ code: 'executionAgent.unavailable', config: { params: { execution_agent_id: 'laptop' } } })
  notifyError({ code: 'executionAgent.unavailable' }, undefined, 'offline')
  notifyError({ code: 'executionAgent.outcomeUnknown', config: { params: { execution_agent_id: 'laptop' } } })
  await nextTick()
  expect(notices().filter(text => /Protokollnachricht|derzeit nicht verfügbar|Fehlgeschlagen: Desktop/.test(text)))
    .toEqual([expect.stringContaining('Der Computer ist derzeit nicht verfügbar.')])
  expect(notices()).toContainEqual(expect.stringContaining('Der Ausgang ist unbekannt.'))

  store.byId('laptop').maintenance = { ...running, status: 'succeeded' }
  await vi.waitFor(() => expect(notices().filter(text => text.includes('Fehlgeschlagen: Desktop')))
    .toEqual([expect.stringContaining('1 Agent aktualisiert')]))
  notifyError({ error: { code: 'executionAgent.protocolError' } }, undefined, 'laptop')
  await vi.waitFor(() => expect(notices().some(text => text.includes('ungültige Protokollnachricht'))).toBe(true))
  expect(api.post.mock.calls.map(([url, body]) => [url, body])).toEqual([
    ['/execution-agents/desktop/maintenance', { action: 'update' }],
    ['/execution-agents/laptop/maintenance', { action: 'update' }],
    ['/execution-agents/laptop/maintenance', { action: 'update', sudoPassword: 'one-time password' }]
  ])
})
