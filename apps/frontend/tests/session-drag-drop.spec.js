// @vitest-environment jsdom
import { createApp, h, inject, nextTick, reactive } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import MainLayout from '../src/app/MainLayout.vue'
import * as mobileClient from 'src/mobile/client'
import { useChatStore } from 'src/features/chat/store'
import { useSessionTabsStore } from 'src/features/chat/session-tabs-store'
import { useBrowserStore } from 'stores/browser'
import { useControlCenterStore } from 'stores/control-center'
import { useIntegrationStore } from 'stores/integrations'
import { useAutomationStore } from 'stores/automations'
import { useInAppNotificationStore } from 'stores/in-app-notifications'
import { useHomeStore } from 'src/features/home/store'
import { useUserProfileStore } from 'stores/user-profile'
import { useRoute, useRouter } from 'vue-router'
import { useUserPreferencesStore } from '../src/features/settings/user-preferences-store'

const { chat, confirm, notifications, projects, pending, quasar, routeUpdate, terminal, workspace } = vi.hoisted(() => {
  const sessions = [
    { id: 'standalone', title: 'Standalone', projectId: null },
    { id: 'project-session', title: 'Project session', projectId: 'a' }
  ]
  const sessionLists = Object.fromEntries([null, 'a', 'b'].map((id) => [id ?? 'standalone', {
    loaded: true, items: sessions.filter((session) => session.projectId === id)
  }]))
  return {
    terminal: { syncContext: vi.fn(), release: vi.fn(), close: vi.fn() },
    workspace: {
      hasDirtyEditors: false, sessionId: null,
      fileTabDirty: vi.fn(() => false), discardFileTab: vi.fn()
    },
    confirm: vi.fn(),
    notifications: {
      unreadCount: 0,
      previewIds: new Set(),
      fetchLatest: vi.fn().mockResolvedValue(),
      markPresent: vi.fn().mockResolvedValue(),
      reconcilePush: vi.fn().mockResolvedValue()
    },
    routeUpdate: { callback: null },
    chat: {
      cachedSessions: sessions, sessionLists, removingSessionIds: new Set(),
      pendingSendId: null,
      sessionHasPendingSend(id) { return this.pendingSendId === id },
      sessionList(id) { return this.sessionLists[id ?? 'standalone'] },
      ensureSessionList(id) { return this.sessionLists[id ?? 'standalone'] },
      setSessionScope: vi.fn().mockResolvedValue(),
      fetchDefaults: vi.fn().mockResolvedValue(),
      fetchPersonalChatBinding: vi.fn().mockResolvedValue(),
      loadSession: vi.fn().mockResolvedValue(),
      moveSession: vi.fn(async function (id, projectId) {
        if (this.current?.id === id) this.current = { ...this.current, projectId }
        return { id, projectId }
      }),
      setSessionPinned: vi.fn().mockResolvedValue(),
      findCachedSession: vi.fn((id) => sessions.find((session) => session.id === id)),
      fetchSession: vi.fn(),
      refreshSession: vi.fn().mockResolvedValue(),
      refreshTabSummaries: vi.fn().mockResolvedValue(),
      refreshServerQueue: vi.fn().mockResolvedValue(),
      refreshSessions: vi.fn().mockResolvedValue(),
      reconcileSessionList: vi.fn().mockResolvedValue(),
      invalidateSessionLists: vi.fn().mockResolvedValue(),
      invalidateSessionHistory: vi.fn(),
      setSessionHistorySyncInterrupted: vi.fn(),
      applySessionSummaries: vi.fn().mockResolvedValue(),
      syncSessionSummaries: vi.fn().mockResolvedValue(),
      updateCachedSessions: vi.fn(),
      markSessionRead: vi.fn().mockResolvedValue(),
      flushDraftWrite: vi.fn()
    },
    projects: { loaded: true, items: [{ id: 'a', name: 'Alpha' }, { id: 'b', name: 'Beta' }], get visibleItems() { return this.items }, removingIds: new Set(), iconOrder: new Map(), fetchAll: vi.fn().mockResolvedValue(), refreshSummaries: vi.fn().mockResolvedValue(), applyEventSummaries: vi.fn().mockResolvedValue() },
    pending: { pending: [], forSession: () => [], fetchPending: vi.fn().mockResolvedValue(), fetchGrants: vi.fn().mockResolvedValue() },
    quasar: { dark: { isActive: false }, screen: { lt: { sm: false, md: false, lg: false } }, platform: { is: {} }, notify: vi.fn() }
  }
})
vi.mock('quasar', async () => ({
  ...await import('quasar/dist/quasar.client.js'), useQuasar: () => quasar,
  Notify: { create: quasar.notify },
  QVirtualScroll: {
    props: ['itemsSize', 'itemsFn'],
    render() { return h('div', this.itemsFn(0, this.itemsSize).map((item, index) => this.$slots.default({ item, index }))) }
  }
}))
vi.mock('vue-router', async (importOriginal) => {
  const actual = await importOriginal()
  const { reactive } = await import('vue')
  const route = reactive({ name: 'chat', query: {} })
  const router = { push: vi.fn(async (to) => {
    const next = { name: to.name || route.name, query: to.query || {} }
    if (await routeUpdate.callback?.(next, { name: route.name, query: route.query }) === false) return { type: actual.NavigationFailureType.aborted }
    route.name = next.name
    route.query = next.query
  }) }
  router.replace = router.push
  return {
    ...actual,
    useRoute: () => route,
    useRouter: () => router,
    onBeforeRouteLeave: vi.fn(),
    onBeforeRouteUpdate: (callback) => { routeUpdate.callback = callback }
  }
})
vi.mock('src/features/chat/store', async () => {
  const { reactive } = await import('vue')
  const store = reactive(chat)
  return { useChatStore: () => store }
})
vi.mock('stores/projects', () => ({ useProjectStore: () => projects }))
vi.mock('stores/approvals', () => ({ useApprovalStore: () => pending }))
vi.mock('stores/questions', () => ({ useQuestionStore: () => pending }))
vi.mock('stores/agent-identity', () => ({ useAgentIdentityStore: () => ({ fetchIdentity: vi.fn().mockResolvedValue() }) }))
vi.mock('stores/in-app-notifications', async () => {
  const { reactive } = await import('vue')
  const store = reactive(notifications)
  return { useInAppNotificationStore: () => store }
})
vi.mock('stores/control-center', async () => {
  const { reactive } = await import('vue')
  const store = reactive({
    sessionId: null, ready: true, mobileOpen: false, desktopOpen: false, tabs: [], fileTabs: [], confirmedState: { tabs: [] },
    get open() { return quasar.screen.lt.md ? this.mobileOpen : this.desktopOpen },
    setOpen: vi.fn(async function (open) {
      if (quasar.screen.lt.md) this.mobileOpen = open
      else this.desktopOpen = open
    }),
    openApp: vi.fn(async function () { await this.setOpen(true) }),
    ensureApp: vi.fn().mockResolvedValue(), cancelPendingReveal: vi.fn(),
    removeFileTabs: vi.fn().mockResolvedValue()
  })
  return { useControlCenterStore: () => store }
})
vi.mock('stores/terminal', () => ({ useTerminalStore: () => terminal }))
vi.mock('stores/browser', async () => {
  const { reactive } = await import('vue')
  const store = reactive({ sessionId: null, agentId: null, integrationId: null,
    syncContext: vi.fn(), release: vi.fn(), setDisplayedSession: vi.fn() })
  return { useBrowserStore: () => store }
})
vi.mock('stores/integrations', async () => {
  const { reactive } = await import('vue')
  const store = reactive({ fetchCatalog: vi.fn().mockResolvedValue(), fetchBrowser: vi.fn().mockResolvedValue(), fetchTbsDesk: vi.fn().mockResolvedValue(),
    adapterAvailable: vi.fn(() => true), browser: { instances: [] }, browserLoaded: true, catalogLoaded: true, catalogLoadFailed: false })
  return { useIntegrationStore: () => store }
})
vi.mock('stores/auth', () => ({ useAuthStore: () => ({ username: 'Tester' }) }))
vi.mock('stores/automations', async () => {
  const { reactive } = await import('vue')
  const store = reactive({ items: [], get visibleItems() { return this.items }, pendingRemovals: new Set(), fetchAutomations: vi.fn().mockResolvedValue(), deleteAutomation: vi.fn().mockResolvedValue() })
  return { useAutomationStore: () => store }
})
vi.mock('stores/execution-agents', async (importOriginal) => ({
  ...await importOriginal(),
  useExecutionAgentStore: () => ({ items: [], byId: (id) => id === 'agent-1' ? { connected: true, operations: [] } : null })
}))
vi.mock('stores/workspace', () => ({ useWorkspaceStore: () => workspace }))
vi.mock('stores/search', () => ({ useSearchStore: () => ({ openDialog: vi.fn() }) }))
vi.mock('src/composables/confirm', () => ({ useConfirm: () => ({ confirm }) }))
vi.mock('src/utils/notifications', async (importOriginal) => ({ ...await importOriginal(), notifyError: vi.fn() }))
vi.mock('src/features/auth/AccountDialog.vue', () => ({ default: { render: () => null } }))
vi.mock('src/features/search/SearchDialog.vue', () => ({ default: { render: () => null } }))
vi.mock('src/app/control-center/ControlCenterPanel.vue', () => ({ default: { render: () => null } }))
vi.mock('src/features/computers/ExecutionAgentDirectoryPickerDialog.vue', () => ({ default: { render: () => null } }))

