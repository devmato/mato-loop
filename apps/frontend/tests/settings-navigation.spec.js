// @vitest-environment jsdom
import { createApp, h, nextTick } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { Dialog, Notify, Quasar, QLayout, QPageContainer } from 'quasar'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { quasarOptions } from './quasar-options'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))
vi.mock('#q-app/wrappers', () => ({ defineRouter: (factory) => factory }))
vi.mock('src/boot/axios', () => ({ api: { get: vi.fn(), patch: vi.fn(), post: vi.fn(), put: vi.fn() } }))
vi.mock('../src/router/routes', async (importOriginal) => {
  const original = await importOriginal()
  const stub = (records) => records.map((record) => ({
    ...record,
    component: { render: () => null },
    ...(record.children ? { children: stub(record.children) } : {})
  }))
  return { ...original, default: stub(original.default) }
})

import createAppRouter from '../src/router/index'
import Page from '../src/features/settings/SettingsPage.vue'
import InstanceLimitsPage from '../src/features/settings/InstanceLimitsPage.vue'
import { INSTANCE_LIMIT_DEFAULTS } from 'stores/instance-limits'
import MemoryPage from '../src/features/memory/MemorySettingsPage.vue'
import SkillSettingsPage from '../src/features/skills/SkillSettingsPage.vue'
import { adminRoutes, settingsRoutes } from '../src/features/settings/routes'
import { api } from 'src/boot/axios'
import { useAuthStore } from '../src/stores/auth'
import { useUsersStore } from 'stores/users'

let app, root, pinia
beforeEach(() => {
  vi.stubEnv('SERVER', 'true')
  vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
  pinia = createPinia()
  setActivePinia(pinia)
  Object.assign(useAuthStore(), { statusLoaded: true, authenticated: true })
})
afterEach(() => {
  app?.unmount()
  root?.remove()
  vi.clearAllMocks()
  vi.restoreAllMocks()
  vi.unstubAllEnvs()
})

it.each([true, false])('marks only the initial chat navigation as restoration (already authenticated: %s)', async (authenticated) => {
  const auth = useAuthStore()
  auth.authenticated = authenticated
  const router = createAppRouter()
  await router.push('/?session=restored')
  if (!authenticated) {
    auth.authenticated = true
    await router.replace(router.currentRoute.value.query.redirect)
  }
  const initial = router.currentRoute.value.meta.restoreSessionTabs
  await router.push('/archive')
  await router.push('/?session=opened')
  expect([initial, router.currentRoute.value.meta.restoreSessionTabs]).toEqual([true, undefined])
})

it('saves zero as a disabled integration overview, not an empty limit', async () => {
  api.get.mockResolvedValueOnce({ data: { ...INSTANCE_LIMIT_DEFAULTS, maxIntegrationOverviewCharacters: 123 } })
  api.put.mockImplementationOnce(async (_, data) => ({ data }))
  root = document.createElement('div')
  document.body.append(root)
  app = createApp(InstanceLimitsPage)
  app.use(pinia).use(Quasar, { ...quasarOptions, plugins: { Notify } })
  app.mount(root)
  const input = root.querySelector('input[name="maxIntegrationOverviewCharacters"]')
  await vi.waitFor(() => expect(input.value).toBe('123'))
  input.value = '0'
  input.dispatchEvent(new Event('input', { bubbles: true }))
  await nextTick()
  root.querySelector('button').click()
  await vi.waitFor(() => expect(api.put).toHaveBeenCalledWith('/instance-limits',
    expect.objectContaining({ maxIntegrationOverviewCharacters: 0 })))
})

it('uses group permissions for provider navigation without a separate policy request', async () => {
  useAuthStore().groupPermissions = { personalProviders: true }
  const router = createAppRouter()
  await router.push('/settings')
  expect(router.currentRoute.value.name).toBe('settings-personalization')
  root = document.createElement('div')
  document.body.append(root)
  app = createApp({ render: () => h(QLayout, () => h(QPageContainer, () => h(Page))) })
  app.use(pinia).use(router).use(Quasar, quasarOptions)
  app.mount(root)
  const providerLink = () => root.querySelector('a[href="/settings/providers"]')
  await router.push('/settings/model-defaults')
  await nextTick()
  expect(providerLink()).not.toBeNull()
  expect(root.querySelectorAll('main header + [role="tablist"][aria-label="Modelle & Nutzung"] [role="tab"] .q-icon')).toHaveLength(3)
  await router.push('/settings/providers')
  expect(router.currentRoute.value.name).toBe('settings-providers')

  expect(api.get).not.toHaveBeenCalled()
})

