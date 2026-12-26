// @vitest-environment jsdom
import { createApp, h, nextTick, reactive } from 'vue'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { afterEach, expect, it, vi } from 'vitest'
import { Quasar, Notify, QBanner, QBtn, QExpansionItem, QForm, QIcon, QInput, QItem, QItemLabel, QItemSection, QList, QMenu, QPopupProxy, QScrollArea, QSelect, QSeparator, QSpinner, QToggle, ClosePopup, Ripple } from 'quasar'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))
const mocks = vi.hoisted(() => ({ stores: {}, confirm: vi.fn(async () => true) }))
vi.mock('src/composables/confirm', () => ({ useConfirm: () => ({ confirm: mocks.confirm }) }))
vi.mock('stores/automations', () => ({ useAutomationStore: () => mocks.stores.automations }))
vi.mock('src/features/chat/store', () => ({ useChatStore: () => mocks.stores.chat }))
vi.mock('stores/control-center', () => ({ useControlCenterStore: () => mocks.stores.controlCenter }))
vi.mock('stores/providers', () => ({ useProviderStore: () => ({ selectionOptions: () => [{ label: 'Automation model', value: 'model' }], fetchEffective: vi.fn() }) }))
import AutomationApp from '../src/features/automations/AutomationApp.vue'
import AutomationMenuItems from '../src/features/automations/AutomationMenuItems.vue'
import { scheduleDraft } from '../src/features/automations/schedules'

let app, root
const definition = () => ({
  id: 'automation', executionSessionId: 'session', revision: 4, name: 'Tagesbericht', task: 'Berichte über den Tag.',
  enabled: true, archivedAt: null, schedules: [], effectiveState: { activeRunStatus: null }
})

async function mount(value = definition(), selected = value ? 'automation' : 'new', query = {}, mobile = false) {
  let saved = value ? (Array.isArray(value) ? value : [value]) : []
  const store = reactive({
    items: saved, sessionItems: saved,
    pendingRemovals: new Set(),
    get visibleSessionItems() { return this.sessionItems.filter((item) => !this.pendingRemovals.has(item.id)) },
    fetchForSession: vi.fn(async () => { store.sessionItems = saved; return saved }),
    fetchAutomation: vi.fn(async (id) => saved.find((item) => item.id === id)),
    createAutomation: vi.fn(async (payload) => { const item = { ...definition(), ...payload }; saved = [...saved, item]; store.items = saved; store.sessionItems = saved; return item }),
    updateAutomation: vi.fn(async (id, payload) => { const item = { ...saved.find((item) => item.id === id), ...payload, revision: payload.expectedRevision + 1 }; saved = saved.map((value) => value.id === id ? item : value); store.items = saved; store.sessionItems = saved; return item }),
    deleteAutomation: vi.fn(async (id) => { saved = saved.filter((item) => item.id !== id); store.items = saved; store.sessionItems = saved; return true }),
    runNow: vi.fn(async () => ({ id: 'run', status: 'queued' })),
    fetchRuns: vi.fn(),
    fetchRun: vi.fn(async () => ({ id: 'run', status: 'completed', trigger: 'manual', messageId: 'message', definition: {} }))
  })
  mocks.stores = {
    automations: store,
    chat: reactive({ current: { id: 'session', title: 'Meine Session' }, running: false }),
    controlCenter: reactive({ sessionId: 'session', open: true, activeAppId: 'automation', activeContentId: 'automation', ensureApp: vi.fn(), setOpen: vi.fn() })
  }
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/', name: 'chat', component: AutomationApp }
  ] })
  await router.push({ name: 'chat', query: { session: 'session', ...(selected ? { automation: selected } : {}), ...query } })
  root = document.createElement('div'); document.body.append(root)
  let page
  app = createApp({ render: () => [
    h('aside', [h(AutomationMenuItems, { automation: definition() })]),
    h(RouterView, null, { default: ({ Component }) => h(Component, { ref: (value) => { if (value) page = value.$.setupState } }) })
  ] })
  app.use(router).use(Quasar, { components: { QBanner, QBtn, QExpansionItem, QForm, QIcon, QInput, QItem, QItemLabel, QItemSection, QList, QMenu, QPopupProxy, QScrollArea, QSelect, QSeparator, QSpinner, QToggle }, directives: { ClosePopup, Ripple }, plugins: { Notify } })
  app.config.globalProperties.$q.notify = vi.fn()
  app.config.globalProperties.$q.screen.lt.md = mobile
  const restoreSplit = vi.fn()
  app.provide('controlCenterLayout', { restoreSplit })
  app.mount(root)
  await vi.waitFor(() => expect(page?.savedDraft).toBeTruthy())
  return { page, store, router, restoreSplit }
}