let app, root
beforeEach(async () => {
  vi.clearAllMocks()
  useInAppNotificationStore().unreadCount = 0
  document.head.innerHTML = '<title>MatoLoop</title><link rel="icon" type="image/svg+xml" href="/icons/matoloop.svg">'
  useAutomationStore().items = []
  quasar.dark.isActive = false
  quasar.screen = reactive({ width: 1440, lt: { sm: false, md: false, lg: false } })
  useChatStore().current = null
  useRoute().name = 'chat'
  useRoute().query = {}
  Object.assign(useBrowserStore(), { sessionId: null, agentId: null, integrationId: null })
  Object.assign(useControlCenterStore(), { sessionId: null, ready: true, mobileOpen: false, desktopOpen: false, tabs: [], fileTabs: [], confirmedState: { tabs: [] } })
  useIntegrationStore().browser.instances = []
  Object.assign(useIntegrationStore(), { browserLoaded: true, catalogLoaded: true, catalogLoadFailed: false })
  useIntegrationStore().adapterAvailable.mockReturnValue(true)
  workspace.hasDirtyEditors = false
  workspace.sessionId = null
  workspace.fileTabDirty.mockReturnValue(false)
  vi.useFakeTimers()
  vi.stubGlobal('EventSource', class {
    static instances = []
    constructor(url) {
      this.url = url
      this.listeners = {}
      this.close = vi.fn()
      this.constructor.instances.push(this)
    }
    addEventListener(name, callback) { this.listeners[name] = callback }
    emit(changes, lastEventId = '') { this.listeners.changed({ data: JSON.stringify(changes), lastEventId }) }
  })
  root = document.createElement('div')
  app = createApp(MainLayout)
  app.use(createPinia())
  useHomeStore().loaded = false
  app.config.globalProperties.$q = quasar
  const container = { render() { return h('div', this.$slots.default?.()) } }
  for (const name of ['QLayout', 'QDrawer', 'QToolbar', 'QSpace', 'QSeparator', 'QScrollArea', 'QItem', 'QItemSection', 'QItemLabel', 'QIcon', 'QList', 'QAvatar', 'QBadge', 'QCard', 'QCardSection', 'QCardActions', 'QCheckbox', 'QBanner', 'QPageContainer', 'RouterLink']) {
    app.component(name, container)
  }
  for (const name of ['QTooltip', 'QInput', 'QSkeleton', 'QSpinner', 'QSpinnerDots', 'QSpinnerGrid']) app.component(name, { render: () => null })
  app.component('RouterView', {
    setup() {
      const { maximized } = inject('controlCenterLayout')
      return () => h('button', { onClick: () => { maximized.value = true } }, maximized.value ? 'Maximized' : 'Split')
    }
  })
  app.component('QMenu', {
    props: ['modelValue'], emits: ['update:modelValue'],
    render() {
      return h('span', { class: 'menu-stub' }, [
        h('button', { class: 'menu-stub__show', onClick: () => this.$emit('update:modelValue', true) }),
        h('button', { class: 'menu-stub__hide', onClick: () => this.$emit('update:modelValue', false) }),
        this.modelValue ? this.$slots.default?.() : null
      ])
    }
  })
  app.component('QExpansionItem', {
    props: ['modelValue'], emits: ['update:modelValue', 'show'],
    render() {
      return h('div', [h('button', { onClick: () => {
        this.$emit('update:modelValue', !this.modelValue)
        if (!this.modelValue) this.$emit('show')
      } }, this.$slots.header?.()), this.modelValue ? this.$slots.default?.() : null])
    }
  })
  app.component('QDialog', {
    props: ['modelValue'], render() { return this.modelValue ? h('div', { role: 'dialog' }, this.$slots.default?.()) : null }
  })
  app.component('QSelect', {
    props: ['modelValue', 'options'], render() {
      return h('select', { value: this.modelValue ?? '' }, this.options.map(({ label, value }) => h('option', { value: value ?? '' }, label)))
    }
  })
  app.component('QForm', { render() { return h('form', this.$slots.default?.()) } })
  app.component('QBtn', {
    props: ['label', 'disable'], render() { return h('button', { disabled: this.disable }, [this.label, this.$slots.default?.()]) }
  })
  for (const name of ['ripple', 'close-popup', 'confirm']) app.directive(name, {})
  app.mount(root)
  root.querySelector('.project-list-item > button').click()
  await nextTick()
})
afterEach(() => { app?.unmount(); vi.useRealTimers(); vi.unstubAllGlobals() })

