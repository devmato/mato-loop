// @vitest-environment jsdom
import { createApp, h, nextTick, reactive } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { Quasar } from 'quasar'
import { quasarOptions } from './quasar-options'
import { useSessionTabsStore } from '../src/features/chat/session-tabs-store'
import { useSessionTabs } from '../src/features/chat/useSessionTabs'
import { useSidebarSessions } from '../src/features/chat/useSidebarSessions'
import { useUserPreferencesStore } from '../src/features/settings/user-preferences-store'
import { useAutomationStore } from 'stores/automations'
import { useWorkspaceStore } from 'stores/workspace'
import { useChatStore } from '../src/features/chat/store'
import { useProjectStore } from '../src/features/projects/store'
import { useQuestionStore } from '../src/stores/questions'
import SessionTabs from '../src/features/chat/components/SessionTabs.vue'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))
vi.mock('src/boot/axios', () => ({ api: { get: vi.fn(), post: vi.fn(), put: vi.fn() } }))
import { api } from 'src/boot/axios'

let app, root
const a = { id: 'a', title: 'Alpha', projectId: null }
const b = { id: 'b', title: 'Beta', projectId: 'project' }
const originalScrollIntoView = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollIntoView')
beforeEach(() => {
  Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: vi.fn() })
})
afterEach(() => {
  app?.unmount()
  root?.remove()
  if (originalScrollIntoView) Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', originalScrollIntoView)
  else delete HTMLElement.prototype.scrollIntoView
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

async function mount({ restoring = false } = {}) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const chat = useChatStore()
  const tabs = useSessionTabsStore()
  const settings = useUserPreferencesStore()
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', name: 'chat', component: { render: () => null } }] })
  await router.push({ name: 'chat', query: { session: 'a' } })
  chat.current = a
  let navigation
  const route = reactive({ query: { session: 'a' }, fullPath: '/?session=a', meta: { restoreSessionTabs: restoring } })
  root = document.createElement('div')
  document.body.append(root)
  app = createApp({ setup() {
    navigation = useSessionTabs({ chat, route })
    return () => h(SessionTabs, { enabled: navigation.enabled.value, tabs, activeKey: navigation.activeKey.value, onOpen: navigation.openSessionTab })
  } })
  app.use(pinia).use(router).use(Quasar, quasarOptions)
  app.provide('sessionActions', useSidebarSessions({ chat, route, router }))
  app.mount(root)
  return { chat, tabs, settings, router, route, navigation }
}

it('reuses one preview and keeps edited sessions without losing their drafts when a tab closes', async () => {
  const { chat, tabs, settings, router, route } = await mount()
  expect(root.textContent).toBe('')
  settings.sessionTabsEnabled = true
  await nextTick()
  expect(tabs.items.map(tab => [tab.key, tab.preview])).toEqual([['a', true]])
  chat.current = b
  route.query = { session: 'b', project: 'project' }
  await router.push({ name: 'chat', query: route.query })
  await nextTick()
  expect(tabs.items.map(tab => tab.key)).toEqual(['b'])
  chat.setDraft('Keep this draft')
  expect(tabs.items[0].preview).toBe(false)
  chat.current = a
  route.query = { session: 'a' }
  await router.push({ name: 'chat', query: route.query })
  await nextTick()
  root.querySelector('[aria-label="Tab Beta schließen"]').click()
  await nextTick()
  expect([tabs.items.map(tab => tab.key), chat.drafts.sessionMessages.b]).toEqual([['a'], 'Keep this draft'])
})

it('shows only the bound personal chat’s legacy title as Assistent', async () => {
  const { chat, tabs, settings } = await mount()
  chat.current = { ...a, title: 'Chat' }
  settings.sessionTabsEnabled = true
  await nextTick()
  tabs.visit({ ...b, title: 'Chat' }, { keep: true })
  chat.personalChatSessionId = a.id
  await nextTick()
  const labels = () => [...root.querySelectorAll('[role="tab"]')].map(tab => tab.getAttribute('aria-label'))
  const legacy = labels()
  chat.current.title = 'Meine Notizen'
  await nextTick()
  expect([legacy, labels()]).toEqual([['Assistent, Vorschau', 'Chat'], ['Meine Notizen, Vorschau', 'Chat']])
})

it('keeps a preview by double click and avoids duplicates through explicit open', async () => {
  const { tabs, settings, navigation } = await mount()
  settings.sessionTabsEnabled = true
  await nextTick()
  root.querySelector('[role="tab"]').dispatchEvent(new MouseEvent('dblclick', { bubbles: true }))
  await navigation.openKeptSession(a)
  expect(tabs.items.map(tab => [tab.key, tab.preview])).toEqual([['a', false]])
})

it('waits for Enter in the project chooser before opening a kept draft alongside the preview', async () => {
  const { chat, tabs, settings, router, route } = await mount()
  useProjectStore().items = [{ id: b.projectId, name: 'MatoLoop' }]
  settings.sessionTabsEnabled = true
  chat.current = b
  route.query = { session: b.id, project: b.projectId }
  await router.push({ name: 'chat', query: route.query })
  router.afterEach(to => {
    route.query = to.query
    route.fullPath = to.fullPath
    chat.current = null
  })
  root.querySelector('.session-tabs__actions button').click()
  await vi.waitFor(() => expect(document.activeElement.getAttribute('aria-label')).toBe('Projekt suchen'))
  expect(tabs.items.map(tab => tab.key)).toEqual(['b'])
  document.activeElement.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
  await vi.waitFor(() => expect(tabs.items.map(tab => [tab.key, tab.preview])).toEqual([['b', true], ['draft:project', false]]))
})

it('orders closed projects by last use, filters by badge and resets selection after Escape', async () => {
  const { tabs, settings, router } = await mount()
  useProjectStore().items = [
    { id: 'beta', name: 'Beta' }, { id: 'alpha', name: 'Alpha', iconInitials: 'XZ' },
    { id: 'project', name: 'MatoLoop' }, { id: 'z', name: 'Zulu' }
  ]
  settings.sessionTabsEnabled = true
  await nextTick()
  tabs.visit(b, { keep: true })
  tabs.close(b.id)
  tabs.visit({ id: 'c', projectId: 'z' }, { keep: true })
  tabs.close('c')
  const plus = root.querySelector('.session-tabs__actions button')
  const selected = () => document.querySelector('[role="option"][aria-selected="true"]')?.textContent
  const press = key => document.activeElement.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true }))
  const search = async text => {
    document.activeElement.value = text
    document.activeElement.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
  }
  plus.click()
  await vi.waitFor(() => expect(document.activeElement.tagName).toBe('INPUT'))
  expect([...document.querySelectorAll('[role="option"]')].map(item => item.getAttribute('aria-label')))
    .toEqual(['Ohne Projekt', 'Zulu', 'MatoLoop', 'Alpha', 'Beta'])
  await search('ml')
  expect(selected()).toContain('MatoLoop')
  await search('xz')
  expect(selected()).toContain('Alpha')
  await search('missing')
  press('Enter')
  expect(document.body.textContent).toContain('Kein Projekt gefunden')
  press('Escape')
  await vi.waitFor(() => expect(document.activeElement).toBe(plus))
  plus.click()
  await vi.waitFor(() => expect(document.activeElement.tagName).toBe('INPUT'))
  await vi.waitFor(() => expect(selected()).toBe('Ohne Projekt'))
  press('ArrowDown')
  await nextTick()
  press('Enter')
  await vi.waitFor(() => expect(router.currentRoute.value.query).toEqual({ new: '1', project: 'z' }))
})

