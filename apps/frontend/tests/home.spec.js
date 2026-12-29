// @vitest-environment jsdom
import { createApp, h, nextTick, watch } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { afterEach, expect, it, vi } from 'vitest'
import { Quasar, QBadge, QBanner, QBtn, QCard, QCardActions, QCardSection, QDialog, QForm, QIcon, QInput, QItem, QItemLabel, QItemSection, QLayout, QList, QMenu, QPageContainer, QSeparator, QSkeleton, QSpinnerGrid, QTooltip, ClosePopup, Ripple } from 'quasar'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))
const mocks = vi.hoisted(() => ({ get: vi.fn() }))
vi.mock('src/boot/axios', () => ({ api: { get: mocks.get, post: mocks.get } }))
import HomeContent from '../src/features/home/HomeContent.vue'
import { useSidebarSessions } from '../src/features/chat/useSidebarSessions'
import ComputerChoiceStrip from '../src/features/chat/components/ComputerChoiceStrip.vue'
import { useExecutionAgentStore } from '../src/features/computers/store'
import { useProjectStore } from '../src/features/projects/store'
import { useAutomationStore } from '../src/features/automations/store'
import { useApprovalStore } from '../src/features/approvals/store'
import { useQuestionStore } from '../src/features/questions/store'
import { useInAppNotificationStore } from '../src/stores/in-app-notifications'
import { useUserProfileStore } from '../src/features/personalization/store'
import { useHomeStore } from '../src/features/home/store'
import { useChatStore } from '../src/features/chat/store'
import { useSessionTabsStore } from '../src/features/chat/session-tabs-store'

let app, root
afterEach(() => { app?.unmount(); root?.remove(); vi.resetAllMocks() })

it('shows the initial Home list while a queued refresh is pending', async () => {
  setActivePinia(createPinia())
  let finishInitial, finishRefresh
  mocks.get.mockReturnValueOnce(new Promise((resolve) => { finishInitial = resolve }))
    .mockReturnValueOnce(new Promise((resolve) => { finishRefresh = resolve }))
  const home = useHomeStore()
  const visit = home.beginVisit()
  const refresh = home.load()
  const data = { items: [{ id: 'one', activeRunStatus: 'queued', hasUnreadMessages: false }] }
  const summary = { ...data.items[0], activeRunStatus: 'running' }
  home.applySessionChanges([{ resource: 'sessions', sessionId: 'one', summary }])
  finishInitial({ data })
  try {
    await vi.waitFor(() => expect(home.loaded && home.sessions).toEqual([summary]))
  } finally {
    finishRefresh({ data })
    await Promise.all([visit, refresh])
  }
})

it('reloads after a session is removed during the initial Home request', async () => {
  setActivePinia(createPinia())
  let finishLoad
  mocks.get.mockReturnValueOnce(new Promise((resolve) => { finishLoad = resolve }))
    .mockResolvedValue({ data: { items: [{ id: 'new' }] } })
  const home = useHomeStore()
  home.sessions = [{ id: 'removed' }, { id: 'cached' }]
  const displayed = []
  const stop = watch(() => home.sessions, items => displayed.push(items.map(item => item.id)), { flush: 'sync' })
  const loading = home.beginVisit()
  home.removeSessions({ id: 'removed' })
  finishLoad({ data: { items: [{ id: 'removed' }] } })
  await loading
  stop()
  expect(displayed).toEqual([['cached'], ['new']])
})

it.each([false, true])('keeps positions after recovery=%s until the next Home visit', async (recover) => {
  setActivePinia(createPinia())
  const home = useHomeStore()
  if (recover) {
    mocks.get.mockRejectedValueOnce(new Error('unavailable'))
    await home.beginVisit().catch(() => {})
  }
  mocks.get.mockResolvedValueOnce({ data: { items: [{ id: 'one' }, { id: 'two' }] } })
    .mockResolvedValue({ data: { items: [{ id: 'three' }, { id: 'two' }, { id: 'one', activeRunStatus: 'running' }] } })
  if (recover) await home.load()
  else await home.beginVisit()
  await home.load()
  const duringVisit = home.sessions.map(({ id, activeRunStatus }) => [id, activeRunStatus])
  home.endVisit()
  await home.beginVisit()
  expect({ duringVisit, nextVisit: home.sessions.map(({ id }) => id) }).toEqual({
    duringVisit: [['one', 'running'], ['two', undefined], ['three', undefined]],
    nextVisit: ['three', 'two', 'one']
  })
})