it('restores a space-constrained drawer when the split fits, even below lg', async () => {
  quasar.screen.lt.lg = true
  quasar.screen.width = 1050
  Object.assign(useControlCenterStore(), { desktopOpen: true, splitRatio: 60 })
  await nextTick()
  const collapsed = () => Boolean(root.querySelector('#app-navigation-toggle'))
  const narrow = collapsed()
  quasar.screen.width = 1280
  await nextTick()
  expect([narrow, collapsed()]).toEqual([true, false])
})

it('restores the split for chat destinations, not for tool navigation', async () => {
  const router = useRouter()
  const go = async (query) => {
    await router.push({ name: 'chat', query })
    await nextTick()
  }
  const center = useControlCenterStore()
  await center.setOpen(true)
  await go({ session: 'standalone' })
  const layout = [...root.querySelectorAll('button')].find(button => button.textContent === 'Split')
  layout.click()
  await go({ session: 'standalone', controlCenter: 'automation', automation: 'example' })
  expect(layout.textContent).toBe('Maximized')
  await go({ session: 'standalone', message: 'message' })
  expect(layout.textContent).toBe('Split')
  layout.click()
  await go({ session: 'standalone', controlCenter: 'automation', automation: 'example' })
  expect(layout.textContent).toBe('Maximized')
  await go({ session: 'project-session', project: 'a' })
  expect([layout.textContent, center.open]).toEqual(['Split', true])
  layout.click()
  await go({ new: '1' })
  expect(layout.textContent).toBe('Split')
  layout.click()
  await go({})
  expect(layout.textContent).toBe('Split')
})

it('moves the sessions section before projects in DOM order', async () => {
  useUserPreferencesStore().sessionsPosition = 'aboveProjects'
  await nextTick()
  expect([...root.querySelectorAll('section[aria-labelledby]')].map(section => section.getAttribute('aria-labelledby')))
    .toEqual(['automations-heading', 'sessions-heading', 'projects-heading'])
})

it('changes the folder outline but keeps the project initials when collapsing the project', async () => {
  const header = root.querySelector('[data-project-id="a"] > button')
  const icon = header.querySelector('.project-icon')
  const openPath = icon.querySelector('path').getAttribute('d')
  header.click()
  await nextTick()
  expect([icon.textContent.trim(), icon.querySelector('path').getAttribute('d') === openPath]).toEqual(['AL', false])
})

it('delivers local alerts immediately after focus loss, not while the desktop is active', async () => {
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
  const focus = vi.spyOn(document, 'hasFocus').mockReturnValue(true)
  const bridge = { notify: vi.fn(), setAuthenticated: vi.fn(), onNotificationClick: () => vi.fn() }
  vi.stubGlobal('matoDesktop', bridge)
  const store = useInAppNotificationStore()
  try {
    store.desktopOwner = store.desktopPushOwner = 'owner'
    await nextTick()
    window.dispatchEvent(new Event('focus'))
    const receive = EventSource.instances.at(-1).listeners['desktop-push']
    const send = title => receive({ data: JSON.stringify({ version: 1, notification: { title, notificationId: crypto.randomUUID() } }) })
    send('Vordergrund')
    focus.mockReturnValue(false)
    window.dispatchEvent(new Event('blur'))
    send('Hintergrund')
    expect(bridge.notify.mock.calls.map(([notice]) => notice.title)).toEqual(['Hintergrund'])
  } finally {
    store.desktopOwner = store.desktopPushOwner = null
    visibility.mockRestore()
    focus.mockRestore()
  }
})

it.each([false, true])('shows other chats only on enabled devices and clears previews on opt-out (mobile=%s)', async isMobile => {
  const mobile = vi.spyOn(mobileClient, 'mobile', 'get').mockReturnValue(isMobile)
  const settings = useUserPreferencesStore()
  const notices = document.createElement('div')
  notices.className = 'app-notices'
  document.body.append(notices)
  const focus = vi.spyOn(document, 'hasFocus').mockReturnValue(true)
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
  try {
    expect(EventSource.instances.at(-1).listeners['desktop-push']).toBeUndefined()
    // Scrolling into history must not enable previews for the open chat.
    Object.assign(useChatStore(), { draftOwnerUserId: 'owner', current: { id: 'standalone' }, liveTranscriptSessionId: null })
    useRoute().query = { session: 'standalone' }
    settings.inAppNotificationsEnabled = true
    await nextTick()
    if (isMobile) {
      expect(EventSource.instances.at(-1).listeners['desktop-push']).toBeUndefined()
      settings.inAppNotificationsMobile = true
      await nextTick()
    }
    const source = EventSource.instances.at(-1)
    expect(source.url).toContain('desktopOwner=owner')
    const send = sessionId => source.listeners['desktop-push']({ data: JSON.stringify({ version: 1, notification: {
      title: sessionId, ref: crypto.randomUUID(), ticket: 'fixture', category: 'ML_MESSAGE', target: { type: 'session', sessionId }
    } }) })
    send('standalone')
    send('project-session')
    if (isMobile) visibility.mockReturnValue('hidden')
    else focus.mockReturnValue(false)
    send('background')
    visibility.mockReturnValue('visible')
    focus.mockReturnValue(true)
    await nextTick()
    expect([...notices.querySelectorAll('.notice-link')].map(link => link.textContent)).toEqual(['project-session'])
    useRoute().query = { session: 'project-session' }
    await nextTick()
    expect(notices.querySelector('.notice-link')).toBeNull()
    send('standalone')
    await nextTick()
    settings.inAppNotificationsEnabled = false
    await nextTick()
    send('old-stream')
    expect(notices.querySelector('.notice-link')).toBeNull()
  } finally {
    notices.remove()
    mobile.mockRestore()
    settings.inAppNotificationsEnabled = settings.inAppNotificationsMobile = false
    Object.assign(useChatStore(), { draftOwnerUserId: null, liveTranscriptSessionId: null })
    quasar.notify.mockReset()
    focus.mockRestore()
    visibility.mockRestore()
  }
})

it('badges unread notifications received in the background until read', async () => {
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
  const store = useInAppNotificationStore()
  notifications.fetchLatest.mockImplementationOnce(async () => { store.unreadCount = 3 })
  EventSource.instances[0].emit([{ resource: 'notifications' }])
  await vi.advanceTimersByTimeAsync(50)
  const favicon = document.querySelector('link[rel="icon"]')
  expect([document.title, favicon.getAttribute('href')]).toEqual(['(3) MatoLoop', '/icons/matoloop-unread.svg'])

  store.unreadCount = 0
  await nextTick()
  expect([document.title, favicon.getAttribute('href')]).toEqual(['MatoLoop', '/icons/matoloop.svg'])
  visibility.mockRestore()
})

it('refreshes only changed data through SSE without recurring REST polling', async () => {
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
  const source = EventSource.instances[0]
  pending.fetchPending.mockClear()
  projects.fetchAll.mockClear()
  notifications.fetchLatest.mockClear()
  source.emit([{ resource: 'notifications' }])
  source.emit([{ resource: 'notifications' }])
  await vi.advanceTimersByTimeAsync(30_000)
  expect([notifications.fetchLatest.mock.calls.length, pending.fetchPending.mock.calls.length,
    projects.fetchAll.mock.calls.length]).toEqual([1, 0, 0])
  visibility.mockRestore()
})

