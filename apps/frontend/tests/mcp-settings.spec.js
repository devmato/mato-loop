// @vitest-environment jsdom
import { createApp, h, nextTick } from 'vue'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { Notify, Quasar } from 'quasar'
import { quasarOptions } from './quasar-options'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))
vi.mock('src/boot/axios', () => ({ api: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() } }))
const { confirm } = vi.hoisted(() => ({ confirm: vi.fn() }))
vi.mock('src/composables/confirm', () => ({ useConfirm: () => ({ confirm }) }))

import Dialog from '../src/features/mcp/McpServerDialog.vue'
import Sessions from '../src/features/mcp/McpSessionsDialog.vue'
import Settings from '../src/features/mcp/McpSettingsPage.vue'
import { useMcpServerStore } from '../src/stores/mcp-servers'
import { useAuthStore } from '../src/stores/auth'
import { api } from 'src/boot/axios'
import { absolutePathRule } from '../src/features/mcp/stdio-config'

let app, root, pinia, page
const local = {
  id: 'local-1', name: 'Lokale Tools', transport: 'stdio', scope: 'personal',
  executionAgentId: 'computer-1', executable: '/usr/bin/node', args: ['/opt/mcp/server.js'],
  workingDirectory: '/opt/mcp', environment: { LANG: 'de_DE.UTF-8' },
  environmentSecretNames: ['API_TOKEN'], enabled: true
}
beforeEach(() => {
  vi.resetAllMocks()
  vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
  pinia = createPinia()
  useMcpServerStore(pinia).selectScope('personal')
  api.get.mockImplementation(async (path) => ({ data: path === '/personal-variables'
    ? [{ id: 'variable-1', name: 'SAVED_TOKEN', secret: true }]
    : { items: [{ id: 'computer-1', alias: 'Mein Computer', connected: true }] }
  }))
  api.post.mockResolvedValue({ data: local })
  api.put.mockResolvedValue({ data: local })
})
afterEach(() => { app?.unmount(); root?.remove(); vi.restoreAllMocks() })

async function mount(component, server = null) {
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/', component: Settings },
    { path: '/:serverId/tools', name: 'settings-mcp-tools', component: { render: () => null } }
  ] })
  await router.push('/')
  root = document.createElement('div')
  document.body.append(root)
  app = createApp({ render: () => h(component, { modelValue: true, server, ref: (value) => { page = value?.$?.setupState } }) })
    .use(pinia).use(router).use(Quasar, { ...quasarOptions, plugins: { Notify } })
  app.config.globalProperties.$q.notify = vi.fn()
  app.mount(root)
  await vi.waitUntil(() => document.querySelector(component === Settings ? '.settings-list-item' : '.integration-dialog'))
  await nextTick()
}
function button(label) { return [...document.querySelectorAll('button')].find((item) => item.textContent.includes(label)) }
async function fill(label, value) {
  const field = [...document.querySelectorAll('.q-field')].find((item) => item.querySelector('.q-field__label')?.textContent === label)
  const input = field.querySelector('input, textarea')
  input.value = value
  input.dispatchEvent(new Event('input', { bubbles: true }))
  await nextTick()
}

it('polls only when the external MCP login link is clicked', async () => {
  const authorizationUrl = 'https://idp.example.test/authorize'
  api.post.mockResolvedValueOnce({ data: { id: 'attempt', expiresIn: 300, authorizationUrl } })
  await mount(Dialog, { name: 'Test', endpoint: 'https://example.test/mcp', oauth: {}, enabled: true })
  button('Verbinden').click()
  const link = await vi.waitUntil(() => document.querySelector(`a[href="${authorizationUrl}"][target="_blank"]`))
  const polls = () => api.get.mock.calls.filter(([url]) => url === '/mcp/oauth/attempts/attempt').length
  const before = polls()
  link.click()
  link.click()
  expect([before, polls()]).toEqual([0, 1])
})

