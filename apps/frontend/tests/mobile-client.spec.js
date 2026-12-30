// @vitest-environment jsdom
import { expect, it, vi } from 'vitest'
import { reactive } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import capacitorConfig from '../../ios/MatoLoop/capacitor.config.json'

const device = vi.hoisted(() => ({ routerReady: vi.fn(), consumeConversation: vi.fn() }))
vi.mock('@capacitor/core', () => ({ registerPlugin: () => device }))
const chat = reactive({ liveTranscriptSessionId: 'previous' })
vi.mock('src/features/chat/store', () => ({ useChatStore: () => chat }))
const approvals = { forSession: () => [], fetchPending: vi.fn() }
vi.mock('stores/approvals', () => ({ useApprovalStore: () => approvals }))

it('receives a queued cold-start destination only after initial navigation', async () => {
  vi.stubGlobal('location', new URL('capacitor://localhost/'))
  const { connectMobileRouter, voiceShortcut } = await import('src/mobile/client')
  vi.unstubAllGlobals()
  const { promise, resolve } = Promise.withResolvers()
  const router = { isReady: () => promise, push: vi.fn() }
  device.routerReady.mockImplementation(() => {
    window.dispatchEvent(new CustomEvent('matoloop:open', { detail: '/?session=target' }))
  })
  const connected = connectMobileRouter(router)
  await Promise.resolve()
  expect(device.routerReady).not.toHaveBeenCalled()
  resolve()
  await connected
  expect(router.push.mock.calls).toEqual([['/?session=target']])

  const detail = { voiceSession: 'chat', owner: 'owner', launchId: 'launch', expires: Date.now() + 15000 }
  router.currentRoute = { value: { name: 'chat', query: { session: 'chat' } } }
  router.afterEach = () => () => {}
  device.consumeConversation.mockResolvedValueOnce({ allowed: false }).mockResolvedValueOnce({ allowed: true })
  window.dispatchEvent(new CustomEvent('matoloop:open', { detail }))
  await new Promise(resolve => setTimeout(resolve, 0))
  expect(voiceShortcut.value).toBeNull()
  window.dispatchEvent(new CustomEvent('matoloop:open', { detail: { ...detail, launchId: 'fresh' } }))
  await vi.waitFor(() => expect(voiceShortcut.value?.session).toBe('chat'))
  expect(router.push).toHaveBeenCalledTimes(2)
})

it('leaves notification taps with the iOS app delegate when the Capacitor bridge starts', () => {
  expect(capacitorConfig.ios.handleApplicationNotifications).toBe(false)
})

it('confirms the requested chat and approval, not a redirect to the previous chat', async () => {
  const { connectMobileRouter } = await import('src/mobile/client')
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', name: 'chat', component: {} }] })
  await router.push('/?session=previous')
  device.routerReady.mockReset()
  await connectMobileRouter(router)
  const path = '/?session=target&approval=request'
  const remove = router.beforeEach(to => to.query.session === 'target' ? '/?session=previous' : true)
  expect(await window.matoLoopOpenNotification(path)).toBe('retry')
  remove()
  const unblock = router.beforeEach(() => false)
  expect(await window.matoLoopOpenNotification(path)).toBe('cancelled')
  unblock()
  approvals.fetchPending.mockRejectedValueOnce(new Error('offline'))
  const opened = window.matoLoopOpenNotification(path)
  await vi.waitFor(() => expect(router.currentRoute.value.query).toEqual({ session: 'target', approval: 'request' }))
  chat.liveTranscriptSessionId = 'target'
  expect(await opened).toBe('retry')
  expect(await window.matoLoopOpenNotification(path)).toBe('opened')
})