it('does not undo a confirmed membership change when an earlier load finishes last', async () => {
  const users = useUsersStore()
  const old = Promise.withResolvers()
  const member = { id: 'one', groupId: 'team' }
  api.get.mockImplementationOnce(() => old.promise).mockImplementation(async url => ({
    data: url === '/users' ? { items: [member] } : { groups: [] }
  }))
  api.patch.mockResolvedValueOnce({ data: member })
  const pending = users.fetchAll()
  await users.update(member.id, { group_id: 'team' })
  old.resolve({ data: { items: [{ id: 'one', groupId: 'user' }] } })
  await pending
  expect(users.items).toEqual([member])
})

it('links the group editor back to the list and saves against the latest confirmed permissions', async () => {
  useAuthStore().isAdmin = true
  const resources = { providers: [], profiles: [], integrations: [] }
  let name = 'Previous'
  api.get.mockImplementation(async url => ({ data: url === '/users' ? { items: [] } : {
    groups: [{ id: 'user', name, permissions: resources }], resources
  } }))
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/admin', component: Page, props: { admin: true }, children: adminRoutes }
  ] })
  await router.push('/admin/groups')
  root = document.body.appendChild(document.createElement('div'))
  app = createApp({ render: () => h(QLayout, () => h(QPageContainer, () => h(RouterView))) })
  app.use(pinia).use(router).use(Quasar, { ...quasarOptions, plugins: { Notify } })
  app.mount(root)
  await vi.waitUntil(() => root.textContent.includes('Previous'))
  name = 'User'
  await router.push('/admin/groups/user')
  const path = await vi.waitUntil(() => root.querySelector('nav[aria-label="Seitenpfad"]'))
  expect([...path.querySelectorAll('a, [aria-current="page"]')].map(el => [el.textContent, el.getAttribute('href')])).toEqual([
    ['Gruppen', '/admin/groups'], ['User', null]
  ])
  expect(root.querySelectorAll('[role="tablist"]')).toHaveLength(1)
  expect(root.querySelector('a[href="/admin/agents?tab=integrations&groupId=user"]').textContent).toContain('Rechteübersicht öffnen')
  api.put.mockImplementationOnce(async (_, { name, permissions }) => ({ data: { id: 'user', name, permissions } }))
  ;[...root.querySelectorAll('.q-expansion-item .q-item')].find(item => item.textContent.includes('Arbeitsbereich')).click()
  const templates = await vi.waitUntil(() => [...root.querySelectorAll('[role="switch"]')].find(item => item.textContent.includes('Eigene Sessionvorlagen')))
  templates.click()
  await nextTick()
  const save = [...root.querySelectorAll('button')].find(item => item.textContent.includes('Speichern'))
  save.click()
  await vi.waitFor(() => expect(api.put).toHaveBeenCalledWith('/users/groups/user', {
    expected: { name, permissions: resources }, name, permissions: expect.objectContaining({ sessionTemplates: true })
  }))
  api.put.mockRejectedValueOnce({ response: { status: 409, data: { error: { code: 'group.changed' } } } })
  templates.click()
  await nextTick()
  save.click()
  await vi.waitFor(() => expect(api.put).toHaveBeenCalledTimes(2))
  expect(api.put.mock.calls[1][1].expected).toEqual({ name, permissions: api.put.mock.calls[0][1].permissions })
  expect(save.disabled).toBe(false)
  expect(templates.getAttribute('aria-checked')).toBe('false')
})

it('opens the first allowed page and omits tabs with no alternatives', async () => {
  useAuthStore().groupPermissions = { modelDefaults: false, personalProviders: false, personalProfiles: false, skills: false }
  const router = createAppRouter()
  await router.push('/settings/token-usage')
  root = document.createElement('div')
  document.body.append(root)
  app = createApp({ render: () => h(QLayout, () => h(QPageContainer, () => h(Page))) })
  app.use(pinia).use(router).use(Quasar, quasarOptions)
  app.mount(root)
  expect(root.querySelector('nav a[href="/settings/token-usage"]').textContent).toContain('Modelle & Nutzung')
  expect(root.querySelector('nav a[href="/settings/session-templates"]').textContent).toContain('Agenten')
  expect(root.querySelector('[role="tab"]')).toBeNull()
})

