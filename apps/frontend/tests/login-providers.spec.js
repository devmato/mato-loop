// @vitest-environment jsdom
import { createApp, h, nextTick } from 'vue'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, expect, it, vi } from 'vitest'
import { Quasar } from 'quasar'
import { quasarOptions } from './quasar-options'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))
const { api, confirm } = vi.hoisted(() => ({
  api: { get: vi.fn(), put: vi.fn() },
  confirm: vi.fn()
}))
vi.mock('src/boot/axios', () => ({ api }))
vi.mock('src/composables/confirm', () => ({ useConfirm: () => ({ confirm }) }))

import LoginProvidersPage from '../src/features/auth/LoginProvidersPage.vue'

let app
let root
afterEach(() => {
  app?.unmount()
  root?.remove()
  vi.resetAllMocks()
})

it('requires confirmation before saving a different tenant', async () => {
  const provider = {
    id: 'provider-1', type: 'entra', name: 'Microsoft 365', configured: true,
    secretConfigured: true, enabled: true, autoCreateUsers: false,
    configuration: {
      tenantId: '11111111-1111-1111-1111-111111111111',
      clientId: '22222222-2222-2222-2222-222222222222'
    }
  }
  api.get.mockImplementation(async (url) => ({
    data: url === '/login-providers' ? { providers: [provider] } : {}
  }))
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/', component: LoginProvidersPage }
  ] })
  await router.push('/')
  root = document.createElement('div')
  document.body.append(root)
  app = createApp({ render: () => h(LoginProvidersPage) }).use(createPinia()).use(router).use(Quasar, quasarOptions)
  app.config.globalProperties.$q.notify = vi.fn()
  app.mount(root)
  await vi.waitFor(() => expect(root.querySelector('input')).not.toBeNull())
  const tenant = root.querySelector('input')
  tenant.value = '33333333-3333-3333-3333-333333333333'
  tenant.dispatchEvent(new Event('input', { bubbles: true }))
  await nextTick()
  confirm.mockResolvedValue(false)
  root.querySelector('form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
  await vi.waitFor(() => expect(confirm).toHaveBeenCalledOnce())
  expect(api.put).not.toHaveBeenCalled()
})
