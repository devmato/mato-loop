// @vitest-environment jsdom
import { createApp, nextTick } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { Quasar } from 'quasar'
import { quasarOptions } from './quasar-options'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))
vi.mock('src/boot/axios', () => ({ api: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() } }))
vi.mock('src/composables/confirm', () => ({ useConfirm: () => ({ confirm }) }))
vi.mock('src/mobile/client', () => ({ get device() { return device } }))

import NotificationCenterApp from '../src/features/notifications/NotificationCenterApp.vue'
import NotificationToasts from '../src/features/notifications/NotificationToasts.vue'
import { listenForDesktopPush } from '../src/features/notifications/desktop'
import { useAuthStore } from '../src/stores/auth'
import { useInAppNotificationStore } from '../src/stores/in-app-notifications'
import { useQuestionStore } from '../src/stores/questions'
import { api } from 'src/boot/axios'

const { confirm } = vi.hoisted(() => ({ confirm: vi.fn() }))
const createdAt = '2026-09-06T10:00:00Z'
let app, root, pinia, response, device

beforeEach(() => {
  vi.resetAllMocks()
  confirm.mockResolvedValue(true)
  pinia = createPinia()
  setActivePinia(pinia)
  response = {
    items: [{ id: 'notice', title: 'Automation abgeschlossen', createdAt, readAt: null }],
    unreadCount: 1, nextCursor: null
  }
  api.get.mockImplementation(async path => ({ data: path === '/notifications' ? response : [] }))
  api.post.mockResolvedValue({ data: { unreadCount: 0 } })
})

afterEach(() => {
  app?.unmount()
  delete window.matoDesktop
  window.localStorage.removeItem('matoLoopDesktopPush:owner')
  device = null
  root?.remove()
})

async function mountCenter(dark = false, component = NotificationCenterApp) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'chat', component: { render: () => null } },
      { path: '/settings/memory', name: 'settings-memory', component: { render: () => null } }
    ]
  })
  await router.push('/')
  root = document.createElement('div')
  document.body.append(root)
  app = createApp(component)
  app.use(pinia).use(router).use(Quasar, { ...quasarOptions, config: { dark } })
  app.config.globalProperties.$q.dark.set(dark)
  const instance = app.mount(root)
  if (component === NotificationToasts) return { instance, router }
  await vi.waitFor(() => expect(api.get).toHaveBeenCalledWith('/notifications', expect.anything()))
  await nextTick()
  await vi.waitFor(() => expect(root.querySelector('[aria-label="Benachrichtigungen aktualisieren"] .q-spinner')).toBeNull())
  return router
}

