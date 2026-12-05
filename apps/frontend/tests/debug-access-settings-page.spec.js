// @vitest-environment jsdom
import { createApp } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import { Notify, Quasar } from 'quasar'
import { quasarOptions } from './quasar-options'
import DebugAccessSettingsPage from '../src/features/settings/DebugAccessSettingsPage.vue'

const { api, confirm } = vi.hoisted(() => ({
  api: { get: vi.fn(), put: vi.fn() },
  confirm: vi.fn()
}))
vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))
vi.mock('src/boot/axios', () => ({ api }))
vi.mock('src/composables/confirm', () => ({ useConfirm: () => ({ confirm }) }))

let app, root
afterEach(() => {
  app?.unmount()
  root?.remove()
  vi.resetAllMocks()
})

it('saves a lower instance budget separately from the token, only after confirmation', async () => {
  api.get.mockImplementation(async url => ({
    data: url === '/general-settings' ? { debugStorageBudgetMb: 1000 } : { configured: false }
  }))
  api.put.mockResolvedValue({ data: { debugStorageBudgetMb: 500 } })
  confirm.mockResolvedValueOnce(false).mockResolvedValueOnce(true)
  root = document.createElement('div')
  document.body.append(root)
  app = createApp(DebugAccessSettingsPage)
  app.use(createPinia()).use(Quasar, { ...quasarOptions, plugins: { Notify } }).mount(root)

  const input = root.querySelector('input[type="number"]')
  await vi.waitFor(() => expect(input.value).toBe('1000'))
  input.value = '500'
  input.dispatchEvent(new Event('input', { bubbles: true }))
  const save = root.querySelector('button[type="submit"]')
  await vi.waitFor(() => expect(save.disabled).toBe(false))
  save.click()
  await vi.waitFor(() => expect(confirm).toHaveBeenCalledTimes(1))
  expect(api.put).not.toHaveBeenCalled()
  save.click()
  await vi.waitFor(() => expect(api.put).toHaveBeenCalledExactlyOnceWith('/general-settings', { debugStorageBudgetMb: 500 }))
})
