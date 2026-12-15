// @vitest-environment jsdom
import { createApp } from 'vue'
import { createPinia } from 'pinia'
import { Notify, Quasar } from 'quasar'
import { afterEach, expect, it, vi } from 'vitest'
import { quasarOptions } from './quasar-options'
import NativePushAdminCard from '../src/features/notifications/NativePushAdminCard.vue'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))
const { api } = vi.hoisted(() => ({ api: { get: vi.fn(), post: vi.fn() } }))
vi.mock('src/boot/axios', () => ({ api }))

let app, root
afterEach(() => {
  app?.unmount()
  root?.remove()
  vi.restoreAllMocks()
})

it('enables the test after registration and distinguishes APNs acceptance from device delivery', async () => {
  const ready = { enabled: true, configured: true, environment: 'sandbox', topic: 'example.matoloop' }
  api.get.mockResolvedValueOnce({ data: { ...ready, registeredDevices: 0 } })
    .mockResolvedValue({ data: { ...ready, registeredDevices: 1 } })
  api.post.mockResolvedValue({ data: { attempted: 1, accepted: 1 } })
  root = document.createElement('div')
  document.body.append(root)
  app = createApp(NativePushAdminCard)
  app.use(createPinia()).use(Quasar, { ...quasarOptions, plugins: { Notify } })
  const notify = vi.spyOn(app.config.globalProperties.$q, 'notify').mockImplementation(() => {})
  app.mount(root)

  const button = (label) => Array.from(root.querySelectorAll('button')).find((item) => item.textContent.includes(label))
  await vi.waitFor(() => expect(root.textContent).toContain('Sandbox (Entwicklung)'))
  expect(button('Testbenachrichtigung senden').disabled).toBe(true)
  button('Status aktualisieren').click()
  await vi.waitFor(() => expect(button('Testbenachrichtigung senden').disabled).toBe(false))
  button('Testbenachrichtigung senden').click()
  await vi.waitFor(() => expect(notify).toHaveBeenCalledWith(expect.objectContaining({
    message: expect.stringContaining('Prüfe die Anzeige auf deinem Gerät.')
  })))
})