afterEach(() => { app?.unmount(); root?.remove(); vi.restoreAllMocks(); mocks.confirm.mockClear() })

async function selectOption(label, text) {
  root.querySelector(`[role="combobox"][aria-label="${label}"]`).click()
  const option = await vi.waitUntil(() => [...document.querySelectorAll('[role="option"]')].find(item => item.textContent.includes(text)))
  option.click()
  await nextTick()
}

it('defers hidden overview reads until opening the app in the latest session', async () => {
  const { store } = await mount(null, null)
  store.fetchForSession.mockClear()
  const center = mocks.stores.controlCenter
  center.open = false
  center.sessionId = 'intermediate'
  await nextTick()
  center.sessionId = 'other'
  await nextTick()
  center.open = true
  await vi.waitFor(() => expect(store.fetchForSession.mock.calls).toEqual([['other']]))
})

it('retains an edited automation when hiding and reopening the app', async () => {
  const { page, store } = await mount()
  page.form.task = 'Unsaved edit'
  mocks.stores.controlCenter.open = false
  await nextTick()
  mocks.stores.controlCenter.open = true
  await nextTick()
  expect([page.form.task, store.fetchForSession.mock.calls.length]).toEqual(['Unsaved edit', 1])
})

it('creates an automation in the current session with agent-decided notifications by default', async () => {
  const { page, store } = await mount(null)
  page.form.name = 'Meine Session'
  page.form.task = 'Prüfe die Aufgabe.'
  await page.save()
  expect(store.createAutomation).toHaveBeenCalledWith({
    name: 'Meine Session', task: 'Prüfe die Aufgabe.', sessionId: 'session',
    enabled: true, schedules: [], action: 'agent', overlap: 'skip', notificationMode: 'agent', modelId: null
  })
})

it('uses a single action for all triggers and hides agent options for notifications', async () => {
  const { page, store } = await mount()
  page.optionsOpen = true
  await nextTick()
  await selectOption('Bei Überschneidungen', 'Zusammenfassen')
  await selectOption('Aktion', 'Nur benachrichtigen')
  expect(root.querySelector('textarea').maxLength).toBe(4000)
  expect(root.textContent).not.toContain('Bei Überschneidungen')
  expect(root.textContent).not.toContain('Ausführungsmodell')
  page.form.name = 'Pause'
  page.form.task = 'Zeit zum Aufstehen.'
  await page.save()
  expect(store.updateAutomation).toHaveBeenCalledWith('automation', expect.objectContaining({
    name: 'Pause', task: 'Zeit zum Aufstehen.', action: 'notify', overlap: 'merge', modelId: null
  }))
})

it('validates schedules and preserves existing one-time timestamps', async () => {
  const { page, store } = await mount()
  page.addSchedule()
  page.form.schedules[0].timezone = 'Invalid/Zone'
  await page.save()
  expect(store.updateAutomation).not.toHaveBeenCalled()
  page.form.schedules[0].timezone = 'UTC'
  page.form.schedules.push(scheduleDraft({ runAt: '2027-02-03T11:12:43.123456+01:00', enabled: false }))
  await page.save()
  expect(store.updateAutomation).toHaveBeenCalledWith('automation', expect.objectContaining({
    expectedRevision: 4, schedules: [
      { cron: '0 8 * * *', timezone: 'UTC', validUntil: null, enabled: true },
      { runAt: '2027-02-03T11:12:43.123456+01:00', enabled: false }
    ]
  }))
})

