// @vitest-environment jsdom
import { expect, it, vi } from 'vitest'

const device = vi.hoisted(() => ({ routerReady: vi.fn() }))
vi.mock('@capacitor/core', () => ({ registerPlugin: () => device }))

it('receives a queued cold-start destination only after initial navigation', async () => {
  vi.stubGlobal('location', new URL('capacitor://localhost/'))
  const { connectMobileRouter } = await import('src/mobile/client')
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
})