it.each(['providers', 'session-templates'])('blocks direct navigation to %s without group permission', async (path) => {
  useAuthStore().groupPermissions = { personalProviders: false, sessionTemplates: false }
  const router = createAppRouter()
  await router.push(`/settings/${path}`)
  expect(router.currentRoute.value.name).toBe('settings-personalization')
})

it('lets a non-admin confirm a reset of only the displayed personal skill revision', async () => {
  const skill = { id: 'one', name: 'forgejo-repo-ops', scope: 'personal', enabled: true, isDefault: true, modified: true, revision: 'a'.repeat(64) }
  api.get.mockResolvedValue({ data: { items: [skill] } })
  api.post.mockImplementation(async () => ({ data: { ...skill, modified: false } }))
  const route = settingsRoutes.find(item => item.name === 'settings-skills')
  const router = createRouter({ history: createMemoryHistory(), routes: [{ ...route, path: '/skills', component: SkillSettingsPage }] })
  await router.push('/skills')
  root = document.createElement('div')
  document.body.append(root)
  app = createApp(RouterView)
  app.use(pinia).use(router).use(Quasar, { ...quasarOptions, plugins: { Dialog, Notify } })
  app.mount(root)
  await vi.waitFor(() => expect(root.textContent).toContain('Abweichende Fassung'))
  root.querySelector('[aria-label="Weitere Aktionen für forgejo-repo-ops"]').click()
  const reset = await vi.waitUntil(() => document.querySelector('.q-menu .q-item'))
  reset.click()
  const submit = await vi.waitUntil(() => [...document.querySelectorAll('.q-dialog button')].find(button => button.textContent.includes('Zurücksetzen')))
  expect(api.post).not.toHaveBeenCalled()
  submit.click()
  await vi.waitFor(() => expect(api.post).toHaveBeenCalledWith('/skills/one/reset', null, { params: { scope: 'personal', expected_revision: skill.revision } }))
})

it('keeps Memory tabs visible on run pages and lets the active processing tab return home', async () => {
  api.get.mockResolvedValue({ data: { items: [], total: 0, offset: 0, limit: 20 } })
  const memoryRoute = settingsRoutes.find((route) => route.name === 'settings-memory')
  const router = createRouter({ history: createMemoryHistory(), routes: [{
    ...memoryRoute, path: '/settings/memory', component: MemoryPage,
    children: memoryRoute.children.map((route) => ({ ...route, component: { render: () => null } }))
  }] })
  await router.push('/settings/memory/dream-runs/run-1')
  root = document.createElement('div')
  document.body.append(root)
  app = createApp({ render: () => h(QLayout, () => h(QPageContainer, () => h(RouterView))) })
  app.use(pinia).use(router).use(Quasar, quasarOptions)
  app.mount(root)
  await vi.waitFor(() => expect(root.querySelector('.memory-tabs')).not.toBeNull())
  const states = [root.querySelector('.memory-tabs [aria-selected="true"]')?.textContent]
  root.querySelector('.memory-tabs [aria-selected="true"]').click()
  await vi.waitFor(() => expect(router.currentRoute.value.name).toBe('settings-memory'))
  states.push(router.currentRoute.value.query.tab)
  await router.push('/settings/memory/dream-runs')
  await nextTick()
  states.push(root.querySelector('.memory-tabs [aria-selected="true"]')?.textContent)
  const memoriesTab = [...root.querySelectorAll('.memory-tabs [role="tab"]')].find((tab) => tab.textContent.includes('Erinnerungen'))
  memoriesTab.click()
  await vi.waitFor(() => expect(router.currentRoute.value.query.tab).toBe('memories'))
  await router.push('/settings/memory')
  await nextTick()
  states.push(root.querySelector('.memory-tabs [aria-selected="true"]')?.textContent)
  expect(states).toEqual(['syncVerarbeitung', 'dreaming', 'syncVerarbeitung', 'settingsEinstellungen'])
})