it('preserves action, overlap and notification mode when pausing and changing the model override', async () => {
  const settings = { action: 'agent', overlap: 'queue', notificationMode: 'always' }
  const { page, store } = await mount({ ...definition(), modelId: 'model', ...settings })
  await page.toggleEnabled()
  expect(store.updateAutomation).toHaveBeenLastCalledWith('automation', expect.objectContaining({ modelId: 'model', ...settings }))
  page.form.modelId = null
  await page.save()
  expect(store.updateAutomation).toHaveBeenLastCalledWith('automation', expect.objectContaining({ modelId: null, ...settings }))
  page.form.modelId = 'model'
  await page.save()
  expect(store.updateAutomation).toHaveBeenLastCalledWith('automation', expect.objectContaining({ modelId: 'model' }))
})

it('disables manual start until a replacement for the private model is selected', async () => {
  await mount({ ...definition(), enabled: false, modelSelectionRequired: true })
  const start = [...root.querySelectorAll('button')].find((button) => button.textContent.includes('Jetzt ausführen'))
  expect(start?.disabled).toBe(true)
})

it('uses the latest blocking flag rather than treating parked work as busy, with a legacy fallback', async () => {
  const { page, store } = await mount({ ...definition(), effectiveState: { activeRunStatus: 'waiting_input' } })
  const start = [...root.querySelectorAll('button')].find(button => button.textContent.includes('Jetzt ausführen'))
  expect(start.disabled).toBe(true)
  store.items = [{ ...definition(), effectiveState: { activeRunStatus: 'waiting_input', startBlocked: false } }]
  await nextTick()
  start.click()
  await nextTick()
  store.items = [{ ...definition(), effectiveState: { activeRunStatus: null, startBlocked: true } }]
  await page.runNow()
  expect(store.runNow.mock.calls).toEqual([['automation', 4]])
})

it('saves the selected notification mode through the automation form', async () => {
  const { page, store } = await mount()
  await selectOption('Benachrichtigung', 'Nur bei Fehlern')
  await page.save()
  expect(store.updateAutomation).toHaveBeenCalledWith('automation', expect.objectContaining({ notificationMode: 'errors_only' }))
})

it('preserves dirty inputs on status updates and refuses an unsaved manual start', async () => {
  const { page, store } = await mount()
  page.form.task = 'Entwurf'
  store.items = [{ ...definition(), revision: 5, effectiveState: { activeRunStatus: 'running' } }]
  await page.runNow()
  await page.save()
  expect(page.form.task).toBe('Entwurf')
  expect(store.runNow).not.toHaveBeenCalled()
  expect(store.updateAutomation).not.toHaveBeenCalled()
})

it('keeps opening schedule options separate from editing the saved task', async () => {
  const value = { ...definition(), schedules: [{ cron: '0 8 * * *', timezone: 'UTC', enabled: true }] }
  const { page } = await mount(value)
  page.form.schedules[0].advanced = true
  expect(page.dirty).toBe(false)
})

it('restores the pause state when saving fails', async () => {
  const { page, store } = await mount()
  store.updateAutomation.mockRejectedValueOnce(new Error('failure'))
  await page.toggleEnabled()
  expect(page.form.enabled).toBe(true)
})

it('lists multiple automations and keeps the other one when removing an entry', async () => {
  const values = [definition(), { ...definition(), id: 'second', name: 'Wochenbericht' }]
  const { page, store } = await mount(values, null)
  expect(root.querySelector('form')).toBeNull()
  expect(root.textContent).toContain('Tagesbericht')
  expect(root.textContent).toContain('Wochenbericht')
  await page.remove(values[0])
  expect(store.sessionItems.map((item) => item.id)).toEqual(['second'])
})