it('retains the active tab when navigation is cancelled', async () => {
  const { tabs, settings, router } = await mount()
  settings.sessionTabsEnabled = true
  await nextTick()
  router.beforeEach(() => false)
  root.querySelector('[aria-label="Tab Alpha schließen"]').click()
  await vi.waitFor(() => expect(tabs.items.map(tab => tab.key)).toEqual(['a']))
})

it('copies a project link from a background tab rather than the current route', async () => {
  const { tabs, settings } = await mount()
  const writeText = vi.fn().mockResolvedValue(undefined)
  vi.stubGlobal('navigator', { clipboard: { writeText } })
  app.config.globalProperties.$q.notify = vi.fn()
  settings.sessionTabsEnabled = true
  settings.sessionTabsOrder = 'added'
  tabs.visit(b, { keep: true })
  await nextTick()
  const tab = root.querySelector('[role="tab"][aria-label="Beta"]')
  tab.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true }))
  await vi.waitFor(() => expect(document.querySelector('.q-menu')).not.toBeNull())
  const menu = document.querySelector('.q-menu').textContent
  expect(menu).not.toContain('In neuem Tab öffnen')
  for (const label of ['Anheften', 'Umbenennen', 'Verschieben', 'Archivieren', 'Löschen', 'Geschlossenen Tab wieder öffnen']) {
    expect(menu).toContain(label)
  }
  const item = [...document.querySelectorAll('.q-menu .q-item')].find(el => el.textContent.includes('Session-Link kopieren'))
  item.click()
  expect(writeText).toHaveBeenCalledWith(`${location.origin}/?project=project&session=b`)
})

