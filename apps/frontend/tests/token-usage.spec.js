// @vitest-environment jsdom
import { createApp, h, nextTick } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import { QTable, Quasar } from 'quasar'
import { quasarOptions } from './quasar-options'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))
vi.mock('src/boot/axios', () => ({ api: { get: vi.fn() } }))

import Page from '../src/features/settings/TokenUsagePage.vue'
import { api } from 'src/boot/axios'
import { formatProviderUsage } from 'src/features/settings/token-usage-store'

let app, root
afterEach(() => { app?.unmount(); root?.remove(); vi.clearAllMocks() })

it('displays reported credits below one cent without hiding the amount', () => {
  expect(formatProviderUsage({ amount: '0.00123', unit: 'github_ai_credit' })).toBe('0,00123 AI Credits')
})

it('shows per-user totals and filters the model details', async () => {
  api.get.mockResolvedValue({ data: [
    { user_id: 'u', username: 'Alice', provider_id: 'p', provider_name: 'Azure', model_id: 'model-a', purpose: 'chat', input_tokens: 100, output_tokens: 10, attempts: 1, missing: 0 },
    { user_id: 'u', username: 'Alice', provider_id: 'p', provider_name: 'Azure', model_id: 'model-b', purpose: 'memory', input_tokens: 50, output_tokens: 5, attempts: 1, missing: 0 },
    { user_id: 'u', username: 'Alice', provider_id: 'q', provider_name: 'OpenAI', model_id: 'model-c', purpose: 'chat', input_tokens: 1, output_tokens: 1, attempts: 1, missing: 0 },
    { user_id: 'v', username: 'Bob', provider_id: 'p', provider_name: 'Azure', model_id: 'model-d', purpose: 'chat', input_tokens: 1, output_tokens: 1, attempts: 1, missing: 0 },
    { user_id: 'v', username: 'Bob', provider_id: 'q', provider_name: 'OpenAI', model_id: 'model-e', purpose: 'chat', input_tokens: 1, output_tokens: 1, attempts: 1, missing: 0 }
  ] })
  root = document.createElement('div')
  document.body.append(root)
  let page
  app = createApp({ render: () => h(Page, { admin: true, ref: instance => { page = instance?.$?.setupState } }) })
  app.use(createPinia()).use(Quasar, { ...quasarOptions, components: { ...quasarOptions.components, QTable } })
  app.mount(root)
  await vi.waitFor(() => expect(root.textContent).toContain('151'))
  expect(api.get).toHaveBeenCalledWith('/token-usage/users', { params: { period: '30' } })
  page.model = 'model-a'
  await nextTick()
  expect(root.textContent).not.toContain('model-b')
  expect(root.textContent).toContain('100')
  page.model = null
  page.user = 'v'
  page.provider = 'q'
  await nextTick()
  expect(page.rows.map(row => row.model_id)).toEqual(['model-e'])
})