it('keeps schedules collapsed and opens only the selected one', async () => {
  const { page } = await mount({ ...definition(), schedules: [
    { cron: '0 18 26 8 *', timezone: 'UTC', enabled: false },
    { cron: '15 17 26 8 *', timezone: 'UTC', enabled: false }
  ] })
  expect(root.textContent).toContain('Jährlich am 26. August um 18:00 Uhr')
  expect(root.textContent).not.toContain('Cron')
  expect(page.expandedSchedule).toBeNull()
  page.expandedSchedule = 1
  await nextTick()
  expect([...root.querySelectorAll('.q-expansion-item--expanded')].filter((item) => item.textContent.includes('Wann?'))).toHaveLength(1)
})

it('keeps an edited automation open when discarding changes is declined', async () => {
  const { page, router } = await mount([definition(), { ...definition(), id: 'second' }])
  page.form.task = 'Entwurf'
  mocks.confirm.mockResolvedValueOnce(false)
  await page.select('second')
  expect(router.currentRoute.value.query.automation).toBe('automation')
})

it('removes the automation without navigating away from its session', async () => {
  const { page, store, router } = await mount()
  await page.remove()
  expect(store.deleteAutomation).toHaveBeenCalledWith('automation', 4)
  expect(router.currentRoute.value.query.session).toBe('session')
})

it('authorizes sidebar deletion before the request and only drops the draft after success', async () => {
  const { page, store, router } = await mount(definition(), 'automation', { project: 'project' })
  page.form.task = 'Entwurf'
  const clickDelete = () => root.querySelector('aside .text-negative').click()
  mocks.confirm.mockResolvedValueOnce(true).mockResolvedValueOnce(false)
  clickDelete()
  await vi.waitFor(() => expect(mocks.confirm).toHaveBeenCalledTimes(2))
  expect(store.deleteAutomation).not.toHaveBeenCalled()

  let rejectDelete
  store.deleteAutomation.mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectDelete = reject }))
  clickDelete()
  await vi.waitFor(() => expect(store.deleteAutomation).toHaveBeenCalledOnce())
  expect([router.currentRoute.value.query.automation, page.form.task]).toEqual(['automation', 'Entwurf'])
  rejectDelete(new Error('automation.changed'))
  await vi.waitFor(() => expect(page.saving).toBe(false))
  expect([router.currentRoute.value.query.automation, page.form.task]).toEqual(['automation', 'Entwurf'])

  clickDelete()
  await vi.waitFor(() => expect(router.currentRoute.value.query).toEqual({ project: 'project', session: 'session' }))
  expect(mocks.confirm).toHaveBeenCalledTimes(6)
})

it('leaves an automation reopened before its pending deletion completes', async () => {
  const { page, store, router } = await mount()
  const remove = store.deleteAutomation.getMockImplementation()
  let finish
  store.deleteAutomation.mockImplementationOnce(async (id) => {
    await new Promise((resolve) => { finish = resolve })
    await remove(id)
  })
  const deleting = store.deleteAutomation('automation', 4)
  await page.select(null)
  await page.select('automation')
  await vi.waitFor(() => expect(page.definition?.id).toBe('automation'))
  finish()
  await deleting
  await vi.waitFor(() => expect(router.currentRoute.value.query).toEqual({ session: 'session' }))
})

it.each([['completed', false], ['failed', true]])('opens the last %s run at its original session message (mobile=%s)', async (status, mobile) => {
  const { router, restoreSplit } = await mount({ ...definition(), lastRun: {
    id: 'run', status, startedAt: '2026-10-06T14:32:00Z', messageId: 'message'
  } }, 'automation', {}, mobile)
  const reveal = mobile ? mocks.stores.controlCenter.setOpen : restoreSplit
  const unused = mobile ? restoreSplit : mocks.stores.controlCenter.setOpen
  const button = [...root.querySelectorAll('button')].find((item) => item.textContent.includes('Letzter Lauf:'))
  expect(button.textContent).toContain(status === 'failed' ? 'Fehlgeschlagen' : 'Abgeschlossen')
  expect(root.textContent).not.toContain('Bisherige Ausführungen')
  button.click()
  await vi.waitFor(() => expect(router.currentRoute.value.query).toEqual({ session: 'session', message: 'message' }))
  await vi.waitFor(() => expect(reveal).toHaveBeenCalledExactlyOnceWith(...(mobile ? [false] : [])))
  await vi.waitFor(() => expect([...root.querySelectorAll('button')].some((item) => item.textContent.includes('Letzter Lauf:'))).toBe(true))
  const repeatedButton = [...root.querySelectorAll('button')].find((item) => item.textContent.includes('Letzter Lauf:'))
  repeatedButton.click()
  await vi.waitFor(() => expect(reveal).toHaveBeenCalledTimes(2))
  expect(unused).not.toHaveBeenCalled()
})