it('moves focus with plain arrows without swallowing the session reorder shortcut', async () => {
  const { tabs, settings } = await mount()
  settings.sessionTabsEnabled = true
  tabs.visit(b, { keep: true })
  tabs.visit({ id: 'c', title: 'Gamma', projectId: b.projectId }, { keep: true })
  await nextTick()
  const beta = root.querySelector('[role="tab"][aria-label="Beta"]')
  const gamma = root.querySelector('[role="tab"][aria-label="Gamma"]')
  beta.focus()
  beta.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))
  expect(document.activeElement).toBe(gamma)
  gamma.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', altKey: true, bubbles: true }))
  await nextTick()
  expect([...root.querySelectorAll('[role="tab"]')].map(tab => tab.getAttribute('aria-label')))
    .toEqual(['Alpha, Vorschau', 'Gamma', 'Beta'])
})

it('makes room for a newly opened tab by dropping the least recently visited tab, not its draft', async () => {
  const { tabs, chat, settings } = await mount()
  settings.sessionTabsLimit = 2
  chat.setDraft('Keep this draft')
  tabs.visit(a, { keep: true })
  tabs.visit(b, { keep: true })
  tabs.visit(a)
  tabs.visit(b)
  tabs.visit({ id: 'c', title: 'Gamma' }, { keep: true })
  expect(tabs.items.map(tab => tab.key)).toEqual(['b', 'c'])
  expect(chat.drafts.sessionMessages.a).toBe('Keep this draft')
})

it('follows sidebar project order while preserving standalone tabs and order within a project', async () => {
  const setSessionTabs = vi.fn()
  vi.stubGlobal('matoDesktop', { setSessionTabs })
  const { tabs, settings } = await mount()
  const projects = useProjectStore()
  projects.items = [
    { id: 'project', name: 'MatoLoop', createdAt: '2026-01-01T00:00:00Z' },
    { id: 'another', name: 'Alpha-Projekt', createdAt: '2026-01-02T00:00:00Z' }
  ]
  settings.sessionTabsEnabled = true
  tabs.visit(b, { keep: true })
  tabs.visit({ id: 'c', title: 'Zweiter Tab', projectId: 'another' }, { keep: true })
  tabs.visit({ id: 'd', title: 'Erster im Alphabet', projectId: 'another' }, { keep: true })
  await nextTick()
  const labels = () => [...root.querySelectorAll('[role="tab"]')].map(tab => tab.getAttribute('aria-label'))
  const before = labels()
  projects.items.reverse()
  await nextTick()
  expect(setSessionTabs.mock.lastCall[0].map(tab => [tab.label, tab.active])).toEqual([
    ['Alpha', true], ['Zweiter Tab · Alpha-Projekt', false], ['Erster im Alphabet · Alpha-Projekt', false], ['Beta · MatoLoop', false]
  ])
  expect([before, labels()]).toEqual([
    ['Alpha, Vorschau', 'Beta · MatoLoop', 'Zweiter Tab · Alpha-Projekt', 'Erster im Alphabet · Alpha-Projekt'],
    ['Alpha, Vorschau', 'Zweiter Tab · Alpha-Projekt', 'Erster im Alphabet · Alpha-Projekt', 'Beta · MatoLoop']
  ])
  expect([...root.querySelectorAll('.session-tabs__project-badge')].map(icon => icon.style.getPropertyValue('--project-icon-light')))
    .toEqual(['#0e667e', '#0e667e', '#1d4ed8'])
})