it.each(['general', 'dreaming'])('saves %s separately without submitting or discarding the other draft', async (tab) => {
  const context = { automaticMemorySnippetLimit: 2, automaticSessionSnippetLimit: 3, recentSessionSnippetLimit: 2, automaticContextMaxTokens: 1024 }
  const technical = { dreamingInstructions: '', dreamingIntervalMinutes: 60, dreamingIdleMinutes: 15, dreamingMaxBatchMessages: 50, dreamingMaxCandidates: 10, dreamingUpdatePolicy: 'auto', dreamingRemovePolicy: 'ask' }
  const settings = { ...context, ...technical, enabled: true, memoryExtractionEnabled: true }
  api.get.mockImplementation(async (url) => ({ data: url === '/memories/settings' ? settings : { items: [], total: 0, offset: 0, limit: 20 } }))
  api.patch.mockImplementation(async (_url, payload) => ({ data: { ...settings, ...payload } }))
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/settings/memory', name: 'settings-memory', component: MemoryPage }] })
  await router.push('/settings/memory?tab=dreaming')
  root = document.createElement('div')
  document.body.append(root)
  app = createApp({ render: () => h(RouterView) })
  app.use(pinia).use(router).use(Quasar, { ...quasarOptions, plugins: { Notify } })
  app.mount(root)
  await vi.waitFor(() => expect(root.querySelector('[aria-label="Memories extrahieren"]').getAttribute('aria-disabled')).toBeNull())
  root.querySelector('textarea').value = 'Unsaved Dreaming instructions'
  root.querySelector('textarea').dispatchEvent(new Event('input', { bubbles: true }))
  await nextTick()
  await router.push('/settings/memory')
  await nextTick()
  const form = root.querySelector('form[aria-label="Automatischer Kontext"]')
  const input = form.querySelector('input[type="number"]')
  input.value = '4'
  input.dispatchEvent(new Event('input', { bubbles: true }))
  await nextTick()
  await router.push(`/settings/memory?tab=${tab}`)
  await nextTick()
  const saveButton = [...root.querySelectorAll('button')].find((button) => button.textContent.includes('Speichern'))
  saveButton.click()
  await vi.waitFor(() => expect(api.patch).toHaveBeenCalledOnce())
  await router.push(`/settings/memory?tab=${tab === 'general' ? 'dreaming' : 'general'}`)
  await nextTick()
  const draft = tab === 'general' ? root.querySelector('textarea').value : root.querySelector('form input[type="number"]').value
  expect({ request: api.patch.mock.calls[0], draft }).toEqual({
    request: ['/memories/settings', tab === 'general' ? { ...context, automaticMemorySnippetLimit: 4 } : { ...technical, dreamingInstructions: 'Unsaved Dreaming instructions' }],
    draft: tab === 'general' ? 'Unsaved Dreaming instructions' : '4'
  })
})

it('saves extraction independently without exposing the retired manual-memory toggle or discarding the settings draft', async () => {
  const settings = { enabled: true, memoryExtractionEnabled: true, sessionSummariesEnabled: true, dreamingInstructions: '' }
  api.get.mockImplementation(async (url) => ({ data: url === '/memories/settings' ? settings : { items: [], total: 0, offset: 0, limit: 20 } }))
  api.patch.mockImplementation(async (_url, payload) => ({ data: { ...settings, ...payload } }))
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/settings/memory', name: 'settings-memory', component: MemoryPage }] })
  await router.push('/settings/memory?tab=dreaming')
  root = document.createElement('div')
  document.body.append(root)
  app = createApp({ render: () => h(RouterView) })
  app.use(pinia).use(router).use(Quasar, { ...quasarOptions, plugins: { Notify } })
  app.mount(root)
  await vi.waitFor(() => expect(root.querySelector('[aria-label="Session-Zusammenfassungen erstellen"]')?.getAttribute('aria-checked')).toBe('true'))
  root.querySelector('textarea').value = 'Unsaved instructions'
  root.querySelector('textarea').dispatchEvent(new Event('input', { bubbles: true }))
  root.querySelector('[aria-label="Memories extrahieren"]').click()
  await vi.waitFor(() => expect(api.patch).toHaveBeenCalledOnce())
  await nextTick()
  expect({ request: api.patch.mock.calls[0], summaries: root.querySelector('[aria-label="Session-Zusammenfassungen erstellen"]').getAttribute('aria-checked'), draft: root.querySelector('textarea').value, manualToggle: root.querySelector('[aria-label="Manuell angelegte Erinnerungen einschließen"]') }).toEqual({
    request: ['/memories/settings', { memoryExtractionEnabled: false }], summaries: 'true', draft: 'Unsaved instructions', manualToggle: null
  })
})
