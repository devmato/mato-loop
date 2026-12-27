// @vitest-environment jsdom
import { createApp, h, nextTick } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import {
  Quasar, QBanner, QBtn, QCard, QCardActions, QCardSection, QCheckbox, QIcon,
  QInput, QRadio, QResizeObserver, QSeparator, QSpace, QTooltip
} from 'quasar'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))
vi.mock('src/features/subagents/SubagentRequestLink.vue', () => ({ default: { render: () => null } }))

const { api } = vi.hoisted(() => ({ api: { post: vi.fn() } }))
vi.mock('src/boot/axios', () => ({ api }))

import QuestionDock from '../src/features/questions/QuestionDock.vue'

let app
let root

afterEach(() => {
  app?.unmount()
  root?.remove()
  vi.clearAllMocks()
})

async function mountDock(request) {
  root = document.createElement('div')
  document.body.append(root)
  app = createApp({ render: () => h(QuestionDock, { request }) })
  app.use(createPinia()).use(Quasar, { components: {
    QBanner, QBtn, QCard, QCardActions, QCardSection, QCheckbox, QIcon,
    QInput, QRadio, QResizeObserver, QSeparator, QSpace, QTooltip
  } })
  app.mount(root)
  await nextTick()
}

it('navigates from the empty composer past custom input without toggling the next question on Enter release', async ({ onTestFinished }) => {
  api.post.mockResolvedValue({ data: { status: 'answered' } })
  const composer = document.createElement('div')
  composer.className = 'chat-composer__input'
  const input = document.createElement('textarea')
  composer.append(input)
  document.body.append(composer)
  onTestFinished(() => composer.remove())
  input.focus()
  await mountDock({
    id: 'choices',
    questions: ['single_choice', 'multiple_choice'].map(type => ({
      id: type, header: type, question: type, type, options: [{ label: 'A' }, { label: 'B' }]
    }))
  })
  async function press(key) {
    for (const type of ['keydown', 'keyup']) {
      document.activeElement.dispatchEvent(new KeyboardEvent(type, {
        bubbles: true, cancelable: true, key, keyCode: key === 'Enter' ? 13 : 0
      }))
      await nextTick()
    }
  }
  await press('2')
  await press('ArrowDown')
  await press('ArrowUp')
  await press('Enter')
  await press('2')
  await press('Enter')
  expect(api.post).toHaveBeenCalledExactlyOnceWith('/questions/choices/answers', {
    answers: { single_choice: ['B'], multiple_choice: ['B'] }
  })
})

it.each(['free_text', 'password'])('preserves earlier %s answers when skipping later questions', async (type) => {
  api.post.mockResolvedValue({ data: { status: 'answered' } })
  await mountDock({
    id: 'question-1',
    questions: ['first', 'second', 'third'].map((id) => ({
      id, header: id, question: id, type,
      ...(type === 'password' ? { one_time: true } : { default_answers: ['Default answer'] })
    }))
  })

  const click = (label) => [...root.querySelectorAll('button')]
    .find((button) => button.textContent === label).click()
  const fill = (value) => {
    const input = root.querySelector('textarea, input')
    input.value = value
    input.dispatchEvent(new Event('input', { bubbles: true }))
  }
  fill('Keep this answer')
  if (type === 'password') {
    root.querySelector('button[aria-label="Eingabe anzeigen"]').click()
    await nextTick()
    expect(root.querySelector('input').type).toBe('text')
  }
  click('Weiter')
  await nextTick()
  if (type === 'password') expect(root.querySelector('input').type).toBe('password')
  fill('Discard this answer')
  click('Überspringen')
  await nextTick()
  click('Überspringen und senden')

  await vi.waitFor(() => expect(api.post).toHaveBeenCalledExactlyOnceWith('/questions/question-1/answers', {
    answers: { first: ['Keep this answer'], second: [], third: [] },
    skipped_question_ids: ['second', 'third']
  }))
})

it('masks password questions, submits exact values, and clears failed drafts', async () => {
  api.post.mockRejectedValue(new Error('network'))
  const request = {
    id: 'question-1',
    questions: [{
      id: 'token',
      header: 'Token',
      question: 'Wie lautet der Token?',
      type: 'password',
      save_proposal: { name: 'GITHUB_TOKEN' }
    }]
  }
  root = document.createElement('div')
  document.body.append(root)
  app = createApp({ render: () => h(QuestionDock, { request }) })
  app.use(createPinia()).use(Quasar, { components: {
    QBanner, QBtn, QCard, QCardActions, QCardSection, QCheckbox, QIcon,
    QInput, QRadio, QResizeObserver, QSeparator, QSpace, QTooltip
  } })
  app.mount(root)
  await nextTick()

  expect(root.textContent).toContain('Secret „GITHUB_TOKEN“')
  expect(root.textContent).toContain('Erst „Fertig“ erlaubt genau diesen Speichervorgang.')
  expect(root.textContent).not.toContain('Für diese Session merken')
  const input = root.querySelector('input[type="password"]')
  expect(input.autocomplete).toBe('new-password')
  input.value = '  exact secret  '
  input.dispatchEvent(new Event('input', { bubbles: true }))
  await nextTick()
  ;[...root.querySelectorAll('button')].find((button) => button.textContent === 'Fertig').click()

  await vi.waitFor(() => expect(api.post).toHaveBeenCalledWith('/questions/question-1/answers', {
    answers: { token: ['  exact secret  '] }
  }))
  await vi.waitFor(() => expect(input.value).toBe(''))

  input.value = 'retry secret'
  input.dispatchEvent(new Event('input', { bubbles: true }))
  ;[...root.querySelectorAll('button')].find((button) => button.textContent.includes('Ablehnen')).click()
  await vi.waitFor(() => expect(api.post).toHaveBeenCalledWith('/questions/question-1/reject'))
  await vi.waitFor(() => expect(input.value).toBe(''))
})