it('keeps only the pending session update when the page becomes visible again', async () => {
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
  try {
    EventSource.instances[0].emit([{ resource: 'message_queue', sessionId: 'project-session' }])
    await vi.advanceTimersByTimeAsync(50)
    expect(chat.refreshServerQueue).not.toHaveBeenCalled()
    visibility.mockReturnValue('visible')
    document.dispatchEvent(new Event('visibilitychange'))
    await vi.advanceTimersByTimeAsync(50)
    expect([chat.refreshServerQueue.mock.calls, chat.invalidateSessionLists.mock.calls]).toEqual([[[['project-session']]], []])
  } finally { visibility.mockRestore() }
})

it.each([false, true])('refreshes displayed Home and only invalidates hidden Home (displayed=%s)', async (displayed) => {
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
  const home = useHomeStore()
  home.loaded = true
  home.displayed = displayed
  const load = vi.spyOn(home, 'load').mockResolvedValue()
  const invalidate = vi.spyOn(home, 'invalidate')
  useRoute().query = { session: 'standalone' }
  try {
    EventSource.instances[0].emit([{ resource: 'projects' }])
    await vi.advanceTimersByTimeAsync(550)
    expect([load.mock.calls.length, invalidate.mock.calls.length]).toEqual(displayed ? [1, 0] : [0, 1])
  } finally { load.mockRestore(); invalidate.mockRestore(); visibility.mockRestore() }
})

it.each([
  ['run status', { activeRunStatus: 'running', hasUnreadMessages: true }, 'running', true],
  ['read acknowledgement', { activeRunStatus: null, hasUnreadMessages: false }, null, false],
  ['missing summary', undefined, null, true],
  ['newly relevant', { activeRunStatus: 'waiting_input', hasUnreadMessages: true }, null, true]
])('reconciles Home for %s', async (kind, summary, status, unread) => {
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
  const home = useHomeStore()
  const load = vi.spyOn(home, 'load').mockResolvedValue()
  Object.assign(home, { loaded: true, displayed: true, sessions: [{ id: 'standalone', activeRunStatus: null, hasUnreadMessages: true }] })
  try {
    const sessionId = kind === 'newly relevant' ? 'not-on-home' : 'standalone'
    const change = { resource: kind === 'read acknowledgement' || !summary ? 'session_read' : 'sessions', sessionId }
    if (summary) change.summary = { id: sessionId, ...summary }
    EventSource.instances[0].emit([change])
    await vi.advanceTimersByTimeAsync(550)
    expect([home.sessions[0].activeRunStatus, home.sessions[0].hasUnreadMessages, load.mock.calls.length])
      .toEqual([status, unread, !summary || kind === 'newly relevant' ? 1 : 0])
  } finally {
    load.mockRestore()
    visibility.mockRestore()
  }
})

it.each([
  ['known', { resource: 'sessions', sessionId: 'standalone' }],
  ['new', { resource: 'sessions', sessionId: 'new-session' }],
  ['unscoped', { resource: 'sessions' }],
  ['deleted', { resource: 'all' }],
  ['moved', { resource: 'sessions', sessionId: 'project-session' }],
  ['message', { resource: 'messages', sessionId: 'standalone' }]
])('targets summaries or invalidates lists for a %s session hint', async (kind, change) => {
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
  const summaries = chat.refreshTabSummaries
  summaries.mockClear()
  projects.fetchAll.mockClear()
  try {
    EventSource.instances[0].emit([change])
    await vi.advanceTimersByTimeAsync(100)
    const config = { suppressErrorToast: true }
    expect({
      targeted: chat.syncSessionSummaries.mock.calls,
      invalidated: chat.invalidateSessionLists.mock.calls,
      refreshedLists: chat.refreshSessions.mock.calls,
      tabRefreshes: summaries.mock.calls.length,
      projectRefreshes: projects.fetchAll.mock.calls.length
    }).toEqual({
      targeted: change.sessionId ? [[[change.sessionId], config]] : [],
      invalidated: change.sessionId ? [] : [[config]],
      refreshedLists: [],
      tabRefreshes: change.sessionId ? 0 : 1,
      projectRefreshes: change.sessionId ? 0 : 1
    })
  } finally { visibility.mockRestore() }
})

it('does not refresh the visible transcript for a background message and an unrelated current-session hint', async () => {
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
  const route = useRoute()
  const previous = { name: route.name, query: route.query }
  Object.assign(route, { name: 'chat', query: { session: 'standalone' } })
  try {
    EventSource.instances[0].emit([
      { resource: 'messages', sessionId: 'project-session' },
      { resource: 'message_queue', sessionId: 'standalone' }
    ])
    await vi.advanceTimersByTimeAsync(100)
    expect(chat.refreshSession).not.toHaveBeenCalled()
  } finally {
    Object.assign(route, previous)
    visibility.mockRestore()
  }
})

it('preserves a preview only for confirmed inserts and invalidates before the batched refresh', () => {
  const summary = { id: 'standalone', archived: false, readOnly: false }
  const insert = { resource: 'messages', sessionId: summary.id, insertOnly: true, summary }
  const stream = EventSource.instances[0]
  stream.emit([insert])
  expect(chat.invalidateSessionHistory).not.toHaveBeenCalled()
  stream.emit([{ ...insert, insertOnly: false }, insert])
  stream.emit([{ ...insert, summary: null }])
  stream.emit([{ ...insert, summary: { ...summary, archived: true } }])
  expect(chat.invalidateSessionHistory.mock.calls).toEqual([[summary.id], [summary.id], [summary.id]])
})

it.each([false, true])('handles six background-session updates (status pushed=%s)', async (pushed) => {
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
  const route = useRoute()
  const previous = route.query
  route.query = { session: 'standalone' }
  try {
    const source = EventSource.instances[0]
    const sessions = Array.from({ length: 6 }, (_, index) => `background-${index}`)
    const updates = sessions.map(id => ({ id, activeRunStatus: null, hasUnreadMessages: true }))
    const project = { resource: 'project_summaries', projectId: 'a', ...(pushed && { summary: { id: 'a', hasUnreadMessages: true, sessionCount: 6 } }) }
    for (const summary of updates) {
      source.emit([{ resource: 'sessions', sessionId: summary.id, ...(pushed && { summary: { ...summary, activeRunStatus: 'running' } }) }])
      source.emit([{ resource: 'messages', sessionId: summary.id, ...(pushed && { summary }) }, project])
    }
    expect(chat.invalidateSessionHistory.mock.calls).toEqual(sessions.map(id => [id]))
    await vi.advanceTimersByTimeAsync(100)
    expect({
      sessionUpdates: chat.applySessionSummaries.mock.calls,
      projectUpdates: projects.applyEventSummaries.mock.calls,
      summaryRequests: chat.syncSessionSummaries.mock.calls,
      projectRequests: projects.refreshSummaries.mock.calls,
      transcriptRequests: chat.refreshSession.mock.calls
    }).toEqual(pushed ? {
      sessionUpdates: [[sessions, updates]], projectUpdates: [[[project]]],
      summaryRequests: [], projectRequests: [], transcriptRequests: []
    } : {
      sessionUpdates: [], projectUpdates: [],
      summaryRequests: [[sessions, { suppressErrorToast: true }]],
      projectRequests: [[['a'], { suppressErrorToast: true }]], transcriptRequests: []
    })
  } finally {
    route.query = previous
    visibility.mockRestore()
  }
})