it('orders tabs by when they were added, not by manual order or latest use', async () => {
  const { tabs, settings } = await mount()
  settings.sessionTabsEnabled = true
  tabs.visit(b, { keep: true })
  tabs.visit({ id: 'c', title: 'Gamma', projectId: 'project' }, { keep: true })
  tabs.reorder('c', 'b')
  tabs.visit(b)
  settings.sessionTabsOrder = 'added'
  await nextTick()
  const projectTabs = [...root.querySelectorAll('[role="tab"]')].filter(tab => /^(Beta|Gamma)/.test(tab.getAttribute('aria-label')))
  expect(projectTabs.map(tab => [tab.getAttribute('aria-label'), tab.draggable])).toEqual([['Beta', false], ['Gamma', false]])
})

it('limits tabs to ten by default and applies a lower limit only on the next new tab', async () => {
  const { tabs, settings } = await mount()
  for (let index = 0; index < 11; index++) tabs.visit({ id: String(index) }, { keep: true })
  expect(tabs.items.map(tab => tab.key)).toEqual(Array.from({ length: 10 }, (_, index) => String(index + 1)))
  settings.sessionTabsLimit = 2
  tabs.visit({ id: '1' })
  expect(tabs.items).toHaveLength(10)
  tabs.visit({ id: '11' })
  expect(tabs.items.map(tab => tab.key)).toEqual(['1', '11'])
})

it('shows active-run status from summaries instead of session details', async () => {
  const { chat, settings } = await mount()
  chat.current = { ...a, activeRun: { status: 'running' } }
  chat.ensureSessionList().items = [{ ...a, activeRunStatus: 'running' }]
  settings.sessionTabsEnabled = true
  await nextTick()
  expect(root.querySelector('.q-tab--active .activity-indicator__pulse')).not.toBeNull()
  chat.ensureSessionList().items = [a]
  await nextTick()
  expect(root.querySelector('.q-tab--active .session-tabs__status')).toBeNull()
})

it('highlights an open question before the summary loads and until it is answered', async () => {
  const { tabs, settings, chat, route } = await mount()
  useProjectStore().items = [{ id: 'project', name: 'MatoLoop' }]
  const questions = useQuestionStore()
  tabs.visit(b, { keep: true })
  settings.sessionTabsEnabled = true
  await nextTick()
  questions.add({ id: 'question', sessionId: 'b', status: 'pending' })
  await nextTick()
  const highlightedTab = () => root.querySelector('.session-tabs__highlighted [role="tab"][aria-label="Beta · MatoLoop, Offene Rückfrage"]')
  const status = highlightedTab()?.querySelector('.session-tabs__status [role="status"]')
  const beforeSummary = [status?.textContent.trim(), status?.parentElement.previousElementSibling?.textContent.trim()]
  tabs.summaries = { b: { ...b, activeRunStatus: 'waiting_input' } }
  chat.current = b
  route.query = { session: 'b' }
  await nextTick()
  const whileOpen = highlightedTab()?.classList.contains('q-tab--active')
  api.post.mockResolvedValueOnce({})
  await questions.answer('question', {})
  await nextTick()
  expect([beforeSummary, whileOpen, root.querySelector('.session-tabs__highlighted')]).toEqual([['help_outline', 'Beta'], true, null])
})