it('shows effective status, keeps cached sessions on failure and offers a retry for an unavailable list', async () => {
  const pinia = createPinia()
  setActivePinia(pinia)
  const projects = [{ id: 'project-1', name: 'Mein Projekt' }]
  const automations = [{ id: 'automation-1', name: 'Bericht', enabled: true, scheduleCount: 1, effectiveState: { enabled: false, nextRunAt: null } }]
  useProjectStore().$patch({ items: projects, loaded: true })
  useAutomationStore().$patch({ items: automations, loaded: true })
  useApprovalStore().$patch({ pending: [{ id: 'approval-1', sessionId: 'session-1' }], loaded: true })
  useQuestionStore().$patch({ loaded: true })
  useInAppNotificationStore().$patch({ loaded: true, unreadCount: 2 })
  const computers = [{ id: 'computer-1', alias: 'Notebook', connected: true, homeDirectory: '/home/user' }, { id: 'computer-2', alias: 'Server', connected: false }]
  useExecutionAgentStore().$patch({ loaded: true, items: computers })
  let sessions = [{ id: 'session-1', title: 'Ein Gespräch fortsetzen', projectId: 'project-1', createdAt: '2026-10-03T12:00:00Z', hasUnreadMessages: true, activeRunStatus: 'waiting_approval' }]
  useHomeStore().$patch({ sessions: [{ id: 'cached', title: 'Veraltete Liste' }], loaded: true })
  let finishSessions
  const pendingSessions = new Promise((resolve) => { finishSessions = resolve })
  mocks.get.mockReturnValueOnce(pendingSessions)
  let finishLatestApprovals
  const latestApprovals = new Promise((resolve) => { finishLatestApprovals = resolve })
  let approvalReads = 0
  let failed = false
  mocks.get.mockImplementation(async (path) => {
    if (path === '/sessions/home' && failed) throw new Error('unavailable')
    if (path === '/approvals/pending') {
      approvalReads++
      return latestApprovals
    }
    return { data: {
      '/sessions/home': { items: sessions }, '/projects': { items: projects },
      '/automations': { items: automations }, '/execution-agents': { items: computers },
      '/approvals/pending': [{ id: 'approval-1' }], '/questions/pending': [],
      '/notifications': { items: [], unreadCount: 2 },
      '/user-profile': { preferredName: { privateOnly: 'Ada', publicOnly: 'A.' }, fullName: { both: 'Ada Lovelace' } }
    }[path] }
  })
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/home', component: HomeContent },
    ...['chat', 'settings-execution-agents', 'settings-automation-create', 'settings-automation-detail'].map((name) => ({ path: `/${name}${name === 'settings-automation-detail' ? '/:automationId' : ''}`, name, component: { render: () => null } }))
  ] })
  await router.push('/home')
  root = document.createElement('div'); document.body.append(root)
  app = createApp({ render: () => h(QLayout, null, () => h(QPageContainer, null, () => h(RouterView))) })
  app.use(pinia).use(router).use(Quasar, { components: { QBadge, QBanner, QBtn, QCard, QCardActions, QCardSection, QDialog, QForm, QIcon, QInput, QItem, QItemLabel, QItemSection, QList, QMenu, QSeparator, QSkeleton, QSpinnerGrid, QTooltip }, directives: { ClosePopup, Ripple } })
  app.provide('sessionActions', useSidebarSessions({ chat: useChatStore(), router, route: router.currentRoute.value, $q: app.config.globalProperties.$q }))
  app.mount(root)

  await nextTick()
  expect(root.querySelector('.home-activity-row').textContent).toContain('Veraltete Liste')
  finishSessions({ data: { items: sessions } })
  await vi.waitFor(() => expect(root.textContent).toContain('Ein Gespräch fortsetzen'))
  expect(root.querySelector('.home-activity-row [role="status"]').getAttribute('aria-label')).toBe('1 offene Anfrage')
  expect(approvalReads).toBe(0)
  const latest = useApprovalStore().fetchPending()
  await vi.waitFor(() => expect(approvalReads).toBe(1))
  expect(root.querySelector('.home-activity-row').textContent).toContain('Ein Gespräch fortsetzen')
  finishLatestApprovals({ data: [] })
  await latest
  await vi.waitFor(() => expect(root.textContent).toContain('Ein Gespräch fortsetzen'))
  expect(root.querySelector('.home-activity-row [role="status"]').getAttribute('aria-label')).toBe('Agent arbeitet')
  expect(root.textContent).not.toContain('Ungelesene Antwort')
  expect(root.querySelector('h1').textContent).toBe('Willkommen zurück, Ada')
  useUserProfileStore().assignProfile({ fullName: { both: 'Ada Lovelace' } })
  await vi.waitFor(() => expect(root.querySelector('h1').textContent).toBe('Willkommen zurück, Ada Lovelace'))
  useUserProfileStore().assignProfile({})
  await vi.waitFor(() => expect(root.querySelector('h1').textContent).toBe('Willkommen zurück'))
  expect(mocks.get).toHaveBeenCalledWith('/sessions/home', { retainedIds: [] }, { suppressErrorToast: true, params: { view: 'status' } })
  expect(root.textContent).not.toContain('Neue Antwort')
  expect(root.querySelector('.home-activity-row [role="status"]').getAttribute('aria-label')).toBe('Agent arbeitet')
  app.config.globalProperties.$q.screen.gt.xs = false
  app.config.globalProperties.$q.screen.lt.sm = true
  await nextTick()
  expect(root.querySelector('#home-sessions').textContent).toBe('Zuletzt aktiv')
  expect(root.querySelector('.home-activity-row').classList.contains('q-item--dense')).toBe(true)
  app.config.globalProperties.$q.screen.gt.xs = true
  app.config.globalProperties.$q.screen.lt.sm = false
  await nextTick()
  expect(root.querySelector('#home-automations')).toBeNull()
  useAutomationStore().items[0].effectiveState = { enabled: true, nextRunAt: '2026-10-04T12:00:00Z' }
  await vi.waitFor(() => expect(root.textContent).toContain('Nächste Automationen'))
  const menus = []
  for (const title of ['Ein Gespräch fortsetzen', 'Bericht']) {
    const button = root.querySelector(`button[aria-label="Aktionen für ${title}"]`)
    for (const type of ['mousedown', 'mouseup', 'click']) button.dispatchEvent(new MouseEvent(type, { bubbles: true, cancelable: true }))
    await vi.waitFor(() => expect(document.querySelector('.q-menu')).not.toBeNull())
    menus.push({ insideLink: Boolean(button.closest('a')), items: [...document.querySelectorAll('.q-menu .q-item__label')].map((item) => item.textContent) })
    button.click()
    await vi.waitFor(() => expect(document.querySelector('.q-menu')).toBeNull())
    for (const type of ['keydown', 'keyup']) button.dispatchEvent(new KeyboardEvent(type, { key: 'Enter', keyCode: 13, bubbles: true, cancelable: true }))
    await vi.waitFor(() => expect(document.querySelector('.q-menu')).not.toBeNull())
    button.click()
    await vi.waitFor(() => expect(document.querySelector('.q-menu')).toBeNull())
  }
  expect({ menus, path: router.currentRoute.value.path }).toEqual({
    menus: [
      { insideLink: false, items: ['Anheften', 'Umbenennen', 'Verschieben', 'Session-Link kopieren', 'Session-ID kopieren', 'Archivieren', 'Löschen'] },
      { insideLink: false, items: ['Automation bearbeiten', 'Automation löschen'] }
    ],
    path: '/home'
  })
  const tabs = useSessionTabsStore()
  tabs.readingPositions['session-1'] = { following: false, anchor: { id: 'older', offsetTop: 0 } }
  root.querySelector('.home-activity-row').click()
  await vi.waitFor(() => expect(router.currentRoute.value.query).toEqual({ session: 'session-1', project: 'project-1' }))
  expect(tabs.readingPositions['session-1']).toBeUndefined()
  const sessionRequests = mocks.get.mock.calls.filter(([path]) => path === '/sessions/home').length
  await router.push('/home')
  await vi.waitFor(() => expect(mocks.get.mock.calls.filter(([path]) => path === '/sessions/home')).toHaveLength(sessionRequests + 1))
  await useHomeStore().loadRequest
  expect(mocks.get.mock.calls.filter(([path]) => path === '/user-profile')).toEqual([
    ['/user-profile', { suppressErrorToast: true }]
  ])
  failed = true
  await useHomeStore().load().catch(() => {})
  expect(root.querySelector('.home-activity-row').textContent).toContain('Ein Gespräch fortsetzen')
  expect(root.querySelector('.q-banner')).toBeNull()
  useHomeStore().$patch({ loaded: false, sessions: [] })
  await vi.waitFor(() => expect(root.textContent).toContain('Sessions konnten nicht geladen werden.'))
  failed = false
  sessions = []
  ;[...root.querySelectorAll('button')].find(button => button.textContent.includes('Erneut versuchen')).click()
  await vi.waitFor(() => expect(root.textContent).toContain('Deine letzten Gespräche erscheinen hier.'))
})

