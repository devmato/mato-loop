// @vitest-environment jsdom
import { createApp, h, nextTick, reactive } from 'vue'
import { afterEach, expect, it, vi } from 'vitest'
import { Quasar } from 'quasar'
import { quasarOptions } from './quasar-options'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))
import ThemeEditorDialog from '../src/features/settings/ThemeEditorDialog.vue'

let app, root
afterEach(() => {
  app?.unmount()
  root?.remove()
})

it('mounts closed with reactive appearance defaults', () => {
  const defaults = reactive({
    light: { primary: '#2563eb' },
    dark: { primary: '#60a5fa' }
  })
  root = document.createElement('div')
  document.body.append(root)
  app = createApp({ render: () => h(ThemeEditorDialog, { open: false, defaults }) })
  app.use(Quasar, quasarOptions)
  expect(() => app.mount(root)).not.toThrow()
})

it('offers editable hex fields beside the color pickers', async () => {
  window.scrollTo = vi.fn()
  const defaults = reactive({
    light: { primary: '#2563eb' },
    dark: { primary: '#60a5fa' }
  })
  root = document.createElement('div')
  document.body.append(root)
  app = createApp({ render: () => h(ThemeEditorDialog, { open: true, defaults }) })
  app.use(Quasar, quasarOptions)
  app.mount(root)
  await nextTick()
  expect(document.querySelectorAll('input[type="color"]')).toHaveLength(14)
  const primary = Array.from(document.querySelectorAll('input')).find(input => input.placeholder === '#RRGGBB')
  expect(primary.value).toBe('#2563eb')
})
