// @vitest-environment jsdom
import { createApp, h } from 'vue'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, expect, it, vi } from 'vitest'
import { Quasar } from 'quasar'
import { quasarOptions } from './quasar-options'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))
vi.mock('src/boot/axios', () => ({ api: { delete: vi.fn(), get: vi.fn(), patch: vi.fn() } }))
vi.mock('src/composables/confirm', () => ({ useConfirm: () => ({ confirm: async () => true }) }))

import Page from '../src/features/agent-profiles/AgentProfileSettingsPage.vue'
import { api } from 'src/boot/axios'
import { useAuthStore } from '../src/stores/auth'

let app, root

afterEach(() => {
  app?.unmount()
  root?.remove()
  vi.clearAllMocks()
  vi.unstubAllGlobals()
})

it('shows disabled personal profiles without error or empty states', async () => {
  api.get.mockResolvedValue({
    data: {
      defaultAgentProfileId: 'general',
      personalAgentsEnabled: false,
      effectiveAgents: [{ id: 'general', name: 'Allgemein', scope: 'instance' }],
      agents: [{ id: 'mine', name: 'Mein Agent', scope: 'personal', effective: false }]
    }
  })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/agents', name: 'settings-agents', component: Page },
      { path: '/agents/new', name: 'settings-agent-create', component: { render: () => null } },
      { path: '/agents/:agentId', name: 'settings-agent-edit', component: { render: () => null } }
    ]
  })
  await router.push('/agents?scope=personal')
  root = document.createElement('div')
  document.body.append(root)
  const pinia = createPinia()
  app = createApp({ render: () => h(Page) })
  app.use(pinia).use(router).use(Quasar, quasarOptions)
  useAuthStore(pinia).isAdmin = false
  app.mount(root)

  await vi.waitFor(() => expect(root.textContent).toContain(
    'Deine Gruppe kann keine eigenen Agentenprofile verwalten.'
  ))
  expect(root.textContent).not.toContain('Die Agentenprofile konnten nicht geladen werden.')
  expect(root.textContent).not.toContain('Noch keine Agentenprofile')
  expect(root.textContent).not.toContain('Neues Profil erstellen')
  expect(root.querySelector('.q-checkbox')).toBeNull()
})

it.each([
  { width: 390, dark: false, admin: false }, { width: 390, dark: true, admin: false },
  { width: 1440, dark: false, admin: false }, { width: 1440, dark: true, admin: false },
  { width: 390, dark: false, admin: true }
])('shows scoped profile management at $width px (dark=$dark, admin=$admin)', async ({ width, dark, admin }) => {
  vi.stubGlobal('innerWidth', width)
  const data = {
    defaultAgentProfileId: 'general',
    personalAgentsEnabled: true,
    effectiveAgents: [
      { id: 'general', name: 'Allgemein', scope: 'instance', protected: true },
      { id: 'mine', name: 'Mein Agent', scope: 'personal' }
    ],
    agents: [
      { id: 'general', name: 'Allgemein', scope: 'instance', protected: true },
      { id: 'team', name: 'Team Agent', scope: 'instance', enabled: false },
      { id: 'mine', name: 'Mein Agent', scope: 'personal', enabled: true }
    ]
  }
  api.get.mockResolvedValue({ data })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/agents', name: 'settings-agents', component: Page },
      { path: '/agents/new', name: 'settings-agent-create', component: { render: () => null } },
      { path: '/agents/:agentId', name: 'settings-agent-edit', component: { render: () => null } },
      { path: '/admin/agents/new', name: 'admin-agent-create', component: { render: () => null } },
      { path: '/admin/agents/:agentId', name: 'admin-agent-edit', component: { render: () => null } }
    ]
  })
  await router.push('/agents')
  root = document.createElement('div')
  document.body.append(root)
  const pinia = createPinia()
  app = createApp({ render: () => h(Page, { admin }) })
  app.use(pinia).use(router).use(Quasar, quasarOptions)
  useAuthStore(pinia).isAdmin = admin
  app.config.globalProperties.$q.dark.set(dark)
  app.mount(root)

  await vi.waitFor(() => expect(root.textContent).toContain(admin ? 'Maximal erlaubte Anzahl Subagenten' : 'Mein Agent'))
  if (admin) {
    expect(root.textContent).not.toContain('Neues Profil erstellen')
    expect(root.textContent).not.toContain('Team Agent')
    await router.push('/agents?tab=management')
    await vi.waitFor(() => expect(root.textContent).toContain('Allgemein'))
  } else {
    expect(root.textContent).not.toContain('Allgemein')
    expect(root.textContent).toContain('Persönlich')
    expect(root.textContent).not.toContain('Global')
    expect(root.textContent).not.toContain('Team Agent')
  }
  expect(root.querySelector('.q-checkbox')).toBeNull()
})