it('creates a local server without HTTP fields and rejects non-string arguments', async () => {
  await mount(Dialog)
  page.transport = 'stdio'
  page.localForm.executionAgentId = 'computer-1'
  await nextTick()
  await fill('Name', 'Lokale Tools')
  await fill('Ausführbare Datei', '/usr/bin/node')
  await fill('Arbeitsverzeichnis', '/opt/mcp')
  await fill('Argumente (JSON-Array)', '[123]')
  button('MCP-Server hinzufügen').click()
  await vi.waitUntil(() => document.body.textContent.includes('Gib ein JSON-Array'))
  expect(api.post).not.toHaveBeenCalled()
  await fill('Argumente (JSON-Array)', '["/opt/mcp/server.js", "with spaces"]')
  button('Variable oder Secret verknüpfen').click()
  await nextTick()
  await fill('Variablenname', 'API_TOKEN')
  const field = [...document.querySelectorAll('.q-field')].find((item) => item.querySelector('.q-field__label')?.textContent === 'Variable oder Secret')
  field.querySelector('.q-field__control').click()
  await vi.waitUntil(() => [...document.querySelectorAll('[role="option"]')].some((item) => item.textContent.includes('SAVED_TOKEN')))
  ;[...document.querySelectorAll('[role="option"]')].find((item) => item.textContent.includes('SAVED_TOKEN')).click()
  await nextTick()
  button('MCP-Server hinzufügen').click()
  await vi.waitFor(() => expect(api.post).toHaveBeenCalledWith('/mcp/servers', {
    name: 'Lokale Tools', enabled: true, transport: 'stdio', executionAgentId: 'computer-1',
    executable: '/usr/bin/node', args: ['/opt/mcp/server.js', 'with spaces'], workingDirectory: '/opt/mcp',
    environment: {}, environmentVariableRefs: { API_TOKEN: 'variable-1' }, removeEnvironmentSecrets: []
  }, { params: { scope: 'personal' } }))
})

it('edits a local server without modifying stored secrets', async () => {
  await mount(Dialog, local)
  await fill('Name', 'Umbenannt')
  button('Änderungen speichern').click()
  await vi.waitFor(() => expect(api.put).toHaveBeenCalledWith('/mcp/servers/local-1', {
    name: 'Umbenannt', enabled: true, transport: 'stdio', executionAgentId: 'computer-1',
    executable: '/usr/bin/node', args: ['/opt/mcp/server.js'], workingDirectory: '/opt/mcp',
    environment: { LANG: 'de_DE.UTF-8' }, environmentVariableRefs: {}, removeEnvironmentSecrets: []
  }, { params: { scope: 'personal' } }))
})

it('rejects UNC paths and submits canonical Windows executable and cwd without changing arguments', async () => {
  await mount(Dialog, local)
  await fill('Ausführbare Datei', String.raw`\\computer\share\node.exe`)
  button('Änderungen speichern').click()
  await vi.waitUntil(() => document.body.textContent.includes('UNC-Pfade werden nicht unterstützt'))
  expect(api.put).not.toHaveBeenCalled()
  await fill('Ausführbare Datei', String.raw`c:\Program Files\node.exe`)
  await fill('Arbeitsverzeichnis', 'd:/mcp')
  const args = [String.raw`c:\mcp\server.js`, '--path=unchanged']
  await fill('Argumente (JSON-Array)', JSON.stringify(args))
  button('Änderungen speichern').click()
  await vi.waitFor(() => expect(api.put).toHaveBeenCalledWith('/mcp/servers/local-1', expect.objectContaining({
    executable: 'C:/Program Files/node.exe', workingDirectory: 'D:/mcp', args
  }), { params: { scope: 'personal' } }))
})

it.each(['/work/../mcp', '/work//mcp', 'C:/mcp/', 'C:/NUL.txt', 'C:/bad?', '/work\u0080', '//computer/share'])(
  'rejects noncanonical computer path %s', (path) => { expect(absolutePathRule(path)).not.toBe(true) }
)

it.each(['/', 'C:/', '/opt/mcp', String.raw`c:\mcp`, 'd:/mcp'])(
  'accepts supported absolute computer path %s', (path) => { expect(absolutePathRule(path)).toBe(true) }
)