it('highlights a session tab only while its answer is unread', async () => {
  const { tabs, settings } = await mount()
  settings.sessionTabsEnabled = true
  tabs.visit(b, { keep: true })
  const highlighted = () => [...root.querySelectorAll('.session-tabs__highlighted [role="tab"]')].map(tab => tab.getAttribute('aria-label'))
  tabs.summaries = { b: { ...b, hasUnreadMessages: true } }
  await nextTick()
  const unread = highlighted()
  tabs.summaries = { b }
  await nextTick()
  expect([unread, highlighted()]).toEqual([['Beta, Ungelesene Antwort'], []])
})

it('loads summaries for restored project sessions without loading sidebar scopes', async () => {
  const { tabs } = await mount()
  tabs.$patch({ owner: 'owner', loaded: true, items: [{ key: 'b', sessionId: 'b', title: 'Beta', projectId: 'project', preview: true }] })
  tabs.summaries = { b: { ...b, workspaceContext: { connected: true } } }
  const status = { ...b, readOnly: false, archived: false, activeRunStatus: 'running' }
  api.get.mockResolvedValueOnce({ data: { items: [status] } })
  await tabs.refreshSummaries()
  expect(api.get.mock.lastCall[1].params.get('view')).toBe('status')
  expect(tabs.summaries.b).toEqual({ ...status, workspaceContext: { connected: true } })
})

it('preserves targeted updates while an in-flight refresh loads other tab summaries', async () => {
  const { tabs, chat } = await mount()
  chat.draftOwnerUserId = 'owner'
  tabs.$patch({ owner: 'owner', loaded: true, items: [{ key: 'a', sessionId: 'a' }, { key: 'b', sessionId: 'b' }] })
  chat.cacheSessionWindow({ ...a, messages: [{ id: 'reading', role: 'user' }] })
  let resolve
  api.get.mockReturnValueOnce(new Promise(done => { resolve = done }))
  const refreshing = chat.refreshTabSummaries()
  const newA = { ...a, title: 'Updated Alpha' }
  tabs.summaries = { a: newA }
  const previous = tabs.summaries
  tabs.applySummaryUpdates(['a'], { a: { ...newA } })
  const retainedSummary = tabs.summaries === previous
  resolve({ data: { items: [b] } })
  await refreshing
  expect({ retainedSummary, summaries: tabs.summaries, cached: chat.sessionDetails.map(session => session.id) })
    .toEqual({ retainedSummary: true, summaries: { a: newA, b }, cached: ['a'] })
})

it.each(['targeted', 'full tab'])('evicts a transcript omitted by a %s status response before reopening', async (refresh) => {
  const { tabs, chat } = await mount()
  chat.draftOwnerUserId = 'owner'
  tabs.$patch({ owner: 'owner', loaded: true, items: [{ key: 'b', sessionId: 'b' }] })
  chat.cacheSessionWindow({ ...b, messages: [{ id: 'cached', role: 'user' }] })
  api.get.mockResolvedValueOnce({ data: { items: [] } })
  await (refresh === 'targeted' ? chat.syncSessionSummaries(['b']) : chat.refreshTabSummaries())

  api.get.mockRejectedValueOnce({ response: { status: 404 } })
  const reopening = chat.loadSession('b').catch(() => {})
  expect(chat.current).toBeNull()
  await reopening
})

it('withdraws an active warm transcript when the full tab status request is forbidden', async () => {
  const { tabs, chat } = await mount()
  chat.draftOwnerUserId = 'owner'
  tabs.$patch({ owner: 'owner', loaded: true, items: [{ key: 'a', sessionId: 'a' }] })
  chat.cacheSessionWindow({ ...a, messages: [{ id: 'cached', role: 'user' }] })
  let finishLoad
  api.get.mockImplementationOnce(() => new Promise(resolve => { finishLoad = resolve }))
  const reopening = chat.loadSession('a')
  const denial = { response: { status: 403 } }
  api.get.mockRejectedValueOnce(denial)
  await expect(chat.refreshTabSummaries()).rejects.toBe(denial)
  finishLoad({ data: { ...a, messages: [{ id: 'outdated', role: 'user' }] } })
  await reopening
  expect([chat.current, chat.sessionDetails, chat.loadError]).toEqual([null, [], denial])
})

