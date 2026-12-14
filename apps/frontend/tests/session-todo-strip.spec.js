// @vitest-environment jsdom
import { createApp, h, nextTick, ref } from 'vue'
import { Quasar } from 'quasar'
import { afterEach, expect, it, vi } from 'vitest'
import { quasarOptions } from './quasar-options'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))

import SessionActivityStrip from '../src/features/chat/components/SessionActivityStrip.vue'

let app, root
function mount(todos, backgroundCompaction = ref(false)) {
  root = document.createElement('div')
  document.body.append(root)
  app = createApp({ render: () => h(SessionActivityStrip, { todos: todos.value, backgroundCompaction: backgroundCompaction.value }) })
  app.use(Quasar, quasarOptions)
  app.mount(root)
  return root.querySelector('button')
}

afterEach(() => {
  app?.unmount()
  root?.remove()
})

it('shows a non-interactive activity only while background compaction is running', async () => {
  const running = ref(true)
  expect(mount(ref([]), running)).toBeNull()
  expect(root.querySelector('[role="status"]').textContent).toBe('Kontext wird verdichtet')
  running.value = false
  await nextTick()
  expect(root.querySelector('[role="status"]')).toBeNull()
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