it('only ends idle processes after confirmation and keeps other rows if the refresh fails', async () => {
  const session = { connectionId: 'local-1', sessionId: 'chat-1', id: 'process-1' }
  const otherSession = { ...session, sessionId: 'chat-2', id: 'process-2', busy: true }
  api.get.mockResolvedValueOnce({ data: { sessions: [{ ...session, busy: true }] } })
    .mockResolvedValueOnce({ data: { sessions: [{ ...session, busy: false }, otherSession] } })
    .mockRejectedValueOnce(new Error('Refresh failed'))
  api.post.mockResolvedValueOnce({ data: { closed: true } })
  confirm.mockResolvedValueOnce(false).mockResolvedValueOnce(true)
  await mount(Sessions, local)
  await vi.waitUntil(() => button('Beenden'))
  expect([...document.querySelectorAll('.integration-dialog .q-item__label--caption')].map((item) => item.textContent)).toEqual(['In Verwendung'])
  expect(button('Beenden').disabled).toBe(true)
  button('Aktualisieren').click()
  await vi.waitUntil(() => button('Beenden') && !button('Beenden').disabled)
  button('Beenden').click()
  await vi.waitFor(() => expect(confirm).toHaveBeenCalledWith(expect.stringContaining('Nicht gespeicherter Zustand geht verloren'), 'MCP-Sitzung beenden', { okLabel: 'Beenden' }))
  expect(api.post).not.toHaveBeenCalled()
  button('Beenden').click()
  await vi.waitFor(() => expect(api.post).toHaveBeenCalledWith('/mcp/servers/local-1/sessions/chat-1/close', { processId: 'process-1' }, { params: { scope: 'personal' } }))
  await vi.waitFor(() => expect([...document.querySelectorAll('.integration-dialog .q-item__label:first-child')].map((item) => item.textContent)).toEqual(['chat-2']))
})

it('allows only scoped deletion after a local server computer was removed', async () => {
  const revoked = { ...local, available: true, deletedComputer: true }
  api.get.mockImplementation(async (url) => ({ data: url === '/mcp/servers/visible' ? { servers: [revoked] } : { items: [] } }))
  let rejectDeletion
  api.delete.mockReturnValue(new Promise((_, reject) => { rejectDeletion = reject }))
  confirm.mockResolvedValue(true)
  await mount(Settings)
  document.querySelector('[aria-label="Aktionen für Lokale Tools"]').click()
  await vi.waitUntil(() => document.querySelector('.q-menu .q-item'))
  const action = (label) => [...document.querySelectorAll('.q-menu .q-item')].find((item) => item.textContent.includes(label))
  const auth = useAuthStore(pinia)
  auth.groupPermissions.personalMcp = false
  await nextTick()
  expect(action('Löschen').getAttribute('aria-disabled')).toBe('true')
  auth.groupPermissions.personalMcp = true
  await nextTick()
  expect({
    hint: root.textContent.includes('Computer entfernt'),
    toggle: root.querySelector('[role="switch"]').getAttribute('aria-disabled'),
    permissions: root.querySelector('[aria-label="Lokale Tools: Tools und Berechtigungen anzeigen"]').getAttribute('aria-disabled'),
    sessions: action('Aktive Sitzungen').getAttribute('aria-disabled'),
    refresh: action('Tools aktualisieren').getAttribute('aria-disabled'),
    edit: action('Bearbeiten').getAttribute('aria-disabled'),
    remove: action('Löschen').getAttribute('aria-disabled')
  }).toEqual({ hint: true, toggle: 'true', permissions: 'true', sessions: 'true', refresh: 'true', edit: 'true', remove: null })
  action('Löschen').click()
  await vi.waitFor(() => expect(api.delete).toHaveBeenCalledWith('/mcp/servers/local-1', { params: { scope: 'personal' } }))
  expect(root.textContent).not.toContain('Lokale Tools')
  rejectDeletion(new Error('Delete failed'))
  await vi.waitFor(() => expect(root.textContent).toContain('Lokale Tools'))
})