it('selects, switches and clears a computer while keeping offline computers last', async () => {
  const pinia = createPinia()
  setActivePinia(pinia)
  useExecutionAgentStore().$patch({ loaded: true, items: [
    { id: 'offline', alias: 'Server', connected: false },
    { id: 'one', alias: 'Notebook', connected: true, homeDirectory: '/home/user' },
    { id: 'two', alias: 'Desktop', connected: true, homeDirectory: '/work' }
  ] })
  const chat = useChatStore()
  root = document.createElement('div'); document.body.append(root)
  app = createApp({ render: () => h(ComputerChoiceStrip, { session: chat.activeContext, disabled: chat.outboxSaving, onUpdate: chat.updateActive }) })
  app.use(pinia).use(Quasar, { components: { QBtn, QIcon } })
  app.mount(root)
  await nextTick()
  expect([...root.querySelectorAll('button')].map(button => button.textContent)).toEqual([
    'computerNotebook', 'computerDesktop', 'desktop_access_disabledServer'
  ])
  const selections = []
  for (const name of ['Notebook', 'Desktop', 'Desktop']) {
    root.querySelector(`[aria-label^="${name}:"]`).click()
    await nextTick()
    selections.push({
      id: chat.activeContext.preferredExecutionAgentId,
      directory: chat.activeContext.currentDirectory,
      active: root.querySelectorAll('button[aria-pressed="true"]').length
    })
  }
  expect(selections).toEqual([
    { id: 'one', directory: '/home/user', active: 1 },
    { id: 'two', directory: '/work', active: 1 },
    { id: null, directory: null, active: 0 }
  ])
  useExecutionAgentStore().byId('one').updateRequired = true
  await nextTick()
  expect(root.querySelector('[aria-label^="Notebook: Update erforderlich"]').disabled).toBe(true)

  const computer = { id: 'linux', integrated: true, connected: false, powerState: 'sleeping' }
  useExecutionAgentStore().items = [computer]
  await nextTick()
  let finish
  mocks.get.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
  const sleeping = root.querySelector('[aria-label*="Ruhezustand"]')
  expect(sleeping.textContent).not.toContain('Ruhezustand')
  expect(sleeping.querySelector('.text-orange-8')?.textContent).toBe('bedtime')
  sleeping.click()
  expect(chat.sessionSettingsPending).toBe(1)
  chat.drafts.newSession.options = { ...chat.activeContext }
  chat.outboxSaving = true
  await nextTick()
  chat.outboxSaving = false
  await nextTick()
  finish({ data: { ...computer, connected: true, pairingState: 'paired', powerState: 'connected', homeDirectory: '/home/user' } })
  await vi.waitFor(() => expect(chat.activeContext).toMatchObject({ preferredExecutionAgentId: 'linux', currentDirectory: '/home/user' }))
  expect(chat.sessionSettingsPending).toBe(0)
})
