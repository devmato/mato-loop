// @vitest-environment jsdom
import { createApp } from 'vue'
import { createPinia } from 'pinia'
import { Notify, Quasar } from 'quasar'
import { afterEach, expect, it, vi } from 'vitest'
import { quasarOptions } from './quasar-options'
import NativePushAdminCard from '../src/features/notifications/NativePushAdminCard.vue'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))
const { api } = vi.hoisted(() => ({ api: { get: vi.fn(), post: vi.fn(), put: vi.fn() } }))
vi.mock('src/boot/axios', () => ({ api }))

let app, root
afterEach(() => {
  app?.unmount()
  root?.remove()
  vi.restoreAllMocks()
})

function mountCard() {
  root = document.createElement('div')
  document.body.append(root)
  app = createApp(NativePushAdminCard)
  app.use(createPinia()).use(Quasar, { ...quasarOptions, plugins: { Notify } })
  const notify = vi.spyOn(app.config.globalProperties.$q, 'notify').mockImplementation(() => {})
  app.mount(root)
  return notify
}

const button = (label) => Array.from(root.querySelectorAll('button')).find((item) => item.textContent.includes(label))

it('uploads the selected key separately and derives its ID from the Apple filename', async () => {
  const status = { source: 'file', enabled: true, configured: true, environment: 'sandbox', topic: 'example.matoloop', teamId: 'AAAAAAAAAA', keyId: 'BBBBBBBBBB' }
  api.get.mockResolvedValue({ data: status })
  api.put.mockResolvedValue({ data: { ...status, source: 'web', keyId: 'CCCCCCCCCC' } })
  mountCard()
  await vi.waitFor(() => expect(button('Apple Push einrichten')).toBeTruthy())
  button('Apple Push einrichten').click()
  await vi.waitFor(() => expect(document.querySelector('input[type=file]')).toBeTruthy())
  const input = document.querySelector('input[type=file]')
  const file = new File(['test upload'], 'AuthKey_CCCCCCCCCC.p8')
  Object.defineProperty(input, 'files', { value: [file] })
  input.dispatchEvent(new Event('change', { bubbles: true }))
  await vi.waitFor(() => expect(document.querySelector('input[aria-label="Key-ID"]').value).toBe('CCCCCCCCCC'))
  document.querySelector('button[form="apple-push-form"]').click()
  await vi.waitFor(() => expect(root.textContent).toContain('Weboberfläche'))
  const [url, body] = api.put.mock.calls[0]
  expect(url).toBe('/notifications/native-push/settings')
  expect(body.get('file')).toBe(file)
  expect(JSON.parse(body.get('settings'))).toEqual({
    enabled: true, environment: 'sandbox', topic: status.topic, team_id: status.teamId, key_id: 'CCCCCCCCCC'
  })
})

it('enables the test after registration and distinguishes APNs acceptance from device delivery', async () => {
  const ready = { enabled: true, configured: true, environment: 'sandbox', topic: 'example.matoloop' }
  api.get.mockResolvedValueOnce({ data: { ...ready, registeredDevices: 0 } })
    .mockResolvedValue({ data: { ...ready, registeredDevices: 1 } })
  api.post.mockResolvedValue({ data: { attempted: 1, accepted: 1 } })
  const notify = mountCard()

  await vi.waitFor(() => expect(root.textContent).toContain('Sandbox (Entwicklung)'))
  expect(button('Testbenachrichtigung senden').disabled).toBe(true)
  button('Status aktualisieren').click()
  await vi.waitFor(() => expect(button('Testbenachrichtigung senden').disabled).toBe(false))
  button('Testbenachrichtigung senden').click()
  await vi.waitFor(() => expect(notify).toHaveBeenCalledWith(expect.objectContaining({
    message: expect.stringContaining('Prüfe die Anzeige auf deinem Gerät.')
  })))
})