it('loads one compact history on demand, pages, refreshes and opens messages without fetching run details', async () => {
  const { store, router } = await mount()
  const first = { page: 1, hasMore: true, items: [
    { id: 'one', trigger: 'manual', status: 'completed', directNotification: true },
    { id: 'two', trigger: 'webhook', status: 'skipped', merged: true },
    { id: 'three', trigger: 'scheduled', status: 'completed', messageId: 'result' }
  ] }
  store.fetchRuns.mockResolvedValue(first).mockResolvedValueOnce(first).mockResolvedValueOnce({ page: 2, hasMore: false, items: [
    { id: 'four', trigger: 'agent_response', status: 'completed' }, { id: 'five', trigger: 'agent_error', status: 'failed' }
  ] })
  expect(store.fetchRuns).not.toHaveBeenCalled()
  const control = label => [...root.querySelectorAll('button, .q-expansion-item [aria-expanded]')].find(el => el.textContent.includes(label))
  control('Verlauf').click()
  await vi.waitFor(() => expect(root.textContent).toContain('Manuell · Direktbenachrichtigung · Abgeschlossen'))
  expect(root.textContent).toContain('Webhook · Zusammengefasst')
  expect(root.querySelectorAll('[aria-label="Im Chat öffnen"]')).toHaveLength(1)
  control('Ältere').click()
  await vi.waitFor(() => expect(root.textContent).toContain('Agentenfehler · Fehlgeschlagen'))
  expect(root.textContent).toContain('Agentenantwort · Abgeschlossen')
  expect(control('Ältere')).toBeUndefined()
  control('Aktualisieren').click()
  await vi.waitFor(() => expect(root.textContent).toContain('Zeitplan · Abgeschlossen'))
  expect(store.fetchRuns.mock.calls).toEqual([['automation', 1], ['automation', 2], ['automation', 1]])
  root.querySelector('[aria-label="Im Chat öffnen"]').click()
  await vi.waitFor(() => expect(router.currentRoute.value.query).toEqual({ session: 'session', message: 'result' }))
  expect(store.fetchRun).not.toHaveBeenCalled()
})

it('ignores a late history page after switching automations', async () => {
  const { page, store } = await mount([definition(), { ...definition(), id: 'other' }])
  let resolve
  store.fetchRuns.mockReturnValueOnce(new Promise(done => { resolve = done })).mockResolvedValue({ page: 1, items: [] })
  page.historyOpen = true
  await vi.waitFor(() => expect(store.fetchRuns).toHaveBeenCalledOnce())
  await page.select('other')
  await vi.waitFor(() => expect(page.definition?.id).toBe('other'))
  page.historyOpen = true
  await vi.waitFor(() => expect(root.textContent).toContain('Noch keine Einträge.'))
  resolve({ page: 1, items: [{ id: 'old', trigger: 'webhook', status: 'failed' }] })
  await Promise.resolve()
  await nextTick()
  expect(root.textContent).toContain('Noch keine Einträge.')
})

it('resolves an old session-bound run link to its message', async () => {
  const { router } = await mount(definition(), 'automation', { run: 'run' })
  await vi.waitFor(() => expect(router.currentRoute.value.query).toEqual({ session: 'session', message: 'message' }))
})
