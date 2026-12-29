// @vitest-environment jsdom
import { createApp, h, nextTick, ref } from 'vue'
import { createPinia } from 'pinia'
import { Quasar } from 'quasar'
import { afterEach, expect, it, vi } from 'vitest'
import { quasarOptions } from './quasar-options'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))

import SessionActivityStrip from '../src/features/chat/components/SessionActivityStrip.vue'

let app, root
function mount(todos, backgroundCompaction = ref(null), wakeup = ref(null)) {
  root = document.createElement('div')
  document.body.append(root)
  app = createApp({ render: () => h(SessionActivityStrip, {
    todos: todos.value, backgroundCompaction: backgroundCompaction.value, wakeup: wakeup.value
  }) })
  app.use(createPinia())
  app.use(Quasar, quasarOptions)
  app.mount(root)
  return root.querySelector('button')
}

afterEach(() => {
  app?.unmount()
  root?.remove()
  vi.useRealTimers()
})

it('counts down a standalone wakeup and closes its details when the run resumes', async () => {
  vi.useFakeTimers()
  const wakeup = ref({ id: 'one', dueAt: new Date(Date.now() + 60000).toISOString(), reason: 'Status prüfen' })
  const chip = mount(ref([]), undefined, wakeup)
  expect(chip.getAttribute('aria-label')).toBe('Wartet · 01:00')
  vi.advanceTimersByTime(1000)
  chip.click()
  await nextTick()
  expect(chip.querySelector('[role="timer"]').textContent).toBe('00:59')
  expect(document.getElementById(chip.getAttribute('aria-controls')).textContent).toContain('Status prüfen')
  wakeup.value = null
  await nextTick()
  expect(root.querySelector('.session-activity')).toBeNull()
})

it('keeps the live compaction preview updated and hides it when the draft is ready', async () => {
  const preview = ref({ content: '', ready: false })
  const taskChip = mount(ref([{ content: 'Prüfen', status: 'pending' }]), preview)
  const chip = root.querySelector('[aria-label="Kontextverdichtung läuft"]')
  expect(chip.querySelector('.q-icon')?.textContent).toBe('compress')
  chip.click()
  await nextTick()
  const panel = document.getElementById(chip.getAttribute('aria-controls'))
  expect(panel.textContent).toBe('Warte auf Zusammenfassung …')
  preview.value = { content: 'Zwischenstand', ready: false }
  await nextTick()
  expect(panel.textContent).toBe('Zwischenstand')
  preview.value = { content: 'Zusammenfassung', ready: true }
  await nextTick()
  expect([...root.querySelectorAll('button, [role="region"]')]).toEqual([taskChip])
})

it('shows every task and updates progress as tasks change', async () => {
  const todos = ref([
    { content: 'Regeln prüfen', status: 'pending' },
    { content: 'Analysieren', status: 'completed' },
    { content: 'Plan speichern', status: 'completed' },
    { content: 'Umsetzen', status: 'in_progress' }
  ])
  const chip = mount(todos)
  chip.click()
  await nextTick()

  expect(root.querySelectorAll('[role="listitem"]')).toHaveLength(4)
  expect(chip.getAttribute('aria-label')).toBe('Aufgaben · 2 von 4 erledigt')
  expect(root.querySelector('[role="progressbar"]').getAttribute('aria-valuenow')).toBe('0.5')

  todos.value = todos.value.map(todo => ({ ...todo, status: 'completed' }))
  await nextTick()
  expect(chip.getAttribute('aria-label')).toBe('Aufgaben · 4 von 4 erledigt')
  expect(root.querySelector('[role="progressbar"]').getAttribute('aria-valuenow')).toBe('1')
  expect(root.querySelector('.text-positive')).not.toBeNull()

  todos.value = []
  await nextTick()
  expect(root.querySelector('.session-activity')).toBeNull()
})

it('keeps progress on the chip and shows the task title only in the details', async () => {
  const todos = ref([{ content: 'Prüfen', status: 'pending' }])
  const chip = mount(todos)
  expect(chip.textContent).toContain('0/1')
  expect(chip.getAttribute('aria-expanded')).toBe('false')
  expect(root.querySelector('[role="list"]')).toBeNull()

  todos.value = [{ content: 'Umsetzen', status: 'in_progress' }]
  await nextTick()
  expect(chip.textContent).not.toContain('Umsetzen')
  expect(root.querySelector('[role="progressbar"]')).toBeNull()

  chip.click()
  await nextTick()
  expect(root.querySelector('[role="list"]')?.textContent).toContain('Umsetzen')
  chip.click()
  await nextTick()
  expect(root.querySelector('[role="list"]')).toBeNull()
})
