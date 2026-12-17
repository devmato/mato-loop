// @vitest-environment jsdom
import { createApp, nextTick } from 'vue'
import { Quasar } from 'quasar'
import { afterEach, expect, it, vi } from 'vitest'
import { quasarOptions } from './quasar-options'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))
vi.mock('vue-router', () => ({ useRouter: () => ({ resolve: () => ({ href: '/outlook/connect' }) }) }))
const { confirm } = vi.hoisted(() => ({ confirm: vi.fn() }))
vi.mock('src/composables/confirm', () => ({ useConfirm: () => ({ confirm }) }))

const { office } = vi.hoisted(() => {
  const item = {
    itemId: 'message-1',
    subject: 'Subject',
    body: { getAsync: (_type, callback) => callback({ status: 'succeeded', value: 'Mail text' }) },
    displayReplyFormAsync: vi.fn((_html, callback) => callback({ status: 'succeeded' }))
  }
  return {
    office: {
      AsyncResultStatus: { Succeeded: 'succeeded' },
      CoercionType: { Text: 'text' },
      EventType: { ItemChanged: 'itemChanged' },
      context: {
        requirements: { isSetSupported: () => true },
        mailbox: { item, addHandlerAsync: vi.fn(), removeHandlerAsync: vi.fn() }
      }
    }
  }
})
vi.mock('src/features/outlook/office', async (importOriginal) => ({
  ...await importOriginal(),
  loadOffice: async () => office
}))

import OutlookPane from '../src/features/outlook/OutlookPane.vue'

let app, root
let account = 'account-a'
const originalItem = office.context.mailbox.item
afterEach(() => {
  app?.unmount()
  root?.remove()
  office.context.mailbox.item = originalItem
  account = 'account-a'
  vi.clearAllMocks()
  localStorage.clear()
  vi.unstubAllGlobals()
})

async function mountPane(generate) {
  confirm.mockResolvedValue(true)
  const requests = []
  vi.stubGlobal('fetch', vi.fn(async (path, options) => {
    if (path.endsWith('/models')) return {
      ok: true, status: 200,
      json: async () => ({
        accountId: account,
        models: [
          { id: 'model', name: 'Model', provider: 'Test', supportsTools: true },
          { id: 'writer-model', name: 'Writer model', provider: 'Test', supportsTools: true }
        ],
        defaultId: 'model',
        defaultAgentProfileId: 'default',
        agentProfiles: [{ id: 'default', name: 'Allgemein', modelId: null }, { id: 'writer', name: 'Writer', modelId: 'writer-model' }]
      })
    }
    const request = JSON.parse(options.body)
    requests.push(request)
    const text = await generate(request, requests.length)
    if (typeof text !== 'string') return text
    const data = new TextEncoder().encode(`data: ${JSON.stringify({ result: { text, styleApplied: true } })}\n\n`)
    let read = false
    return {
      ok: true, headers: new Headers({ 'content-type': 'text/event-stream' }),
      body: { getReader: () => ({
        read: async () => read ? { done: true } : (read = true, { value: data, done: false }),
        releaseLock: () => {}
      }) }
    }
  }))
  localStorage.setItem('matoloop.outlook.token', 'test-token')
  root = document.createElement('div')
  document.body.append(root)
  app = createApp(OutlookPane).use(Quasar, quasarOptions)
  app.mount(root)

  const button = (label) => [...root.querySelectorAll('button')].find((item) => item.textContent.trim() === label)
  await vi.waitFor(() => expect(button('Antwortentwurf erstellen')).toBeTruthy())
  return { button, requests }
}

async function editDraft(value) {
  const draft = root.querySelector('textarea')
  draft.value = value
  draft.dispatchEvent(new Event('input', { bubbles: true }))
  await nextTick()
}

it.each([
  ['writer', 'account-a', 'writer', 'writer-model'],
  ['removed', 'account-a', null, 'model'],
  ['writer', null, null, 'model']
])('uses the stored agent profile %s owned by %s or falls back to the default', async (stored, owner, profile, model) => {
  localStorage.setItem('matoloop.outlook.agentProfile', stored)
  if (owner) localStorage.setItem('matoloop.outlook.account', owner)
  const { button, requests } = await mountPane(() => 'Draft')
  button('Antwortentwurf erstellen').click()
  await vi.waitFor(() => expect(requests).toHaveLength(1))
  expect(requests[0]).toMatchObject({ agentProfileId: profile, modelId: model })
})

