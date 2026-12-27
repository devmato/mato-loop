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
import { useChatStore } from '../src/features/chat/store'
import { useUserPreferencesStore } from '../src/features/settings/user-preferences-store'
import { useApprovalStore } from '../src/stores/approvals'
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
  vi.useRealTimers()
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
  it('replies to the original notification without navigating or expiring during input', async () => {
    const { instance, router } = await mountCenter(false, NotificationToasts)
    const chat = useChatStore()
    chat.setDraft('Nicht mitsenden', { sessionId: 'other' })
    vi.useFakeTimers()
    await instance.show({ title: 'Neue Antwort: Projekt', category: 'ML_MESSAGE', ref: 'notice', ticket: 'fixture',
      target: { type: 'session', sessionId: 'other' } })
    expect(root.textContent).not.toContain('Neue Antwort:')
    expect(root.querySelector('textarea')).toBeNull()
    const toggle = root.querySelector('.notice-preview [aria-expanded]')
    expect(toggle.textContent).toContain('Antworten')
    toggle.click()
    await nextTick()
    const field = root.querySelector('textarea')
    expect(field.value).toBe('')
    field.value = 'Weiter'
    field.dispatchEvent(new Event('input'))
    toggle.click()
    await nextTick()
    await vi.advanceTimersByTimeAsync(31000)
    toggle.click()
    await nextTick()
    root.querySelector('textarea').dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    await vi.advanceTimersByTimeAsync(1)
    expect(api.post).toHaveBeenCalledExactlyOnceWith('/notifications/desktop/action', {
      refs: ['notice'], ticket: 'fixture', action: 'reply', text: 'Weiter'
    }, expect.anything())
    expect(router.currentRoute.value.query).toEqual({})
    expect(chat.drafts.sessionMessages.other).toBe('Nicht mitsenden')
    expect(root.querySelector('textarea')).toBeNull()
  })

  it.each([
    { draft: undefined, failed: false }, { draft: 'Vorhanden', failed: false }, { draft: undefined, failed: true }
  ])('preserves the reply on navigation (draft: $draft, failed: $failed)', async ({ draft, failed }) => {
    const { instance, router } = await mountCenter(false, NotificationToasts)
    const dialog = app.config.globalProperties.$q.dialog = vi.fn()
    const chat = useChatStore()
    if (draft) chat.setDraft(draft, { sessionId: 'other' })
    await instance.show({ title: 'Projekt', category: 'ML_MESSAGE', ref: 'notice', ticket: 'fixture',
      target: { type: 'session', sessionId: 'other' } })
    root.querySelector('.notice-preview [aria-expanded]').click()
    await nextTick()
    const field = root.querySelector('textarea')
    field.value = 'Weiter'
    field.dispatchEvent(new Event('input'))
    if (failed) {
      api.post.mockRejectedValueOnce(new Error('Timeout'))
      const enter = () => field.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
      enter()
      await vi.waitFor(() => expect(root.querySelector('[role="alert"]')).not.toBeNull())
      enter()
    }
    root.querySelector('.notice-link').click()
    await vi.waitFor(() => expect(router.currentRoute.value.query.session).toBe('other'))
    chat.liveTranscriptSessionId = 'other'
    await vi.waitFor(() => expect(root.querySelector('.notice-preview')).toBeNull())
    expect(api.post).toHaveBeenCalledTimes(failed ? 1 : 0)
    if (draft || failed) {
      expect(chat.drafts.sessionMessages.other).toBe(draft)
      expect(dialog.mock.calls[0][0].prompt).toMatchObject({ model: 'Weiter', readonly: true })
    } else expect(chat.drafts.sessionMessages.other).toBe('Weiter')
  })

  it('groups replies without losing the older unread one on remote acknowledgement', async () => {
    const { instance } = await mountCenter(false, NotificationToasts)
    const target = { type: 'session', sessionId: 'other' }
    for (const id of ['first', 'second']) {
      await instance.show({ title: id, category: 'ML_MESSAGE', ref: id, notificationId: id, target })
    }
    expect(root.querySelectorAll('.notice-link')).toHaveLength(1)
    expect(root.textContent).toContain('second(2)')
    response = { items: [], unreadCount: 1, nextCursor: 'more', inactivePreviews: ['second'] }
    await useInAppNotificationStore().fetchLatest()
    expect(root.textContent).toContain('first')
    root.querySelector('.app-notice__dismiss').click()
    expect(api.post).not.toHaveBeenCalled()
  })

  it('resumes the remaining preview time after closing approval details', async () => {
    const { instance } = await mountCenter(false, NotificationToasts)
    useApprovalStore().add({ id: 'a', sessionId: 'other', title: 'Prüfen', payload: { tool: 'shell_run', arguments: { command: 'pwd' } } })
    await instance.show({ ref: 'a', target: { type: 'session', sessionId: 'other', approvalId: 'a' } })
    const toggle = await vi.waitUntil(() => root.querySelector('[aria-expanded="false"]'))
    vi.useFakeTimers()
    useUserPreferencesStore().inAppRequestsPersistent = false
    await nextTick()
    await vi.advanceTimersByTimeAsync(10000)
    toggle.click()
    await nextTick()
    await vi.advanceTimersByTimeAsync(31000)
    root.querySelector('[aria-expanded="true"]').click()
    await nextTick()
    await vi.advanceTimersByTimeAsync(20000)
    expect(root.querySelector('.notice-preview')).toBeNull()
  })

  it('keeps the exact question when a newer pending refresh supersedes the first', async () => {
    const { instance, router } = await mountCenter(false, NotificationToasts)
    const focus = vi.spyOn(document, 'hasFocus').mockReturnValue(true)
    const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
    try {
      const request = { id: 'q', sessionId: 'other', questions: [{ id: 'when', type: 'free_text', question: 'Wann?' }] }
      api.get.mockResolvedValueOnce({ data: [] }).mockResolvedValueOnce({ data: [request] })
      const showing = instance.show({ title: 'Rückfrage', ref: 'q', target: { type: 'session', sessionId: 'other', questionId: 'q' } })
      const questions = useQuestionStore()
      await Promise.all([showing, questions.fetchPending()])
      await vi.waitFor(() => expect(root.textContent).toContain('Wann?'))
      expect(root.querySelector('textarea')).toBeNull()
      const toggle = root.querySelector('.notice-preview [aria-expanded]')
      expect(toggle.textContent).toContain('Beantworten')
      toggle.click()
      const field = await vi.waitUntil(() => root.querySelector('textarea'))
      field.value = 'Heute'
      field.dispatchEvent(new Event('input'))
      toggle.click()
      await nextTick()
      root.querySelector('.notice-link').click()
      await vi.waitFor(() => expect(router.currentRoute.value.query).toEqual({ session: 'other', question: 'q' }))
      useChatStore().liveTranscriptSessionId = 'other'
      await vi.waitFor(() => expect(root.querySelector('.notice-link')).toBeNull())
      expect(questions.drafts.q.answers.when).toEqual(['Heute'])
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
    const opening = click(notificationId)
    await vi.waitFor(() => expect(router.currentRoute.value.query).toEqual({ session: sessionId }))
    expect(api.post).not.toHaveBeenCalled()
    useChatStore().liveTranscriptSessionId = sessionId
    await opening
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

  it('does not reinsert dismissed notices for still pending requests', async () => {
    response = { items: [], unreadCount: 0, nextCursor: null }
    api.get.mockImplementation(async path => ({ data: path === '/questions/pending'
      ? [{ id: 'q', sessionId: 'second', questions: [{ question: 'Welche Datei?' }] }] : response }))
    await mountCenter()
    expect(root.textContent).toContain('Keine Benachrichtigungen')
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
    [{ type: 'session', sessionId: 'parent', approvalId: 'a' }, 'chat', { session: 'parent', approval: 'a' }],
    [{ type: 'memoryApproval', approvalId: 'memory' }, 'settings-memory', { tab: 'dreaming', approval: 'memory' }]
  ])('opens the target and marks the notice read (%j)', async (target, name, query) => {
    const notice = response.items[0]
    notice.target = target
    api.post.mockResolvedValue({ data: { notification: { ...notice, readAt: createdAt }, unreadCount: 0 } })
    const router = await mountCenter()
    root.querySelector('[aria-label="Benachrichtigungen"] > .q-item').click()
    if (query.session) {
      await vi.waitFor(() => expect(router.currentRoute.value.query).toEqual(query))
      expect(api.post).not.toHaveBeenCalled()
      useChatStore().liveTranscriptSessionId = query.session
    }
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