it('updates summaries without reloading the transcript on a read acknowledgement', async () => {
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
  const route = useRoute()
  const previous = route.query
  route.query = { session: 'standalone' }
  try {
    EventSource.instances[0].emit([{ resource: 'session_read', sessionId: 'standalone' }])
    await vi.advanceTimersByTimeAsync(50)
    expect([chat.syncSessionSummaries.mock.calls, chat.refreshSession.mock.calls])
      .toEqual([[[['standalone'], { suppressErrorToast: true }]], []])
  } finally {
    route.query = previous
    visibility.mockRestore()
  }
})

it('coalesces targeted summary updates and retains their IDs when retrying', async () => {
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
  chat.syncSessionSummaries.mockRejectedValueOnce(new Error('offline'))
  try {
    const source = EventSource.instances[0]
    source.emit([{ resource: 'sessions', sessionId: 'standalone' }])
    source.emit([{ resource: 'messages', sessionId: 'standalone' }, { resource: 'sessions', sessionId: 'new-session' }])
    await vi.advanceTimersByTimeAsync(1050)
    expect(chat.syncSessionSummaries.mock.calls).toEqual([
      [['standalone', 'new-session'], { suppressErrorToast: true }],
      [['standalone', 'new-session'], { suppressErrorToast: true }]
    ])
  } finally { visibility.mockRestore() }
})

it('merges only changed tab summaries into the session cache', async () => {
  const tabs = useSessionTabsStore()
  tabs.summaries = { standalone: { id: 'standalone', activeRunStatus: null } }
  await nextTick()
  chat.updateCachedSessions.mockClear()

  const changed = { id: 'project-session', activeRunStatus: 'running' }
  tabs.applySummaryUpdates([changed.id], { [changed.id]: changed })
  await nextTick()

  expect(chat.updateCachedSessions.mock.calls).toEqual([[[changed]]])
})

it('refreshes every affected project summary without reloading the project list', async () => {
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
  projects.fetchAll.mockClear()
  projects.refreshSummaries.mockClear()
  try {
    EventSource.instances[0].emit([
      { resource: 'project_summaries', projectId: 'a' },
      { resource: 'project_summaries', projectId: 'b' }
    ])
    await vi.advanceTimersByTimeAsync(50)
    expect([projects.refreshSummaries.mock.calls, projects.fetchAll.mock.calls]).toEqual([
      [[['a', 'b'], { suppressErrorToast: true }]], []
    ])
  } finally { visibility.mockRestore() }
})

it('resumes the account stream from its cursor when the watchdog replaces it', async () => {
  const source = EventSource.instances[0]
  source.emit([{ resource: 'notifications' }], 'epoch:42')
  await vi.advanceTimersByTimeAsync(45_000)
  expect(EventSource.instances.at(-1).url).toBe('/api/events?cursor=epoch%3A42')
})

it('retries a failed notification reload without polling unrelated resources', async () => {
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
  notifications.fetchLatest.mockRejectedValueOnce(new Error('offline')).mockResolvedValue()
  projects.fetchAll.mockClear()
  pending.fetchPending.mockClear()
  EventSource.instances[0].emit([{ resource: 'notifications' }])
  await vi.advanceTimersByTimeAsync(50)
  await vi.advanceTimersByTimeAsync(31_000)
  expect([notifications.fetchLatest.mock.calls.length, projects.fetchAll.mock.calls.length,
    pending.fetchPending.mock.calls.length]).toEqual([2, 0, 0])
  visibility.mockRestore()
})

it('backs off notification retries despite deferred session hints in a hidden tab', async () => {
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
  try {
    notifications.fetchLatest.mockRejectedValueOnce(new Error('offline')).mockResolvedValue()
    EventSource.instances[0].emit([{ resource: 'sessions', sessionId: 'standalone' }, { resource: 'notifications' }])
    await vi.advanceTimersByTimeAsync(100)
    expect(notifications.fetchLatest).toHaveBeenCalledTimes(1)
  } finally { visibility.mockRestore() }
})

it('retains a session hint before its initial response has populated the current session', async () => {
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
  useRoute().query = { session: 'standalone' }
  EventSource.instances[0].emit([{ resource: 'sessions', sessionId: 'standalone' }])
  await vi.advanceTimersByTimeAsync(50)
  expect(useChatStore().refreshSession).toHaveBeenCalledWith('standalone', { suppressErrorToast: true })
  visibility.mockRestore()
})

it('reconciles an external run hint and reloads on reconnect', async () => {
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
  const refreshWorkspace = vi.spyOn(useSessionTabsStore(), 'refreshWorkspace').mockResolvedValue()
  useChatStore().current = { id: 'standalone', messages: [] }
  useRoute().query = { session: 'standalone' }
  const source = EventSource.instances[0]
  source.emit([{ resource: 'sessions', sessionId: 'standalone' }])
  await vi.advanceTimersByTimeAsync(50)
  source.emit([{ resource: 'workspace' }])
  await vi.advanceTimersByTimeAsync(50)
  expect(useUserProfileStore().stale).toBe(false)
  source.emit([{ resource: 'all' }])
  expect(useUserProfileStore().stale).toBe(true)
  await vi.advanceTimersByTimeAsync(50)
  expect([useChatStore().refreshSession.mock.calls.length, refreshWorkspace.mock.calls.length]).toEqual([2, 2])
  refreshWorkspace.mockRestore()
  visibility.mockRestore()
})

it.each([true, false])('refreshes changed grants only when the session app is visible (%s)', async (open) => {
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
  useChatStore().current = { id: 'standalone', messages: [] }
  await useControlCenterStore().setOpen(open)
  useControlCenterStore().activeContentId = 'session'
  EventSource.instances[0].emit([{ resource: 'permissions', sessionId: 'standalone' }])
  await vi.advanceTimersByTimeAsync(50)
  expect(pending.fetchGrants.mock.calls).toEqual(open ? [[{ suppressErrorToast: true }, 'standalone']] : [])
  visibility.mockRestore()
})