it('keeps the selected group preview when a previous response arrives late', async () => {
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/admin/agents', name: 'admin-agents', component: Page },
    { path: '/admin/groups/:groupId', name: 'admin-group-edit', component: { render: () => null } }
  ] })
  let finish
  api.get.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  api.get.mockResolvedValueOnce({ data: {
    groups: [{ id: 'team', name: 'Team' }], profiles: [{ id: 'plan', name: 'Plan' }],
    integrations: [{ id: 'wiki', name: 'Wiki', excluded: true, profiles: [{ id: 'plan', effective: false }] }],
    tools: []
  } })
  await router.push('/admin/agents?tab=integrations')
  root = document.body.appendChild(document.createElement('div'))
  app = createApp({ render: () => h(Page, { admin: true }) })
  app.use(createPinia()).use(router).use(Quasar, quasarOptions)
  app.mount(root)
  await router.replace('/admin/agents?tab=integrations&groupId=team')
  const locked = 'a[aria-label="Wiki für Plan: Durch Gruppe gesperrt. Gruppe öffnen"]'
  await vi.waitFor(() => expect(root.querySelector(locked)).not.toBeNull())
  expect(api.get).toHaveBeenLastCalledWith('/agent-profiles/rights-overview', { params: { group_id: 'team', trust: 'private' } })
  finish({ data: { profiles: [], integrations: [], tools: [] } })
  await new Promise(resolve => setTimeout(resolve, 0))
  expect(root.querySelector(locked).getAttribute('href')).toBe('/admin/groups/team')
})

it('counts only usable integrations and distinguishes partially from fully disabled actions', async () => {
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/admin/agents', component: Page },
    { path: '/admin/integrations/:integrationId', name: 'admin-integration-edit', component: { render: () => null } }
  ] })
  const connection = (name, ...policies) => ({
    id: name, name, available: true,
    profiles: [{ id: 'plan', available: true, effective: true, actions: policies.map(policy => ({ policy })) }]
  })
  api.get.mockResolvedValueOnce({ data: {
    profiles: [{ id: 'plan', name: 'Plan' }], integrations: [
      connection('Wiki', 'auto', 'ask'), connection('Mail', 'ask', 'disabled'), connection('Archiv', 'disabled', 'disabled')
    ]
  } })
  await router.push('/admin/agents?tab=integrations')
  root = document.body.appendChild(document.createElement('div'))
  app = createApp({ render: () => h(Page, { admin: true }) })
  app.use(createPinia()).use(router).use(Quasar, quasarOptions)
  app.mount(root)
  await vi.waitFor(() => expect(root.querySelector('thead')?.textContent).toContain('2 aktiv'))
  expect([...root.querySelectorAll('tbody a')].map(link => link.getAttribute('aria-label'))).toEqual([
    'Wiki für Plan: Aktiv. Berechtigungen öffnen',
    'Mail für Plan: Eingeschränkt. Berechtigungen öffnen',
    'Archiv für Plan: Deaktiviert. Berechtigungen öffnen'
  ])
})

it('shows the effective integration state for every active agent profile', async () => {
  api.get.mockResolvedValue({
    data: {
      defaultAgentProfileId: 'general',
      personalAgentsEnabled: true,
      effectiveAgents: [
        { id: 'general', name: 'Allgemein', enabled: true, scope: 'instance' },
        { id: 'build', name: 'Build', enabled: true, scope: 'instance' }
      ],
      agents: [{ id: 'mine', name: 'Mein Agent', enabled: true, scope: 'personal' }],
      integrations: [{
        id: 'wiki',
        name: 'Projektwiki',
        integrationType: 'knowledge',
        adapterType: 'bookstack',
        enabled: true,
        available: true,
        scope: 'instance',
        profiles: [
          { id: 'general', available: true, effective: true, source: 'default', toolLoading: 'on_demand' },
          { id: 'build', available: false, effective: false, source: 'profile', toolLoading: 'all' }
        ]
      }]
    }
  })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/agents', name: 'settings-agents', component: Page },
      { path: '/agents/new', name: 'settings-agent-create', component: { render: () => null } },
      { path: '/agents/:agentId', name: 'settings-agent-edit', component: { render: () => null } },
      { path: '/integrations/:integrationId', name: 'settings-integration-edit', component: { render: () => null } }
    ]
  })
  await router.push('/agents')
  root = document.createElement('div')
  document.body.append(root)
  const pinia = createPinia()
  app = createApp({ render: () => h(Page) })
  app.use(pinia).use(router).use(Quasar, quasarOptions)
  app.mount(root)

  await router.push('/agents?tab=integrations')

  await vi.waitFor(() => expect(root.textContent).toContain('Projektwiki'))
  expect(root.textContent).toContain('Allgemein')
  expect(root.textContent).toContain('Build')
  expect(root.textContent).toContain('1 aktiv')
  expect(root.querySelector('[aria-label="Projektwiki für Build: Nicht aktiv. Berechtigungen öffnen"]')).not.toBeNull()
  expect(root.textContent).not.toContain('Für diesen Agenten festgelegt · Alle Tools')
  const detailsButton = root.querySelector('[aria-label="Details zu Projektwiki für Build"]')
  detailsButton.click()
  await vi.waitFor(() => expect(document.body.textContent).toContain('Für diesen Agenten festgelegt'))
  expect(document.body.textContent).toContain('Alle Tools sofort laden')
})