it('submits the chosen name and type only after confirming durable storage', async () => {
  api.post.mockResolvedValue({ data: { status: 'answered' } })
  const request = {
    id: 'question-1',
    questions: [{
      id: 'API_TOKEN', header: 'Token', question: 'Wie lautet der Token?',
      type: 'password', one_time: true, allow_personal_variable_save: true
    }]
  }
  root = document.createElement('div')
  document.body.append(root)
  app = createApp({ render: () => h(QuestionDock, { request }) })
  app.use(createPinia()).use(Quasar, { components: {
    QBanner, QBtn, QCard, QCardActions, QCardSection, QCheckbox, QIcon,
    QInput, QRadio, QResizeObserver, QSeparator, QSpace, QTooltip
  } })
  app.mount(root)

  const checkbox = (text) => [...root.querySelectorAll('[role="checkbox"]')]
    .find((item) => item.textContent.includes(text))
  const fill = (input, value) => {
    input.value = value
    input.dispatchEvent(new Event('input', { bubbles: true }))
  }
  const finish = () => [...root.querySelectorAll('button')]
    .find((button) => button.textContent === 'Fertig').click()
  fill(root.querySelector('input[type="password"]'), 'example value')
  checkbox('Für diese Session merken').click()
  checkbox('Dauerhaft speichern').click()
  await nextTick()
  const name = root.querySelector('input[maxlength="120"]')
  fill(name, '')
  finish()
  expect(api.post).not.toHaveBeenCalled()
  fill(name, 'MY_TOKEN')
  checkbox('Als Secret schützen').click()
  await nextTick()
  finish()

  await vi.waitFor(() => expect(api.post).toHaveBeenCalledExactlyOnceWith('/questions/question-1/answers', {
    answers: { API_TOKEN: ['example value'] },
    save_variables: { API_TOKEN: { name: 'MY_TOKEN', description: '', secret: false } }
  }))
})

it.each([[false, false], [true, false], [true, true]])('submits protected credentials with optional session retention (admin=%s, early=%s)', async (administrator, early) => {
  api.post.mockRejectedValue(new Error('network'))
  const request = {
    id: 'question-1',
    questions: [
      {
        id: 'SSH_USERNAME',
        header: 'Benutzername',
        question: 'Wie lautet der Benutzername?',
        type: 'value',
        one_time: true
      },
      {
        id: 'SSH_PASSWORD',
        header: 'Passwort',
        question: 'Wie lautet das Passwort?',
        type: 'password',
        one_time: true,
        ...(administrator ? { administrator: { agent_id: 'computer-1', alias: 'AI-PC' } } : {})
      }
    ]
  }
  root = document.createElement('div')
  document.body.append(root)
  app = createApp({ render: () => h(QuestionDock, { request }) })
  app.use(createPinia()).use(Quasar, { components: {
    QBanner, QBtn, QCard, QCardActions, QCardSection, QCheckbox, QIcon,
    QInput, QRadio, QResizeObserver, QSeparator, QSpace, QTooltip
  } })
  app.mount(root)
  await nextTick()

  expect(root.textContent).toContain('im laufenden Durchlauf verwendet')
  expect(root.textContent).toContain('Für diese Session merken')
  expect(root.textContent).toContain('nicht dauerhaft gespeichert')
  const username = root.querySelector('input[type="text"]')
  expect(username.autocomplete).toBe('off')
  username.value = '  viktor  '
  username.dispatchEvent(new Event('input', { bubbles: true }))
  const remember = root.querySelector('[role="checkbox"]')
  expect(remember.getAttribute('aria-checked')).toBe('false')
  remember.click()
  ;[...root.querySelectorAll('button')].find((button) => button.textContent.includes('Weiter')).click()
  await nextTick()

  const password = root.querySelector('input[type="password"]')
  expect(root.querySelector('[role="checkbox"]').getAttribute('aria-checked')).toBe('false')
  if (administrator) {
    expect(root.textContent).toContain('Es erteilt keine Aktionsfreigabe.')
    expect(root.textContent).toContain('Für diese Session merken')
    root.querySelector('[role="checkbox"]').click()
  }
  expect(password.autocomplete).toBe('new-password')
  if (early) {
    ;[...root.querySelectorAll('button')].find((button) => button.textContent === 'Zurück').click()
    await nextTick()
  } else {
    password.value = '  exact secret  '
    password.dispatchEvent(new Event('input', { bubbles: true }))
  }
  ;[...root.querySelectorAll('button')].find((button) => button.textContent === 'Fertig').click()

  await vi.waitFor(() => expect(api.post).toHaveBeenCalledWith('/questions/question-1/answers', {
    answers: {
      SSH_USERNAME: ['  viktor  '],
      SSH_PASSWORD: early ? [] : ['  exact secret  ']
    },
    remember_for_session: administrator && !early ? ['SSH_USERNAME', 'SSH_PASSWORD'] : ['SSH_USERNAME']
  }))
  if (early) return
  await vi.waitFor(() => expect(password.value).toBe(''))
  ;[...root.querySelectorAll('button')].find((button) => button.textContent.includes('Zurück')).click()
  await nextTick()
  expect(root.querySelector('input[type="text"]').value).toBe('')
  expect(root.querySelector('[role="checkbox"]').getAttribute('aria-checked')).toBe('true')
})