it('removes project draft tabs before saving the remaining tabs', async () => {
  const { tabs, chat } = await mount()
  tabs.visit({ projectId: 'deleted-project' }, { keep: true })
  tabs.visit(a, { keep: true })
  await chat.removeProjectScope('deleted-project')
  expect(tabs.items.map(tab => tab.key)).toEqual(['a'])
})

it('accepts server-pruned tab references after saving', async () => {
  const { tabs } = await mount()
  tabs.$patch({ owner: 'owner', loaded: true })
  api.put.mockResolvedValueOnce({ data: { sessionTabs: [], controlCenterOpen: false } })
  tabs.visit({ id: 'deleted', title: 'Deleted elsewhere' }, { keep: true })
  await tabs.saving
  expect(tabs.items).toEqual([])
})

it('restores the ordered preview list on another device and persists removal', async () => {
  const { tabs } = await mount()
  let saved = { sessionTabs: [
    { sessionId: 'b', projectId: 'project', title: 'Beta', preview: true },
    { sessionId: 'a', projectId: null, title: 'Alpha', preview: false }
  ], controlCenterOpen: true }
  api.get.mockImplementation(async () => ({ data: JSON.parse(JSON.stringify(saved)) }))
  api.put.mockImplementation(async (_url, patch) => ({ data: (saved = { ...saved, ...patch }) }))
  await tabs.setOwner('owner')
  tabs.close('a')
  await tabs.saving
  const otherDevice = useSessionTabsStore(createPinia())
  await otherDevice.setOwner('owner')
  expect([otherDevice.items.map(tab => [tab.key, tab.preview]), otherDevice.controlCenterOpen])
    .toEqual([[['b', true]], true])
})

it('coalesces workspace invalidations received during a save and applies the newer server state', async () => {
  const { tabs } = await mount()
  tabs.$patch({ owner: 'owner', loaded: true })
  api.get.mockClear().mockResolvedValueOnce({ data: { sessionTabs: [{ sessionId: 'b' }], controlCenterOpen: false } })
  let finishSave
  api.put.mockReturnValueOnce(new Promise(resolve => { finishSave = resolve }))
  const saving = tabs.setControlCenterOpen(true)
  const refreshes = [tabs.refreshWorkspace(), tabs.refreshWorkspace()]
  expect(api.get).not.toHaveBeenCalled()
  finishSave({ data: { sessionTabs: [{ sessionId: 'a' }], controlCenterOpen: true } })
  await Promise.all([saving, ...refreshes])
  expect([api.get.mock.calls.length, tabs.items.map(tab => tab.key), tabs.controlCenterOpen]).toEqual([1, ['b'], false])
})

it('reconciles remote tabs without closing a dirty editor, then applies the close when clean', async () => {
  const { tabs } = await mount()
  const automations = useAutomationStore()
  const workspace = useWorkspaceStore()
  tabs.$patch({ owner: 'owner', loaded: true, controlCenterOpen: true })
  automations.dirty = true
  workspace.editorDirty = true
  api.get.mockResolvedValueOnce({ data: { sessionTabs: [{ sessionId: 'b' }], controlCenterOpen: false } })
  await tabs.refreshWorkspace()
  const whileDirty = [tabs.items.map(tab => tab.key), tabs.controlCenterOpen]
  automations.dirty = false
  tabs.applyDeferredControlCenterClose()
  const whileFileDirty = tabs.controlCenterOpen
  workspace.editorDirty = false
  tabs.applyDeferredControlCenterClose()
  expect([whileDirty, whileFileDirty, tabs.controlCenterOpen]).toEqual([[['b'], true], true, false])
})