it('opens notifications when the Control Center shows an unread dot and otherwise restores the active app', async () => {
  const store = useInAppNotificationStore()
  const center = useControlCenterStore()
  center.activeContentId = 'session'
  store.unreadCount = 3
  await nextTick()
  const unreadToggle = root.querySelector('#control-center-toggle')
  expect(unreadToggle.querySelector('.app-unread-dot')).not.toBeNull()
  expect(unreadToggle.getAttribute('aria-label')).toBe('Benachrichtigungen im Control Center öffnen, 3 ungelesen')
  unreadToggle.click()
  await nextTick()
  expect(center.openApp).toHaveBeenLastCalledWith('notifications')
  await center.setOpen(false)
  store.unreadCount = 0
  await nextTick()
  const toggle = root.querySelector('#control-center-toggle')
  expect(toggle.querySelector('.app-unread-dot')).toBeNull()
  toggle.click()
  await nextTick()
  expect(center.openApp).toHaveBeenLastCalledWith('session')
  delete center.activeContentId
})

it.each([
  [true, false], [true, true], [false, false], [false, true]
])('restores the panel beside chat but not the fullscreen dialog (phone=%s, dark=%s)', async (phone, dark) => {
  quasar.dark.isActive = dark
  const center = useControlCenterStore()
  await center.setOpen(true)
  await nextTick()
  expect(root.querySelector('#control-center-toggle')).toBeNull()

  quasar.screen.lt.sm = phone
  quasar.screen.lt.md = true
  await nextTick()
  expect(root.querySelector('[role="dialog"]')).toBeNull()
  const toggle = root.querySelector('#control-center-toggle')
  expect(toggle.getAttribute('aria-expanded')).toBe('false')

  toggle.click()
  await nextTick()
  expect(center.openApp).toHaveBeenCalledOnce()
  expect(root.querySelector('[role="dialog"]')).not.toBeNull()
})

it.each([true, false])('acknowledges only a focused visible session (unread=%s)', async (unread) => {
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
  const focus = vi.spyOn(document, 'hasFocus').mockReturnValue(true)
  notifications.markPresent.mockClear()
  useChatStore().current = { id: 'standalone', hasUnreadMessages: unread, messages: [] }
  useChatStore().liveTranscriptSessionId = 'standalone'
  useRoute().query = { session: 'standalone' }

  window.dispatchEvent(new Event('focus'))
  await vi.waitFor(() => expect(notifications.markPresent).toHaveBeenLastCalledWith(expect.objectContaining({ active: true, sessionId: 'standalone' })))
  expect(useChatStore().markSessionRead).toHaveBeenCalledWith(useChatStore().current)

  notifications.markPresent.mockClear()
  await vi.advanceTimersByTimeAsync(5000)
  expect(notifications.markPresent).toHaveBeenCalledWith(expect.objectContaining({ active: true, sessionId: 'standalone' }))

  useChatStore().markSessionRead.mockClear()
  useChatStore().liveTranscriptSessionId = null
  useChatStore().current = { id: 'standalone', hasUnreadMessages: true, messages: [{ id: 'unseen' }] }
  await vi.waitFor(() => expect(notifications.markPresent).toHaveBeenLastCalledWith(expect.objectContaining({ active: true, sessionId: null })))
  expect(useChatStore().markSessionRead).not.toHaveBeenCalled()
  useChatStore().liveTranscriptSessionId = 'standalone'
  await vi.waitFor(() => expect(useChatStore().markSessionRead).toHaveBeenCalledWith(useChatStore().current))

  focus.mockReturnValue(false)
  window.dispatchEvent(new Event('blur'))
  await vi.waitFor(() => expect(notifications.markPresent).toHaveBeenLastCalledWith(expect.objectContaining({
    active: false, sessionId: null, pushSeconds: 295
  })))
  useChatStore().markSessionRead.mockClear()
  useChatStore().current = { ...useChatStore().current, messages: [{ id: 'new' }] }
  await nextTick()
  expect(useChatStore().markSessionRead).not.toHaveBeenCalled()

  focus.mockReturnValue(true)
  visibility.mockReturnValue('hidden')
  window.dispatchEvent(new Event('focus'))
  await vi.waitFor(() => expect(notifications.markPresent).toHaveBeenLastCalledWith(expect.objectContaining({ active: false, sessionId: null })))
  window.dispatchEvent(new Event('pagehide'))
  await vi.waitFor(() => expect(notifications.markPresent).toHaveBeenLastCalledWith(expect.objectContaining({ pushSeconds: 0 }), true))

  focus.mockRestore()
  visibility.mockRestore()
})

it('releases the blurred desktop lease on lock and renews it only after returning', async () => {
  const focus = vi.spyOn(document, 'hasFocus').mockReturnValue(true)
  const suspend = detail => window.dispatchEvent(new CustomEvent('matoloop:presence-suspended', { detail }))
  window.dispatchEvent(new Event('focus'))
  await vi.advanceTimersByTimeAsync(0)
  const { clientId } = notifications.markPresent.mock.lastCall[0]
  focus.mockReturnValue(false)
  window.dispatchEvent(new Event('blur'))
  await vi.advanceTimersByTimeAsync(0)
  notifications.markPresent.mockClear()
  suspend(true)
  focus.mockReturnValue(true)
  await vi.advanceTimersByTimeAsync(5000)
  suspend(false)
  await vi.advanceTimersByTimeAsync(0)
  expect(notifications.markPresent.mock.calls.map(([report]) => report)).toEqual([
    { clientId, sessionId: null, active: false, pushSeconds: 0 },
    { clientId, sessionId: null, active: true, pushSeconds: 300 }
  ])
  focus.mockRestore()
})

it('renews short iOS presence while visible and releases it on visibility change without pagehide', async () => {
  const mobile = vi.spyOn(mobileClient, 'mobile', 'get').mockReturnValue(true)
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
  notifications.markPresent.mockClear()
  await vi.advanceTimersByTimeAsync(10000)
  visibility.mockReturnValue('hidden')
  document.dispatchEvent(new Event('visibilitychange'))
  await vi.advanceTimersByTimeAsync(5000)
  visibility.mockReturnValue('visible')
  document.dispatchEvent(new Event('visibilitychange'))
  await vi.advanceTimersByTimeAsync(0)
  expect(notifications.markPresent.mock.calls.map(([report]) => report.pushSeconds)).toEqual([10, 10, 0, 10])
  visibility.mockRestore()
  mobile.mockRestore()
})

it.each([['Neue Session', null], ['Neue Session in Alpha', 'a']])('opens the blank new-session view from %s', async (label, projectId) => {
  root.querySelector(`[aria-label="${label}"]`).click()
  await vi.waitFor(() => expect(useRoute().query).toEqual({ ...(projectId ? { project: projectId } : {}), new: '1' }))
  expect(chat.loadSession).toHaveBeenCalledWith(null)
})

it('keeps project and session actions visible while their shared menu is open', async () => {
  const projectAction = root.querySelector('[aria-label="Aktionen für Alpha"]')
  projectAction.querySelector('.menu-stub__show').click()
  await nextTick()
  expect(projectAction.closest('.project-list-item').classList.contains('project-list-item--menu-open')).toBe(true)
  projectAction.querySelector('.menu-stub__hide').click()
  await nextTick()
  expect(projectAction.closest('.project-list-item').classList.contains('project-list-item--menu-open')).toBe(false)

  const sessionAction = root.querySelector('[aria-label="Aktionen für Project session"]')
  root.querySelector('button[aria-label="Project session anheften"]').click()
  await nextTick()
  expect(chat.setSessionPinned).toHaveBeenCalledWith('project-session', true)
  expect(useRoute().query).toEqual({})
  sessionAction.querySelector('.menu-stub__show').click()
  await nextTick()
  expect(sessionAction.closest('.session-list-item').classList.contains('session-list-item--menu-open')).toBe(true)
  expect(root.querySelector('.session-actions-menu [aria-label="Project session anheften"]')).toBeNull()
})