it('revises and restores the edited draft before opening the reply', async () => {
  const { button, requests } = await mountPane((request) => request.action === 'draft_reply' ? 'Initial draft' : 'Short draft')
  button('Antwortentwurf erstellen').click()
  await vi.waitFor(() => expect(root.querySelector('textarea')?.value).toBe('Initial draft'))
  await editDraft('My edited draft')
  button('Kürzer').click()
  await vi.waitFor(() => expect(root.querySelector('textarea')?.value).toBe('Short draft'))
  expect(requests[1]).toMatchObject({
    action: 'revise_reply', previousDraft: 'My edited draft', replyInstructions: 'Formuliere die Antwort kürzer.',
    allowResearch: false
  })
  button('KI-Änderung rückgängig').click()
  await nextTick()
  expect(root.querySelector('textarea').value).toBe('My edited draft')
  button('In Antwort übernehmen').click()
  await vi.waitFor(() => expect(office.context.mailbox.item.displayReplyFormAsync).toHaveBeenCalledWith(
    'My edited draft', expect.any(Function)
  ))
})

it('keeps an edited draft when a replacement request fails', async () => {
  const { button } = await mountPane((_request, count) => count === 1
    ? 'Initial draft'
    : { ok: false, status: 500, json: async () => ({}) })
  button('Antwortentwurf erstellen').click()
  await vi.waitFor(() => expect(root.querySelector('textarea')?.value).toBe('Initial draft'))
  await editDraft('Keep my edit')
  button('Mail zusammenfassen').click()
  await vi.waitFor(() => expect(root.querySelector('[role="alert"]')).toBeTruthy())
  expect(root.querySelector('textarea').value).toBe('Keep my edit')
})

it('does not replace a draft when the user cancels', async () => {
  const { button, requests } = await mountPane(() => 'Initial draft')
  button('Antwortentwurf erstellen').click()
  await vi.waitFor(() => expect(root.querySelector('textarea')?.value).toBe('Initial draft'))
  await editDraft('Keep my edit')
  confirm.mockResolvedValue(false)
  button('Mail zusammenfassen').click()
  await vi.waitFor(() => expect(confirm).toHaveBeenCalledOnce())
  expect(requests).toHaveLength(1)
  expect(root.querySelector('textarea').value).toBe('Keep my edit')
})

it('restores the draft for its original mail and keeps it accessible after session expiry', async () => {
  const { button } = await mountPane((_request, count) => count === 1
    ? 'Initial draft'
    : { ok: false, status: 401, json: async () => ({}) })
  button('Antwortentwurf erstellen').click()
  await vi.waitFor(() => expect(root.querySelector('textarea')?.value).toBe('Initial draft'))
  await editDraft('Keep my edit')
  const changed = office.context.mailbox.addHandlerAsync.mock.calls[0][1]
  office.context.mailbox.item = { ...originalItem, itemId: 'message-2' }
  changed()
  await nextTick()
  expect(root.querySelector('textarea')).toBeNull()
  office.context.mailbox.item = originalItem
  changed()
  await nextTick()
  expect(root.querySelector('textarea').value).toBe('Keep my edit')
  button('Kürzer').click()
  await vi.waitFor(() => expect(root.textContent).toContain('Die Verbindung zu MatoLoop ist abgelaufen'))
  expect(root.querySelector('textarea').value).toBe('Keep my edit')
})

it.each([
  ['the same', 'account-a', 'Keep my edit'],
  ['another', 'account-b', undefined]
])('keeps a retained draft only after reconnecting %s account', async (_label, nextAccount, draft) => {
  localStorage.setItem('matoloop.outlook.agentProfile', 'writer')
  localStorage.setItem('matoloop.outlook.account', 'account-a')
  const { button, requests } = await mountPane((_request, count) => count === 1
    ? 'Initial draft'
    : { ok: false, status: 401, json: async () => ({}) })
  button('Antwortentwurf erstellen').click()
  await vi.waitFor(() => expect(root.querySelector('textarea')?.value).toBe('Initial draft'))
  await editDraft('Keep my edit')
  button('Kürzer').click()
  await vi.waitFor(() => expect(button('Mit MatoLoop verbinden')).toBeTruthy())

  const handlers = {}
  const dialog = { addEventHandler: (type, handler) => { handlers[type] = handler }, close: vi.fn() }
  office.context.ui = { displayDialogAsync: (_url, _options, callback) => callback({ status: 'succeeded', value: dialog }) }
  office.EventType.DialogMessageReceived = 'dialogMessage'
  office.EventType.DialogEventReceived = 'dialogEvent'
  account = nextAccount
  button('Mit MatoLoop verbinden').click()
  await vi.waitFor(() => expect(handlers.dialogMessage).toBeTruthy())
  await handlers.dialogMessage({ origin: window.location.origin, message: JSON.stringify({ type: 'token', token: 'next-token' }) })
  await vi.waitFor(() => expect(button('Antwortentwurf erstellen')).toBeTruthy())

  expect(root.querySelector('textarea')?.value).toBe(draft)
  expect(localStorage.getItem('matoloop.outlook.agentProfile')).toBe(draft ? 'writer' : null)
  expect(requests).toHaveLength(2)
})
