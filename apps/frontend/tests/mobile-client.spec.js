// @vitest-environment jsdom
import { expect, it, vi } from 'vitest'

const device = vi.hoisted(() => ({ routerReady: vi.fn(), consumeConversation: vi.fn() }))
vi.mock('@capacitor/core', () => ({ registerPlugin: () => device }))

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