it.each([false, true])('opens the automation and respects a declined editor discard when deleting (blocked=%s)', async (blocked) => {
  useChatStore().current = chat.cachedSessions[0]
  useRoute().query = { session: 'standalone' }
  useAutomationStore().items = [{ id: 'automation', executionSessionId: 'standalone', name: 'Bericht', revision: 4, enabled: true }]
  await nextTick()
  const toggle = root.querySelector('[aria-controls="automation-list"]')
  expect(toggle.getAttribute('aria-expanded')).toBe('false')
  toggle.click()
  await nextTick()
  root.querySelector('#automation-list .session-list-item').click()
  await vi.waitFor(() => expect(useControlCenterStore().openApp).toHaveBeenCalledWith('automation'))
  expect(useRoute().query).toEqual({ session: 'standalone', automation: 'automation', controlCenter: 'automation' })
  root.querySelector('[aria-label="Aktionen für Bericht"] .menu-stub__show').click()
  await nextTick()
  confirm.mockResolvedValueOnce(true)
  const removeSelected = vi.fn().mockResolvedValue(blocked)
  useAutomationStore().removeSelectedFromMenu = removeSelected
  const remove = [...root.querySelectorAll('.session-actions-menu [clickable]')].find((item) => item.textContent === 'Automation löschen')
  remove.click()
  await vi.waitFor(() => expect(removeSelected).toHaveBeenCalled())
  useAutomationStore().removeSelectedFromMenu = null
  if (blocked) {
    expect(useAutomationStore().deleteAutomation).not.toHaveBeenCalled()
  } else {
    await vi.waitFor(() => expect(useAutomationStore().deleteAutomation).toHaveBeenCalledWith('automation', 4))
  }
  expect(useRoute().query.session).toBe('standalone')
})

it('shows compact activity times and prioritizes approval over the unread dot', async () => {
  const session = useChatStore().cachedSessions.find((item) => item.id === 'standalone')
  Object.assign(session, { hasUnreadMessages: true, lastUserMessageAt: new Date(Date.now() - 120_000).toISOString(), lastMessageAt: new Date().toISOString() })
  await nextTick()
  const row = source('standalone').closest('.session-list-item')
  expect([row.querySelector('time').textContent, row.querySelector('[role="status"]').getAttribute('aria-label')]).toEqual(['2m', 'Ungelesene Antwort'])
  useChatStore().pendingSendId = 'standalone'
  await nextTick()
  expect(row.querySelector('[role="status"]').getAttribute('aria-label')).toBe('Arbeiten')
  session.activeRunStatus = 'waiting_approval'
  await nextTick()
  expect(row.querySelector('[role="status"]').getAttribute('aria-label')).toBe('Freigabe erforderlich')
  session.pinned = true
  await nextTick()
  expect(source('standalone').closest('.session-list-item').querySelector('time').textContent).toBe('2m')
  root.querySelector('button[aria-label="Standalone nicht mehr anheften"]').click()
  await nextTick()
  expect(chat.setSessionPinned).toHaveBeenCalledWith('standalone', false)
  useChatStore().pendingSendId = null
  Object.assign(session, { pinned: false, hasUnreadMessages: false, lastUserMessageAt: null, lastMessageAt: null, activeRunStatus: null })
})

it('scrolls an overflowing session title clear of the fade and button overlap', () => {
  const row = source('standalone').closest('.session-list-item')
  const title = row.querySelector('.session-list-item__title')
  const text = row.querySelector('.session-list-item__title-text')
  title.style.setProperty('--session-title-fade-width', '12px')
  title.style.setProperty('--session-title-fade-inset', '20px')
  Object.defineProperty(title, 'clientWidth', { value: 120 })
  vi.spyOn(text, 'getBoundingClientRect').mockReturnValue({ width: 260 })

  row.dispatchEvent(new Event('mouseenter'))

  expect(title.style.getPropertyValue('--session-title-scroll-distance')).toBe('-172px')
})

it.each([false, true])('beforeunload only warns about dirty editors (%s), leaving a cancelled exit connected', (dirty) => {
  workspace.hasDirtyEditors = dirty
  const event = new Event('beforeunload', { cancelable: true })
  window.dispatchEvent(event)
  expect(event.defaultPrevented).toBe(dirty)
  expect(terminal.release).not.toHaveBeenCalled()
  expect(terminal.close).not.toHaveBeenCalled()
})

it('evaluates the retained browser agent and tab, not the destination or the current=null load gap', async () => {
  const browser = useBrowserStore()
  const center = useControlCenterStore()
  useIntegrationStore().browser.instances = [{ id: 'browser-1', executionAgentId: 'agent-1', enabled: true }]
  Object.assign(browser, { sessionId: 'session-1', agentId: 'agent-1', integrationId: 'browser-1' })
  useChatStore().current = { id: 'session-2', preferredExecutionAgentId: 'offline-agent' }
  useRoute().query = { session: 'session-2' }
  center.sessionId = 'session-2'
  await nextTick()
  expect(browser.syncContext).toHaveBeenLastCalledWith({ sessionId: 'session-2', agentId: 'offline-agent', connected: true, accessRevoked: false, tabPresent: true })
  useChatStore().current = null
  await nextTick()
  expect(browser.syncContext).toHaveBeenLastCalledWith({ sessionId: undefined, agentId: undefined, connected: true, accessRevoked: false, tabPresent: true })
  useChatStore().current = { id: 'session-1', preferredExecutionAgentId: 'agent-1' }
  useRoute().query = { session: 'session-1' }
  center.sessionId = 'session-1'
  center.ready = false
  await nextTick()
  expect(browser.syncContext).toHaveBeenLastCalledWith({ sessionId: 'session-1', agentId: 'agent-1', connected: true, accessRevoked: false, tabPresent: true })
  center.ready = true
  await nextTick()
  expect(browser.syncContext).toHaveBeenLastCalledWith({ sessionId: 'session-1', agentId: 'agent-1', connected: true, accessRevoked: false, tabPresent: false })
  useIntegrationStore().browser.instances[0].enabled = false
  await nextTick()
  expect(browser.syncContext).toHaveBeenLastCalledWith({ sessionId: 'session-1', agentId: 'agent-1', connected: true, accessRevoked: true, tabPresent: false })
})