describe('notification center', () => {
  it('saves the optional account switch independently of device push', async () => {
    api.put.mockImplementation(async (_, data) => ({ data }))
    await mountCenter()
    const toggle = root.querySelector('[aria-label="In-App-Benachrichtigungen aktivieren"]')
    expect(toggle.getAttribute('aria-checked')).toBe('false')
    toggle.click()
    await vi.waitFor(() => expect(toggle.getAttribute('aria-checked')).toBe('true'))
    expect(api.put).toHaveBeenCalledExactlyOnceWith('/users/me/preferences', { inAppNotificationsEnabled: true })
  })

  it('replies through the issued action without switching chats', async () => {
    const { instance, router } = await mountCenter(false, NotificationToasts)
    const notify = app.config.globalProperties.$q.notify = vi.fn(() => vi.fn())
    await instance.show({ title: 'Antwort', category: 'ML_MESSAGE', ref: 'notice', ticket: 'fixture',
      target: { type: 'session', sessionId: 'other' } })
    notify.mock.calls[0][0].actions[0].handler()
    await nextTick()
    const input = document.querySelector('[role="dialog"] textarea')
    input.value = 'Danke'
    input.dispatchEvent(new Event('input'))
    await nextTick()
    await instance.show({ title: 'Weitere Antwort', category: 'ML_MESSAGE', ref: 'second', ticket: 'fixture',
      target: { type: 'session', sessionId: 'second-chat' } })
    const second = notify.mock.calls[1][0].actions[0]
    second.handler()
    expect(second.noDismiss).toBe(true)
    expect(notify.mock.results[1].value).not.toHaveBeenCalled()
    Array.from(document.querySelectorAll('[role="dialog"] button')).find(btn => btn.textContent.includes('Senden')).click()
    await vi.waitFor(() => expect(api.post).toHaveBeenCalledExactlyOnceWith('/notifications/desktop/action', {
      refs: ['notice'], ticket: 'fixture', action: 'reply', text: 'Danke'
    }, expect.anything()))
    expect(router.currentRoute.value.query).toEqual({})
  })

  it('keeps the exact question when a newer pending refresh supersedes the first', async () => {
    const { instance } = await mountCenter(false, NotificationToasts)
    const notify = app.config.globalProperties.$q.notify = vi.fn(() => vi.fn())
    const focus = vi.spyOn(document, 'hasFocus').mockReturnValue(true)
    const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
    try {
      const request = { id: 'q', sessionId: 'other', questions: [{ question: 'Wann?' }] }
      api.get.mockResolvedValueOnce({ data: [] }).mockResolvedValueOnce({ data: [request] })
      const showing = instance.show({ title: 'Rückfrage', ref: 'q', target: { type: 'session', sessionId: 'other', questionId: 'q' } })
      const questions = useQuestionStore()
      await Promise.all([showing, questions.fetchPending()])
      expect(notify.mock.calls[0][0].caption).toBe('Wann?')
      questions.pending = [{ ...request, id: 'replacement' }]
      notify.mock.calls[0][0].actions[0].handler()
      expect(notify).toHaveBeenLastCalledWith({ message: 'Diese Anfrage ist nicht mehr offen.' })
    } finally {
      focus.mockRestore()
      visibility.mockRestore()
    }
  })

  it('opts into desktop previews without Web Push and only follows issued click IDs', async () => {
    const bridge = window.matoDesktop = {
      setAuthenticated: vi.fn(), notify: vi.fn(), onNotificationClick: vi.fn(() => vi.fn())
    }
    await useAuthStore().applyIdentity({ userId: 'owner' }, true)
    expect(bridge.setAuthenticated).toHaveBeenCalledWith(true)
    const store = useInAppNotificationStore()
    await store.reconcilePush()
    expect(api.get).not.toHaveBeenCalledWith('/notifications/push/config', expect.anything())
    const router = await mountCenter()
    expect(store.desktopPushOwner).toBeNull()
    root.querySelector('[aria-label="Desktop-Benachrichtigungen aktivieren"]').click()
    const listener = listenForDesktopPush(router, store)
    const click = bridge.onNotificationClick.mock.calls[0][0]
    const notificationId = crypto.randomUUID()
    const sessionId = crypto.randomUUID()
    const payload = { version: 1, notification: { notificationId, title: 'Neu', target: { type: 'session', sessionId } } }
    listener.show(payload)
    listener.show(payload)
    expect(bridge.notify.mock.calls).toEqual([[{ id: notificationId, title: 'Neu', body: '' }]])
    await click('/?session=unknown')
    expect(router.currentRoute.value.query).toEqual({})
    await click(notificationId)
    expect(router.currentRoute.value.query).toEqual({ session: sessionId })
    expect(api.post).toHaveBeenCalledWith(`/notifications/${notificationId}/read`)
    store.setDesktopOwner(null)
    expect(bridge.setAuthenticated).toHaveBeenLastCalledWith(false)
    listener.dispose()
  })

  it('binds a quick reply to the issued request without passing its ticket to Electron or navigating', async () => {
    const bridge = window.matoDesktop = {
      setAuthenticated: vi.fn(), notify: vi.fn(), onNotificationClick: vi.fn(() => vi.fn())
    }
    const router = { push: vi.fn() }
    const listener = listenForDesktopPush(router, { desktopPushOwner: 'owner' })
    const click = bridge.onNotificationClick.mock.calls[0][0]
    const ref = crypto.randomUUID(), sessionId = crypto.randomUUID()
    const notice = { ref, title: 'Frage', body: 'Wann?', ticket: 'fixture', category: 'ML_QUESTION',
      target: { type: 'session', sessionId, questionId: ref } }
    listener.show({ version: 1, notification: notice })
    expect(bridge.notify).toHaveBeenCalledWith({ id: ref, title: 'Frage', body: 'Wann?', category: 'ML_QUESTION' })
    await click(ref, 'answer', 'Heute')
    await click(ref, 'answer', 'Morgen')
    expect(api.post).toHaveBeenCalledExactlyOnceWith('/notifications/desktop/action', {
      refs: [ref], ticket: 'fixture', action: 'answer', text: 'Heute'
    }, expect.anything())
    expect(router.push).not.toHaveBeenCalled()
    listener.dispose()
  })

  it('asks only on desktop opt-in and does not mistake the saved switch for system approval', async () => {
    const bridge = window.matoDesktop = {
      setAuthenticated: vi.fn(), notify: vi.fn(), onNotificationClick: vi.fn(),
      notificationStatus: vi.fn().mockResolvedValue('granted'), requestNotifications: vi.fn().mockResolvedValue('denied'),
      openNotificationSettings: vi.fn().mockResolvedValue(true), testNotification: vi.fn().mockResolvedValue('sent')
    }
    await useAuthStore().applyIdentity({ userId: 'owner' }, true)
    await mountCenter()
    app.config.globalProperties.$q.notify = vi.fn()
    expect(bridge.requestNotifications).not.toHaveBeenCalled()
    root.querySelector('[aria-label="Desktop-Benachrichtigungen aktivieren"]').click()
    await vi.waitFor(() => expect(root.textContent).toContain('blockiert'))
    root.querySelector('[data-desktop-notices="settings"]').click()
    expect(bridge.openNotificationSettings).toHaveBeenCalledOnce()
    root.querySelector('[aria-label="Benachrichtigungen aktualisieren"]').click()
    await vi.waitFor(() => expect(root.textContent).toContain('Testbenachrichtigung senden'))
    root.querySelector('[data-desktop-notices="test"]').click()
    expect(bridge.testNotification).toHaveBeenCalledOnce()
    expect(bridge.requestNotifications).toHaveBeenCalledOnce()
  })

  it('uses a single native push switch without a preview opt-in', async () => {
    device = {
      addListener: vi.fn().mockResolvedValue(null),
      getDeviceState: vi.fn().mockResolvedValue({ pushEnabled: false }),
      setPush: vi.fn().mockResolvedValue({ pushEnabled: true, pushStatus: 'Verschlüsselt' })
    }
    await mountCenter()
    root.querySelector('[aria-label="Push-Benachrichtigungen aktivieren"]').click()
    await vi.waitFor(() => expect(root.textContent).toContain('Verschlüsselt'))
    expect(device.setPush).toHaveBeenCalledWith({ enabled: true })
    expect(root.textContent).not.toContain('Vorschau in Mitteilungen')
  })

  it('links unresolved requests from two chats even without notification history', async () => {
    response = { items: [], unreadCount: 0, nextCursor: null }
    api.get.mockImplementation(async path => ({ data: {
      '/notifications': response,
      '/approvals/pending': [{ id: 'a', sessionId: 'first', title: 'Lesen erlauben?' }],
      '/questions/pending': [{ id: 'q', sessionId: 'second', questions: [{ question: 'Welche Datei?' }] }]
    }[path] }))
    const router = await mountCenter()
    const rows = root.querySelectorAll('[aria-label="Offene Freigaben und Rückfragen"] > .q-item')
    for (const [index, session] of ['first', 'second'].entries()) {
      rows[index].click()
      await vi.waitFor(() => expect(router.currentRoute.value.query.session).toBe(session))
    }
    expect(api.post).not.toHaveBeenCalled()
  })

  it('does not offer a manual push pause when web push is enabled', async () => {
    const store = useInAppNotificationStore()
    store.$patch({ pushConfigured: true, pushServerEnabled: true })
    await mountCenter()
    expect(root.textContent).not.toContain('Push 30 Min. pausieren')
  })

  it('toggles the locally stored notification sound independently of push', async () => {
    await mountCenter()
    const button = root.querySelector('button[aria-label="Benachrichtigungston"]')
    expect(button.getAttribute('aria-pressed')).toBe('false')
    button.click()
    await nextTick()
    expect(button.getAttribute('aria-pressed')).toBe('true')
    expect(useInAppNotificationStore(createPinia()).soundEnabled).toBe(true)
    button.click()
    await nextTick()
    expect(button.getAttribute('aria-pressed')).toBe('false')
    expect(api.post).not.toHaveBeenCalled()
    window.localStorage.removeItem('matoLoopNotificationSoundEnabled')
  })

  it('deletes a notice directly without confirmation, navigation or marking it read', async () => {
    const router = await mountCenter()
    api.delete.mockResolvedValue({ data: { unreadCount: 0 } })
    root.querySelector('[aria-label="Benachrichtigung löschen"]').click()
    await vi.waitFor(() => expect(useInAppNotificationStore().items).toHaveLength(0))
    expect(confirm).not.toHaveBeenCalled()
    expect(api.post).not.toHaveBeenCalled()
    expect(router.currentRoute.value.query).toEqual({})
    useInAppNotificationStore().loading = true
    await nextTick()
    expect([root.textContent.includes('Keine Benachrichtigungen'), root.querySelector('[aria-label="Benachrichtigungen aktualisieren"] .q-spinner')]).toEqual([true, null])
  })

  it('renders every notification as an ordinary notice and acknowledges them together', async () => {
    response = {
      items: ['question.requested', 'approval.requested', 'memory.approval', 'session.response'].map((kind) => ({
        id: kind, kind, title: kind, createdAt, readAt: null
      })), unreadCount: 4, nextCursor: null
    }
    await mountCenter(true)
    const notifications = useInAppNotificationStore()
    const notices = root.querySelector('[aria-label="Benachrichtigungen"]')
    expect([...notices.children].map((item) => item.classList.contains('q-item'))).toEqual([true, true, true, true])
    expect(notices.querySelector('.approval-card, .question-dock, .q-expansion-item')).toBeNull()
    const readAll = root.querySelector('[aria-label="Alle Benachrichtigungen als gelesen markieren"]')
    response = {
      items: response.items.filter((item) => item.kind !== 'session.response')
        .map((item) => ({ ...item, readAt: createdAt })), unreadCount: 0, nextCursor: null
    }
    readAll.click()
    await vi.waitFor(() => expect(notifications.unreadCount).toBe(0))
    await vi.waitFor(() => expect(notifications.items).toHaveLength(3))
    expect(notifications.items.every((item) => item.readAt)).toBe(true)
    expect(api.post).toHaveBeenCalledExactlyOnceWith('/notifications/read-all')
  })

  it.each([
    [{ type: 'session', sessionId: 'parent' }, 'chat', { session: 'parent' }],
    [{ type: 'memoryApproval', approvalId: 'memory' }, 'settings-memory', { tab: 'dreaming', approval: 'memory' }]
  ])('opens the target and marks the notice read (%j)', async (target, name, query) => {
    const notice = response.items[0]
    notice.target = target
    api.post.mockResolvedValue({ data: { notification: { ...notice, readAt: createdAt }, unreadCount: 0 } })
    const router = await mountCenter()
    root.querySelector('[aria-label="Benachrichtigungen"] > .q-item').click()
    await vi.waitFor(() => expect(useInAppNotificationStore().unreadCount).toBe(0))
    expect([router.currentRoute.value.name, router.currentRoute.value.query]).toEqual([name, query])
    expect(api.post).toHaveBeenCalledExactlyOnceWith('/notifications/notice/read')
  })

  it('allows retry when notifications fail to load', async () => {
    api.get.mockRejectedValueOnce(new Error('Unavailable'))
    await mountCenter()
    expect(root.textContent).toContain('Die Benachrichtigungen konnten nicht geladen werden.')
    expect(root.querySelector('.q-banner')).toBeNull()
    ;[...root.querySelectorAll('button')].find((item) => item.textContent.includes('Erneut versuchen')).click()
    await vi.waitFor(() => expect(api.get.mock.calls.filter(([path]) => path === '/notifications')).toHaveLength(2))
    await nextTick()
    expect(root.textContent).not.toContain('Die Benachrichtigungen konnten nicht geladen werden.')
    expect(root.textContent).toContain('Automation abgeschlossen')
  })
})