it('keeps a remotely closed tab closed when a stale client switches tabs', async () => {
  const first = useSessionTabsStore(createPinia())
  const second = useSessionTabsStore(createPinia())
  let saved = { sessionTabs: [a, b].map(({ id, title, projectId }) => ({ sessionId: id, title, projectId, preview: false })), controlCenterOpen: false }
  api.get.mockImplementation(async () => ({ data: saved }))
  api.put.mockImplementation(async (_url, { sessionTabUsage, ...patch }) => {
    saved = { ...saved, ...patch }
    for (const usage of sessionTabUsage || []) {
      saved.sessionTabs = saved.sessionTabs.map(tab => tab.sessionId === usage.sessionId ? { ...tab, lastUsedAt: usage.lastUsedAt } : tab)
    }
    return { data: saved }
  })
  await first.setOwner('owner')
  await second.setOwner('owner')
  first.close('b')
  await first.saving
  second.visit(a)
  await second.saving
  expect(saved.sessionTabs).toEqual([{ sessionId: a.id, title: a.title, projectId: null, preview: false, addedAt: expect.any(Number), lastUsedAt: expect.any(Number) }])
})

it('reorders without navigating and keeps the moved preview', async () => {
  const { tabs, settings, router } = await mount()
  settings.sessionTabsEnabled = true
  tabs.visit({ ...b, projectId: null }, { keep: true })
  await nextTick()
  const preview = root.querySelector('[aria-label="Alpha, Vorschau"]')
  preview.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', altKey: true, bubbles: true }))
  expect([tabs.items.map(tab => [tab.key, tab.preview]), router.currentRoute.value.query.session])
    .toEqual([[['a', false], ['b', false]], 'a'])
})

it('does not accept a previous account response after the owner changes', async () => {
  const { tabs } = await mount()
  let resolve
  api.get.mockReturnValueOnce(new Promise(done => { resolve = done }))
  const loading = tabs.setOwner('old')
  await tabs.setOwner(null)
  resolve({ data: { sessionTabs: [{ sessionId: 'old-session', preview: false }], controlCenterOpen: true } })
  await loading
  expect([tabs.items, tabs.controlCenterOpen]).toEqual([[], false])
})

it('retains the restored preview when the old route finishes loading later', async () => {
  const { tabs, settings, chat } = await mount({ restoring: true })
  chat.loading = true
  settings.sessionTabsEnabled = true
  api.get.mockResolvedValueOnce({ data: { sessionTabs: [
    { sessionId: 'b', projectId: 'project', title: 'Beta', preview: true }
  ], controlCenterOpen: false } })
  api.put.mockResolvedValue({ data: { sessionTabs: [], controlCenterOpen: false } })
  await tabs.setOwner('owner')
  await nextTick()
  chat.loading = false
  await nextTick()
  expect(tabs.items.map(tab => [tab.key, tab.preview])).toEqual([['b', true], ['a', false]])
  await tabs.saving
})

it('preserves a full restored list until the user opens another session', async () => {
  const { tabs, settings, chat, route } = await mount({ restoring: true })
  chat.loading = true
  settings.sessionTabsEnabled = true
  settings.sessionTabsLimit = 1
  const saved = { sessionTabs: [{ sessionId: 'b', projectId: 'project', title: 'Beta', preview: false }], controlCenterOpen: false }
  api.get.mockResolvedValueOnce({ data: saved })
  api.put.mockImplementation(async (_url, patch) => ({ data: { ...saved, ...patch } }))
  await tabs.setOwner('owner')
  chat.loading = false
  await nextTick()
  chat.setDraft('Editing the restored chat must not evict a tab')
  await nextTick()
  const afterRestore = tabs.items.map(tab => tab.key)
  chat.current = { id: 'c', title: 'Gamma' }
  route.query = { session: 'c' }
  await nextTick()
  await tabs.saving
  expect([afterRestore, tabs.items.map(tab => tab.key)]).toEqual([['b'], ['c']])
})

it('waits for restoration before persisting an explicit visibility change', async () => {
  const { tabs } = await mount()
  let resolve
  api.get.mockReturnValueOnce(new Promise(done => { resolve = done }))
  api.put.mockResolvedValue({ data: { sessionTabs: [], controlCenterOpen: true } })
  const loading = tabs.setOwner('owner')
  const opening = tabs.setControlCenterOpen(true)
  resolve({ data: { sessionTabs: [], controlCenterOpen: false } })
  await Promise.all([loading, opening])
  expect(api.put).toHaveBeenLastCalledWith('/users/me/workspace-state', { controlCenterOpen: true })
})