it('retains browser ownership through settings cache invalidation and failed catalog refresh, but accepts authoritative revocation', async () => {
  const browser = useBrowserStore()
  const integrations = useIntegrationStore()
  const instance = { id: 'browser-1', executionAgentId: 'agent-1', enabled: true }
  Object.assign(browser, { sessionId: 'session-1', agentId: 'agent-1', integrationId: 'browser-1' })
  integrations.browser.instances = [instance]
  useChatStore().current = { id: 'session-1', preferredExecutionAgentId: 'agent-1' }
  useRoute().query = { session: 'session-1' }
  useRoute().name = 'settings-integrations'
  // selectScope clears cached data before the independent personal browser fetch completes.
  integrations.browser.instances = []
  integrations.browserLoaded = false
  await nextTick()
  expect(browser.syncContext).toHaveBeenLastCalledWith(expect.objectContaining({ accessRevoked: false }))
  integrations.browser.instances = [instance]
  integrations.browserLoaded = true
  integrations.catalogLoadFailed = true
  integrations.adapterAvailable.mockReturnValue(false)
  await nextTick()
  expect(browser.syncContext).toHaveBeenLastCalledWith(expect.objectContaining({ accessRevoked: false }))
  integrations.catalogLoadFailed = false
  integrations.adapterAvailable.mockReturnValue(true)
  useRoute().name = 'chat'
  await nextTick()
  expect(browser.syncContext).toHaveBeenLastCalledWith(expect.objectContaining({ accessRevoked: false }))
  integrations.browser.instances = [{ ...instance, enabled: false }]
  await nextTick()
  expect(browser.syncContext).toHaveBeenLastCalledWith(expect.objectContaining({ accessRevoked: true }))
  integrations.browser.instances = []
  await nextTick()
  expect(browser.syncContext).toHaveBeenLastCalledWith(expect.objectContaining({ accessRevoked: true }))
  integrations.browser.instances = [instance]
  integrations.adapterAvailable.mockReturnValue(false)
  await nextTick()
  expect(browser.syncContext).toHaveBeenLastCalledWith(expect.objectContaining({ accessRevoked: true }))
})

function source(id) {
  const scope = id === 'standalone' ? '#standalone-session-list' : '.project-list-item'
  return root.querySelector(`${scope} .session-list-item__content`)
}
function target(id) {
  return id === null ? root.querySelector('[aria-labelledby="sessions-heading"]')
    : root.querySelectorAll('.project-list-item')[id === 'a' ? 0 : 1]
}
async function drag(element, type, dataTransfer, relatedTarget = null) {
  const event = new Event(type, { bubbles: true, cancelable: true })
  Object.assign(event, { dataTransfer, relatedTarget })
  element.dispatchEvent(event)
  await nextTick()
  return event
}

it.each([
  ['standalone', 'a'], ['project-session', 'b'], ['project-session', null]
])('drops %s onto %s into the move dialog, moving only on confirmation', async (id, destination) => {
  const transfer = { setData: vi.fn() }
  expect(source(id).getAttribute('draggable')).toBe('true')
  await drag(source(id), 'dragstart', transfer)
  expect(transfer.effectAllowed).toBe('move')
  expect(transfer.setData).toHaveBeenCalledWith('application/x-matoloop-session', id)
  expect((await drag(target(destination), 'dragover', transfer)).defaultPrevented).toBe(true)
  expect(transfer.dropEffect).toBe('move')
  expect(target(destination).classList.contains('app-surface-tonal')).toBe(true)
  expect((await drag(target(destination), 'drop', transfer)).defaultPrevented).toBe(true)
  expect(target(destination).classList.contains('app-surface-tonal')).toBe(false)
  const dialog = root.querySelector('[role="dialog"]')
  expect(dialog.textContent).toContain('Session verschieben')
  expect(dialog.querySelector('select').value).toBe(destination ?? '')
  expect(chat.moveSession).not.toHaveBeenCalled()
  dialog.querySelector('form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
  await nextTick()
  expect(chat.moveSession).toHaveBeenCalledExactlyOnceWith(id, destination, { applyProjectDefaults: !!destination })
})

it('keeps a move dialog active after closing the mobile drawer', async () => {
  quasar.screen.lt.md = true
  const transfer = { setData: vi.fn() }
  await drag(source('standalone'), 'dragstart', transfer)
  await drag(target('a'), 'drop', transfer)
  root.querySelector('[aria-label="Navigation schließen"]').click()
  await nextTick()

  expect(root.querySelector('#app-navigation-toggle')).not.toBeNull()
  const dialog = root.querySelector('[role="dialog"]')
  expect(dialog.textContent).toContain('Session verschieben')
  dialog.querySelector('form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
  await nextTick()
  expect(chat.moveSession).toHaveBeenCalledExactlyOnceWith('standalone', 'a', { applyProjectDefaults: true })
})

it('moves the current session to another project without guarding its unchanged file root', async () => {
  useChatStore().current = { id: 'project-session', projectId: 'a' }
  useRoute().query = { session: 'project-session', project: 'a' }
  workspace.hasDirtyEditors = true
  const transfer = { setData: vi.fn() }
  await drag(source('project-session'), 'dragstart', transfer)
  await drag(target('b'), 'drop', transfer)

  root.querySelector('[role="dialog"] form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))

  await vi.waitFor(() => expect(useRoute().query).toEqual({ session: 'project-session', project: 'b' }))
  expect(confirm).not.toHaveBeenCalled()
  expect(workspace.hasDirtyEditors).toBe(true)
})

it.each([['standalone', null], ['project-session', 'a'], [null, 'b']])(
  'ignores same-destination or external drags: %s onto %s', async (id, destination) => {
    const transfer = { setData: vi.fn(), types: ['application/x-matoloop-session'], getData: () => 'standalone' }
    if (id) await drag(source(id), 'dragstart', transfer)
    expect((await drag(target(destination), 'dragover', transfer)).defaultPrevented).toBe(false)
    expect(target(destination).classList.contains('app-surface-tonal')).toBe(false)
    expect((await drag(target(destination), 'drop', transfer)).defaultPrevented).toBe(false)
    expect(root.querySelector('[role="dialog"]')).toBeNull()
    expect(chat.moveSession).not.toHaveBeenCalled()
  }
)

it('keeps highlighting within a target, clears it on leave, and clears drag state on dragend', async () => {
  const transfer = { setData: vi.fn() }
  await drag(source('project-session'), 'dragstart', transfer)
  const destination = target(null)
  await drag(destination, 'dragover', transfer)
  await drag(destination, 'dragleave', transfer, destination.firstElementChild)
  expect(destination.classList.contains('app-surface-tonal')).toBe(true)
  await drag(destination, 'dragleave', transfer)
  expect(destination.classList.contains('app-surface-tonal')).toBe(false)
  await drag(destination, 'dragover', transfer)
  expect(destination.classList.contains('app-surface-tonal')).toBe(true)
  await drag(source('project-session'), 'dragend', transfer)
  expect(destination.classList.contains('app-surface-tonal')).toBe(false)
  expect((await drag(destination, 'dragover', transfer)).defaultPrevented).toBe(false)
  expect((await drag(destination, 'drop', transfer)).defaultPrevented).toBe(false)
  expect(root.querySelector('[role="dialog"]')).toBeNull()
  expect(chat.moveSession).not.toHaveBeenCalled()
})
