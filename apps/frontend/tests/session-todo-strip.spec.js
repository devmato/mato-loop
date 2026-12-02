// @vitest-environment jsdom
import { createApp, h, nextTick, ref } from 'vue'
import { Quasar, QBtn, QCard, QIcon, QLinearProgress } from 'quasar'
import { afterEach, expect, it, vi } from 'vitest'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))

import SessionActivityStrip from '../src/features/chat/components/SessionActivityStrip.vue'

let app, root
function mount(todos) {
  root = document.createElement('div')
  document.body.append(root)
  app = createApp({ render: () => h(SessionActivityStrip, { todos: todos.value }) })
  app.use(Quasar, { components: { QBtn, QCard, QIcon, QLinearProgress } })
  app.mount(root)
  return root.querySelector('button')
}

afterEach(() => {
  app?.unmount()
  root?.remove()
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
  expect(chip.getAttribute('aria-label')).toBe('Aufgaben · Umsetzen · 2 von 4 erledigt')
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

it('keeps progress and the current step on the chip while the card is closed', async () => {
  const todos = ref([{ content: 'Prüfen', status: 'pending' }])
  const chip = mount(todos)
  expect(chip.textContent).toContain('0/1')
  expect(chip.getAttribute('aria-expanded')).toBe('false')
  expect(root.querySelector('[role="list"]')).toBeNull()

  todos.value = [{ content: 'Umsetzen', status: 'in_progress' }]
  await nextTick()
  expect(chip.textContent).toContain('Umsetzen')
  expect(root.querySelector('[role="progressbar"]')).toBeNull()

  chip.click()
  await nextTick()
  expect(root.querySelector('[role="list"]')?.textContent).toContain('Umsetzen')
  chip.click()
  await nextTick()
  expect(root.querySelector('[role="list"]')).toBeNull()
})
