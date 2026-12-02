// @vitest-environment jsdom
import { createApp, h, nextTick } from 'vue'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { afterEach, expect, it, vi } from 'vitest'
import { Quasar } from 'quasar'
import { quasarOptions } from './quasar-options'
import { useAppearanceStore } from '../src/features/settings/appearance-store'

const { api } = vi.hoisted(() => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    delete: vi.fn()
  }
}))
vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))
vi.mock('src/boot/axios', () => ({ api }))
vi.mock('src/composables/confirm', () => ({ useConfirm: () => ({ confirm: vi.fn() }) }))
vi.mock('src/utils/notifications', () => ({ notifyError: vi.fn(), withRemovalNotice: fn => fn() }))
import AppearanceSettingsPage from '../src/features/settings/AppearanceSettingsPage.vue'

let app, root
afterEach(() => {
  app?.unmount()
  root?.remove()
  vi.clearAllMocks()
})

it('mounts the appearance settings with reactive theme defaults', async () => {
  api.get.mockResolvedValue({
    data: {
      appName: 'MatoLoop',
      description: '',
      logoUrl: '/icons/matoloop.svg',
      customLogo: false,
      defaultThemeId: 'matoloop',
      effectiveThemeId: 'matoloop',
      stylesheetUrl: '/themes/matoloop/theme.css',
      themes: [{ id: 'matoloop', name: 'MatoLoop', custom: false, enabled: true }],
      themeDefaults: {
        light: { primary: '#2563eb', codeText: '#24292f' },
        dark: { primary: '#60a5fa', codeText: '#e6edf3' }
      }
    }
  })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/admin/appearance', name: 'admin-appearance', component: AppearanceSettingsPage }]
  })
  await router.push('/admin/appearance?tab=themes')
  root = document.createElement('div')
  document.body.append(root)
  const pinia = createPinia()
  useAppearanceStore(pinia).$patch({
    loaded: true,
    themes: [{ id: 'matoloop', name: 'MatoLoop', custom: false, enabled: true, light: null, dark: null }],
    themeDefaults: {
      light: { primary: '#2563eb', codeText: '#24292f' },
      dark: { primary: '#60a5fa', codeText: '#e6edf3' }
    }
  })
  app = createApp({ render: () => h(RouterView) })
  app.use(pinia).use(router).use(Quasar, quasarOptions)
  expect(() => app.mount(root)).not.toThrow()
  await nextTick()
  expect(root.textContent).toContain('Theme erstellen')
})
