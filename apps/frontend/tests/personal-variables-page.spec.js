// @vitest-environment jsdom
import { createApp, h } from 'vue'
import { createPinia } from 'pinia'
import { QLayout, QPageContainer, Quasar } from 'quasar'
import { afterEach, expect, it, vi } from 'vitest'
import { api } from 'src/boot/axios'
import PersonalVariablesPage from '../src/features/personal-variables/PersonalVariablesPage.vue'
import { quasarOptions } from './quasar-options'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))
vi.mock('src/boot/axios', () => ({ api: { get: vi.fn(), put: vi.fn() } }))

let app, root
afterEach(() => { app?.unmount(); root?.remove() })

it('saves automatic access for a regular variable', async () => {
  const variable = { id: 'city', name: 'CITY', value: 'Berlin', automatic_access: 'disabled' }
  api.get.mockResolvedValue({ data: [variable] })
  api.put.mockResolvedValue({ data: { ...variable, automatic_access: 'private_models' } })
  root = document.createElement('div')
  document.body.append(root)
  app = createApp({ render: () => h(QLayout, null, () => h(QPageContainer, null, () => h(PersonalVariablesPage))) })
  app.use(createPinia()).use(Quasar, quasarOptions)
  app.config.globalProperties.$q.notify = vi.fn()
  app.mount(root)

  const edit = await vi.waitUntil(() => root.querySelector('[aria-label="CITY bearbeiten"]'))
  edit.click()
  const access = await vi.waitUntil(() => document.querySelector('.q-dialog [role="combobox"]'))
  access.click()
  const option = await vi.waitUntil(() => [...document.querySelectorAll('[role="option"]')]
    .find(item => item.querySelector('.q-item__label')?.textContent.trim() === 'Nur private Modelle'))
  option.click()
  document.querySelector('.q-dialog form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
  await vi.waitFor(() => expect(api.put).toHaveBeenCalledWith('/personal-variables/city', expect.objectContaining({
    automatic_access: 'private_models'
  })))
})
