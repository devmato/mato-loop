// @vitest-environment jsdom
import { createApp, h, nextTick } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { Quasar } from 'quasar'
import { quasarOptions } from './quasar-options'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))
vi.mock('src/boot/axios', () => ({ api: { get: vi.fn(), post: vi.fn(), delete: vi.fn() } }))
vi.mock('src/composables/confirm', () => ({ useConfirm: () => ({ confirm }) }))

import ApprovalCard from '../src/features/approvals/ApprovalCard.vue'
import RequestDock from '../src/features/chat/components/RequestDock.vue'
import SessionApp from '../src/features/chat/components/SessionApp.vue'
import SessionFooter from '../src/features/chat/components/SessionFooter.vue'
import { useProviderStore } from '../src/features/providers/store'
import MemorySettingsPage from '../src/features/memory/MemorySettingsPage.vue'
import { useApprovalStore } from '../src/stores/approvals'
import { useQuestionStore } from '../src/stores/questions'
import { useChatStore } from '../src/features/chat/store'
import { useExecutionAgentStore } from '../src/stores/execution-agents'
import { useControlCenterStore } from '../src/stores/control-center'
import { api } from 'src/boot/axios'

const { confirm } = vi.hoisted(() => ({ confirm: vi.fn() }))
const createdAt = '2026-09-06T10:00:00Z'
let app, root, pinia, responses

beforeEach(async () => {
  vi.resetAllMocks()
  confirm.mockResolvedValue(true)
  pinia = createPinia()
  setActivePinia(pinia)
  Object.assign(useControlCenterStore(), { activeGlobalSectionId: null, activeAppId: 'session' })
  await useControlCenterStore().setOpen(true)
  responses = {
    '/session-templates': { templates: [] },
    '/integrations/search': { effectiveEnabled: false },
    '/approvals/pending': [{
      id: 'approval', sessionId: 'parent', title: 'Datei lesen', createdAt,
      sourceSession: { title: 'Quellsession' }, riskLevel: 'low',
      resourceType: 'path', resourceScope: '/notes', availableDecisions: ['allow_once', 'deny']
    }]
  }
  api.get.mockImplementation(async (url) => ({ data: responses[url] }))
  api.post.mockResolvedValue({ data: {} })
})

afterEach(() => {
  app?.unmount()
  root?.remove()
  vi.unstubAllGlobals()
  delete Element.prototype.scrollIntoView
})

async function mountApproval(approval = responses['/approvals/pending'][0]) {
  const store = useApprovalStore()
  store.pending = [approval]
  await mountView(() => store.pending.map((approval) => h(ApprovalCard, { approval, showDraftAction: false })))
}

async function mountView(render) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'chat', component: { render: () => null } },
      { path: '/settings/memory', name: 'settings-memory', component: { render: () => null } }
    ]
  })
  await router.push('/')
  root = document.createElement('div')
  document.body.append(root)
  app = createApp({ render })
  app.use(pinia).use(router).use(Quasar, quasarOptions)
  app.mount(root)
  await nextTick()
}

function button(container, label) {
  return [...container.querySelectorAll('button')].find((item) => item.textContent.includes(label))
}

it('switches mixed requests with progress bars, retains answers and advances after completion', async () => {
  const approvals = useApprovalStore()
  const questions = useQuestionStore()
  approvals.pending = [responses['/approvals/pending'][0]]
  questions.add({
    id: 'question', sessionId: 'parent', createdAt: '2026-09-06T10:00:01Z',
    payload: { subagentSessionId: 'child', subagentTitle: 'Agent B' },
    questions: [
      { id: 'detail', header: 'Detail', type: 'free_text', question: 'Welches Detail?' },
      { id: 'extra', header: 'Zusatz', type: 'free_text', question: 'Welche Ergänzung?' }
    ]
  })
  await mountView(() => h(RequestDock, { approvals: approvals.pending, questions: questions.pending }))
  const visibleCard = () => [...root.querySelectorAll('section[aria-label="Offene Anfragen"] > .q-card')]
    .find((card) => card.style.display !== 'none')

  expect(visibleCard().textContent).toContain('Anfrage 1 von 2')
  visibleCard().querySelector('[aria-label="Anfrage 2: Rückfrage · Agent B"]').click()
  await nextTick()
  expect(visibleCard().querySelector('.request-progress a').textContent.trim()).toBe('Agent B')
  const input = visibleCard().querySelector('textarea')
  input.value = 'Mein Entwurf'
  input.dispatchEvent(new Event('input', { bubbles: true }))
  const secondStep = visibleCard().querySelector('[aria-label="Frage 2: Zusatz"]')
  expect(secondStep.textContent).toBe('2')
  secondStep.click()
  await nextTick()
  expect(visibleCard().textContent).toContain('Welche Ergänzung?')
  visibleCard().querySelector('[aria-label="Frage 1: Detail, beantwortet"]').click()
  await nextTick()
  visibleCard().querySelector('[aria-label="Anfrage 1: Freigabe · Hauptagent"]').click()
  await nextTick()
  expect(visibleCard().textContent).toContain('Datei lesen')
  visibleCard().querySelector('[aria-label="Anfrage 2: Rückfrage · Agent B"]').click()
  await nextTick()
  expect(visibleCard().querySelector('textarea').value).toBe('Mein Entwurf')
  button(visibleCard(), 'Fertig').click()
  await vi.waitFor(() => expect(questions.pending).toEqual([]))
  expect(visibleCard().textContent).toContain('Datei lesen')
  expect(visibleCard().textContent).not.toContain('Anfrage 1 von')
})

async function setContent(card, value) {
  const input = card.querySelector('textarea')
  input.value = value
  input.dispatchEvent(new Event('input', { bubbles: true }))
  await nextTick()
}

async function selectLifetime(card, label) {
  card.querySelector('[aria-label="Gültigkeit der Freigabe wählen"]').click()
  const option = await vi.waitUntil(() => [...document.querySelectorAll('.q-menu .q-item')]
    .find((item) => item.textContent === label))
  option.click()
  await vi.waitFor(() => expect(button(card, label)).toBeTruthy())
  expect(api.post).not.toHaveBeenCalled()
}

async function selectOption(card, label, option) {
  const field = [...card.querySelectorAll('label')].find((item) => item.textContent.includes(label))
  field.querySelector('[role="combobox"]').click()
  await vi.waitFor(() => expect(document.querySelector('[role="option"]')).not.toBeNull())
  const choice = [...document.querySelectorAll('[role="option"]')].find((item) => item.querySelector('.q-item__label')?.textContent === option)
  choice.click()
  await vi.waitFor(() => expect(field.textContent).toContain(option))
  await vi.waitFor(() => expect(document.querySelector('[role="option"]')).toBeNull())
}

it('updates the visible session statistics from a legacy measurement to the latest input shares during a run', async () => {
  useControlCenterStore().sessionSection = 'statistics'
  useProviderStore().models = [{ id: 'model', name: 'Test', enabled: true }]
  const chat = useChatStore()
  chat.current = { id: 'session-1', modelId: 'model', messages: [] }
  chat.running = true
  const endpoint = '/sessions/session-1/model-context'
  responses[endpoint] = { estimatedInputTokens: 1000, inputBudgetTokens: 4000 }
  await mountView(() => [h(SessionApp), h(SessionFooter)])
  const panel = root.querySelector('#session-statistics-panel')
  await vi.waitFor(() => expect(panel.textContent).toContain('1.000 / 4.000'))
  expect(panel.textContent).not.toContain('Geschätzte Tokens nach Quelle')

  responses[endpoint] = { ...responses[endpoint], breakdown: { user: 250, files: 750 } }
  chat.current.messages.push({ id: 'reply', role: 'assistant' })
  await vi.waitFor(() => expect(panel.textContent).toContain('Geschätzte Tokens nach Quelle'))
  panel.querySelector('.q-expansion-item [aria-expanded="false"]').click()
  await nextTick()
  expect(panel.querySelector('.q-expansion-item [aria-expanded="true"]')).not.toBeNull()
  expect(panel.textContent).toMatch(/Dateien750 · 75\s%Nutzernachrichten250 · 25\s%/)
})

describe('approval card', () => {
  it('keeps long mail text behind an expandable preview without losing the full message', async () => {
    const body = `Hallo!\n\n${'Mailtext '.repeat(40)}\nSignatur`
    await mountApproval({
      ...responses['/approvals/pending'][0], capability: 'mail.send',
      details: { displayItems: [{ label: 'Nachricht', format: 'text', value: body }] }
    })
    const summary = root.querySelector('details:not([open]) > summary')
    const preview = summary.textContent
    summary.click()
    expect([preview.includes('Signatur'), root.querySelector('details[open] [aria-label="Vollständiger Mailtext"]')?.textContent])
      .toEqual([false, body])
  })

  it('renders structured permission details without escaped newlines or losing explicit values', async () => {
    await mountApproval({
      ...responses['/approvals/pending'][0],
      details: { tool: 'm365_todo_create', arguments: { fields: { title: 'Nachrichten', body: 'Erste Zeile\nZweite Zeile', due: null, reminder_on: false, importance: 'high' } }, displayItems: [{
        label: 'Aktion und Inhalt', format: 'text',
        value: JSON.stringify({ fields: { title: 'Nachrichten', body: 'Erste Zeile\nZweite Zeile', due: null, reminder_on: false, importance: 'high', status: null } })
      }] }
    })
    expect(root.querySelector('.approval-action').textContent).toMatch(
      /^((?!Status).)*Aktion und Inhalt.*Felder.*Titel.*Nachrichten.*Inhalt.*Erste Zeile\nZweite Zeile.*Fällig.*Nicht gesetzt.*Erinnerung aktiviert.*Nein.*Wichtigkeit.*Hoch((?!Status).)*$/s
    )
  })

  it('keeps Microsoft 365 technical details collapsed while showing the action', async () => {
    await mountApproval({
      ...responses['/approvals/pending'][0],
      details: { tool: 'm365_todo_create', displayItems: [
        { label: 'Aktion', value: 'Aufgabe erstellen', format: 'text' },
        { label: 'Technische Details (Microsoft 365)', value: '{"id":"technical-id"}', format: 'code' }
      ] }
    })
    const expansion = root.querySelector('.q-expansion-item')
    expect([root.textContent.includes('Aufgabe erstellen'), expansion.querySelector('[aria-expanded]').getAttribute('aria-expanded')])
      .toEqual([true, 'false'])
  })

  it('names the computer bound to the request instead of the current selection', async () => {
    useChatStore().current = { id: 'parent', preferredExecutionAgentId: 'other' }
    useExecutionAgentStore().items = [{ id: 'computer', alias: 'Notebook' }]
    await mountApproval({
      ...responses['/approvals/pending'][0], resourceType: 'execution_agent',
      resourceScope: 'computer', resourceDisplay: 'Ausgewählter Computer',
      payload: { grantOptions: [{ id: 'requested', scopeDisplay: ['Ausgewählter Computer'] }] }
    })
    expect(root.querySelector('.approval-grant').textContent).toContain('Notebook')
  })

  it.each([
    ['shell_run', 'Shell-Zugriff freigeben'],
    ['integration_operation', 'Zugriff freigeben']
  ])('identifies %s permission preparation without implying execution', async (actionKind, title) => {
    await mountApproval({
      ...responses['/approvals/pending'][0], actionKind,
      title: 'Aktion ausführen?', availableDecisions: ['allow_session', 'deny']
    })
    expect(root.querySelector('.text-subtitle1').textContent).toBe(title)
    expect(root.textContent).not.toContain('Jetzt wird keine Aktion ausgeführt.')
  })

  it.each([
    ['parent', 'Pfad „/work/docs“ einschließlich Unterpfaden', 'Lesen und Schreiben · einschließlich Unterpfaden: /work/docs'],
    ['computer', 'Shell auf diesem Computer', 'Lesen und Schreiben · Shell auf diesem Computer']
  ])('submits the chosen %s scope with its displayed rights', async (id, label, display) => {
    await mountApproval({
      ...responses['/approvals/pending'][0], availableDecisions: ['allow_once', 'allow_session', 'deny'],
      payload: { grantOptions: [
        { id: 'requested', label: 'Angefragter Bereich', display: ['Lesen und Schreiben: angefragte Ressource'], scopeDisplay: ['Pfad „/work/docs/file“ einschließlich Unterpfaden'] },
        { id, label, display: [display], scopeDisplay: [label] }
      ] }
    })
    const card = root.querySelector('.approval-card')
    await selectLifetime(card, 'Für diesen Lauf erlauben')
    await selectOption(card, 'Freigabe für', label)
    expect(card.textContent).toContain(label)
    button(card, 'Für diesen Lauf erlauben').click()
    await vi.waitFor(() => expect(api.post).toHaveBeenCalledExactlyOnceWith('/approvals/approval/decisions', {
      decision: 'allow_once', grant_option: id
    }))
  })

  it('shows explicit and derived session rights with revocation only for explicit grants', async () => {
    const chat = useChatStore()
    chat.current = { id: 'session-1', activeRun: { id: 'run' } }
    chat.running = true
    responses['/approvals/sessions/session-1/permissions'] = [{
      id: 'grant-1', sessionId: 'session-1', applicable: false,
      capability: 'category.write', resourceType: 'shell_action', resourceDisplay: '/opt/project',
      executionAgentName: 'Notebook', currentDirectory: '/opt/project',
      command: 'printf reviewed > output.txt', elevated: true
    }, {
      id: 'temporary:read', sessionId: 'session-1', capability: 'category.read',
      resourceType: 'execution_path', resourceDisplay: '/tmp/mato-loop/session-1', derived: true, source: 'default'
    }]
    await mountView(() => h(SessionApp))
    expect(root.querySelector('[aria-label="Memory-Modus auswählen"]').classList.contains('q-field--disabled')).toBe(false)
    await vi.waitFor(() => expect(root.querySelector('[aria-labelledby="session-permissions-title"]')?.textContent).toMatch(
      /Exakter Shell-Befehl · Lesen und Schreiben.*Notebook.*\/opt\/project.*printf reviewed > output.txt.*Mit Administratorrechten.*Inaktiv/s
    ))
    const derived = [...root.querySelectorAll('.q-item')].find(item => item.textContent.includes('/tmp/mato-loop/session-1'))
    expect([derived.textContent.includes('Herkunft: Standard'), derived.querySelector('button')]).toEqual([true, null])
  })

  it('deletes a remembered session value through its confirmation and secret endpoint', async () => {
    useChatStore().current = { id: 'session-1' }
    responses['/approvals/sessions/session-1/permissions'] = [{
      id: 'session-secret:token', sessionId: 'session-1', source: 'session_input',
      resourceType: 'session_secret', resourceDisplay: 'TOKEN'
    }]
    await mountView(() => h(SessionApp))
    app.config.globalProperties.$q.notify = vi.fn()
    const remove = await vi.waitUntil(() => root.querySelector('[aria-label="Session-Wert TOKEN löschen"]'))
    remove.click()
    await vi.waitFor(() => expect(root.querySelector('[aria-label="Session-Wert TOKEN löschen"]')).toBeNull())
    expect([confirm.mock.calls[0][1], api.delete.mock.calls]).toEqual([
      'Session-Wert löschen', [['/approvals/sessions/session-1/secrets/token']]
    ])
  })

  it('hides stale grant binding claims after a failed refresh on computer change', async () => {
    useChatStore().current = { id: 'session-1', preferredExecutionAgentId: 'old' }
    responses['/approvals/sessions/session-1/permissions'] = [{
      id: 'grant-1', sessionId: 'session-1', applicable: true,
      capability: 'category.read', resourceType: 'execution_path', resourceDisplay: '/work/file'
    }]
    await mountView(() => h(SessionApp))
    const section = root.querySelector('[aria-labelledby="session-permissions-title"]')
    await vi.waitFor(() => expect(section.textContent).toContain('/work/file'))
    api.get.mockRejectedValue(new Error('offline'))
    useChatStore().current.preferredExecutionAgentId = 'new'
    await vi.waitFor(() => expect(section.textContent).toContain('Session-Freigaben konnten nicht geladen werden.'))
    expect(section.textContent).not.toContain('/work/file')
  })

  it('loads grants on opening the session app but not while it is hidden', async () => {
    const center = useControlCenterStore()
    await center.setOpen(false)
    useChatStore().current = { id: 'session-1', preferredExecutionAgentId: 'old' }
    responses['/approvals/sessions/session-1/permissions'] = []
    await mountView(() => h(SessionApp))
    const count = () => api.get.mock.calls.filter(([url]) => url.endsWith('/permissions')).length
    const counts = [count()]
    await center.setOpen(true)
    await vi.waitFor(() => expect(count()).toBe(1))
    counts.push(count())
    await center.setOpen(false)
    useChatStore().current.preferredExecutionAgentId = 'new'
    await nextTick()
    counts.push(count())
    await center.setOpen(true)
    await vi.waitFor(() => expect(count()).toBe(2))
    expect([...counts, count()]).toEqual([0, 1, 1, 2])
  })

  it('shows grants from a queued refresh after the initial view request fails', async () => {
    useChatStore().current = { id: 'session-1' }
    let failFirst
    api.get.mockReturnValueOnce(new Promise((resolve, reject) => { failFirst = reject }))
      .mockResolvedValue({ data: [{ id: 'grant-1', sessionId: 'session-1', resourceDisplay: '/work/file' }] })
    await mountView(() => h(SessionApp))
    const refresh = useApprovalStore().fetchGrants({ suppressErrorToast: true }, 'session-1')
    failFirst(new Error('offline'))
    await refresh
    await vi.waitFor(() => expect(root.querySelector('[aria-labelledby="session-permissions-title"]').textContent).toContain('/work/file'))
  })

  it.each(['run', null])('keeps loaded grants visible when the active run changes to %s', async (nextRunId) => {
    const chat = useChatStore()
    chat.runId = nextRunId ? null : 'run'
    chat.current = { id: 'session-1', sessionProfile: { agentIds: ['plan'] }, activeRun: chat.runId ? { id: chat.runId } : null }
    responses['/approvals/sessions/session-1/permissions'] = [{ id: 'grant-1', sessionId: 'session-1', resourceDisplay: '/work/file' }]
    await mountView(() => h(SessionApp))
    const section = root.querySelector('[aria-labelledby="session-permissions-title"]')
    const list = await vi.waitUntil(() => section.querySelector('.q-list'))
    let finishRefresh
    api.get.mockImplementation(() => new Promise((resolve) => { finishRefresh = resolve }))
    chat.runId = nextRunId
    chat.current = { ...JSON.parse(JSON.stringify(chat.current)), activeRun: nextRunId ? { id: nextRunId } : null }
    await nextTick()
    expect([section.querySelector('.q-list'), section.querySelector('[aria-label="Session-Freigaben aktualisieren"]').disabled])
      .toEqual([list, false])
    finishRefresh({ data: responses['/approvals/sessions/session-1/permissions'] })
    await vi.waitFor(() => expect(useApprovalStore().grantsLoading).toBe(false))
  })

  it('submits administrator session approval without collecting a password', async () => {
    responses['/approvals/pending'][0] = {
      ...responses['/approvals/pending'][0], requestType: 'agent_action', resourceType: 'administrator_path',
      capability: 'filesystem.write', availableDecisions: ['allow_once', 'allow_session', 'deny'],
      payload: {}
    }
    await mountApproval()
    const card = root.querySelector('.approval-card')
    expect(card.querySelector('input[type="password"]')).toBeNull()
    await selectLifetime(card, 'Für Session erlauben')
    button(card, 'Für Session erlauben').click()
    await vi.waitFor(() => expect(api.post).toHaveBeenCalledExactlyOnceWith('/approvals/approval/decisions', {
      decision: 'allow_session'
    }))
  })

  it.each(['read', 'write'])('displays shell approval details with %s classification', async (classification) => {
    const command = 'printf reviewed'
    const currentDirectory = '/home/user/terminal'
    await mountApproval({
      id: 'shell', sessionId: 'session-1', requestType: 'agent_action', actionKind: 'shell_run',
      title: 'Befehl ausführen?', summary: 'Befehl prüfen', reason: 'Der Befehl prüft die Projektdateien.', riskLevel: classification === 'read' ? 'low' : 'high',
      capability: `shell.${classification}`, resourceType: 'shell_command', resourceDisplay: currentDirectory,
      availableDecisions: ['allow_once', 'allow_session', 'deny'],
      payload: {
        sessionGrants: [{ category: classification }],
        shellClassification: classification, shellAnalysisComplete: true, shellPrefixes: [['ls', '-l']],
        displayItems: [
          { label: 'Shell-Befehl', value: command, format: 'code' },
          { label: 'Terminal-Ordner', value: currentDirectory, format: 'code' },
          { label: 'Freigegebener Bereich', value: [`Lesen und Schreiben · Diesen Shell-Befehl ausführen: ${command} · Arbeitsverzeichnis: ${currentDirectory}`], format: 'list' }
        ],
        grantOptions: [{
          id: 'requested', label: 'Dieser Befehl',
          display: [`Diesen Shell-Befehl ausführen: ${command} · Arbeitsverzeichnis: ${currentDirectory}`],
          scopeDisplay: ['Diesen Befehl'], scopeHint: 'Nur im angezeigten Ausführungskontext.'
        }]
      },
      details: { tool: 'shell_run', arguments: { command: 'unreviewed original' } }
    })
    expect(root.querySelector('.tool-call__details').textContent).toBe(command)
    expect(root.querySelector('.tool-presentation dt').textContent).toBe('Befehl')
    expect(root.textContent).not.toContain('Ausführungskontext')
    expect(root.textContent.split(command)).toHaveLength(2)
    expect(root.textContent.split(currentDirectory)).toHaveLength(2)
    expect(root.textContent).toContain('Der Befehl prüft die Projektdateien.')
    expect(root.querySelector('textarea, [contenteditable="true"]')).toBeNull()
    expect([...root.querySelectorAll('[aria-label="Angefragte Rechte"] .q-chip')].map((chip) => chip.textContent))
      .toEqual(classification === 'read' ? ['Lesen'] : ['Schreiben'])
    expect(root.textContent).not.toContain('Hohes Risiko')
    expect(root.textContent).not.toContain('Analyse unvollständig')
    expect(root.textContent).not.toContain('Erkannte Befehlspräfixe')
    expect(root.textContent).not.toContain('Technische Details')
    expect(root.querySelector('.q-expansion-item')).toBeNull()
    expect(api.post).not.toHaveBeenCalled()
    expect(button(root, classification === 'read' ? 'Für diesen Lauf erlauben' : 'Einmal erlauben')).toBeTruthy()
    await selectLifetime(root, 'Für Session erlauben')
    expect(root.textContent).toContain('Freigabe für: Diesen Befehl')
    expect(root.textContent).not.toContain('Gilt bis zum Widerruf.')
    const allow = [...root.querySelectorAll('button')].find((button) => button.textContent === 'Für Session erlauben')
    expect(allow).toBeTruthy()
    allow.click()
    await nextTick()
    expect(api.post).toHaveBeenCalledWith('/approvals/shell/decisions', { decision: 'allow_session' })
  })

  it('keeps integration content and the wider grant resource visible', async () => {
    await mountApproval({
      id: 'calendar', requestType: 'agent_action', title: 'Termin ändern?', riskLevel: 'high',
      resourceType: 'integration_operation', resourceDisplay: 'Kalender „Persönlich“ · Konto „Privat“',
      availableDecisions: ['allow_once', 'allow_session', 'deny'],
      payload: {
        sessionGrants: [{ category: 'write', resourceType: 'integration_resource' }],
        displayItems: [
          { label: 'Termin', value: 'Zahnarzt', format: 'text' },
          { label: 'Änderungen', value: ['Dienstag, 10:00 → Mittwoch, 14:00'], format: 'list' }
        ],
        grantOptions: [{
          id: 'requested', display: ['Lesen und Schreiben: Kalender „Persönlich“ · Konto „Privat“'],
          scopeDisplay: ['Kalender „Persönlich“ · Konto „Privat“']
        }]
      }
    })
    await selectLifetime(root, 'Für diesen Lauf erlauben')
    expect(root.textContent).toMatch(/Zahnarzt.*Mittwoch, 14:00.*Freigabe für: Kalender „Persönlich“ · Konto „Privat“.*Lesen.*Schreiben/s)
    expect(root.textContent.split('Kalender „Persönlich“ · Konto „Privat“')).toHaveLength(2)
    expect(root.querySelector('.tool-presentation li')?.textContent).toBe('Dienstag, 10:00 → Mittwoch, 14:00')
  })

  it.each(['write', 'delete', 'read_sensitive'])('defaults %s to just the pending call', async (category) => {
    await mountApproval({
      ...responses['/approvals/pending'][0], availableDecisions: ['allow_once', 'allow_session', 'deny'],
      payload: { sessionGrants: [{ category }], grantOptions: [{ id: 'requested' }, { id: 'parent' }] }
    })
    expect(root.querySelector('[role="combobox"]')).toBeNull()
    button(root, 'Einmal erlauben').click()
    await vi.waitFor(() => expect(api.post).toHaveBeenCalledExactlyOnceWith('/approvals/approval/decisions', {
      decision: 'allow_call'
    }))
  })

  it('shows long memory content in tool details', async () => {
    const content = 'Meine Docker-Stacks sollen über Arcane verwaltet werden. '.repeat(300)
    await mountApproval({
      id: 'memory', requestType: 'agent_action', capability: 'memory.write',
      title: 'Memory speichern?', availableDecisions: ['allow_once', 'allow_session', 'deny'],
      details: { tool: 'memory_write', arguments: { content } }
    })
    expect(root.querySelector('.tool-call__details').textContent).toBe(content)
  })

  it.each([false, true])('shows file content only for exact action consent (runActionOnly=%s)', async (runActionOnly) => {
    await mountApproval({
      ...responses['/approvals/pending'][0], capability: 'filesystem.write',
      availableDecisions: runActionOnly ? ['allow_once', 'deny'] : ['allow_once', 'allow_session', 'deny'],
      payload: { runActionOnly, displayItems: [{ label: 'Änderungen', value: '8080 → 8090', format: 'text' }] }
    })
    expect(root.textContent).toContain('8080 → 8090')
    if (!runActionOnly) {
      await selectLifetime(root, 'Für diesen Lauf erlauben')
      expect(root.textContent).not.toContain('8080 → 8090')
    }
  })

  it('edits a shell command and approves the final value in one action', async () => {
    api.post.mockResolvedValue({ data: { status: 'approved' } })
    await mountApproval({
      id: 'editable', sessionId: 'session-1', requestType: 'agent_action', actionKind: 'shell_run', status: 'pending',
      title: 'Befehl ausführen?', summary: 'Befehl prüfen', riskLevel: 'low',
      capability: 'shell.read', resourceType: 'shell_command', resourceDisplay: '/workspace',
      availableDecisions: ['allow_once', 'allow_session', 'deny'],
      payload: {
        shellClassification: 'read', shellAnalysisComplete: true, shellPrefixes: [['ls']],
        argumentEdit: {
          revision: 'a'.repeat(64),
          fields: [{ path: ['command'], label: 'Befehl', inputType: 'textarea', required: true, maxLength: 262144, value: 'ls' }]
        }
      },
      details: { tool: 'shell_run', arguments: { command: 'ls' } }
    })
    root.querySelector('[aria-label="Argumente bearbeiten"]').click()
    await nextTick()
    const command = root.querySelector('textarea')
    command.value = 'pwd'
    command.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    expect(root.querySelector('[aria-label="Angefragte Rechte"]')).toBeNull()
    expect(root.querySelector('[aria-label="Gültigkeit der Freigabe wählen"]')).toBeNull()
    button(root, 'Einmal erlauben').click()
    await vi.waitFor(() => expect(api.post).toHaveBeenCalled())
    expect(api.post).toHaveBeenCalledWith('/approvals/editable/decisions', {
      decision: 'allow_call', argument_revision: 'a'.repeat(64),
      argument_edits: [{ path: ['command'], value: 'pwd' }]
    })
  })
})

describe('inline memory approval edits', () => {
  let approval

  beforeEach(() => {
    approval = {
      id: 'memory', requestType: 'memory_change', actionKind: 'memory_update', status: 'pending', createdAt,
      availableDecisions: ['approve', 'deny'],
      payload: {
        targetMemories: [{ id: 'original', content: 'Original memory', category: 'context', audience: 'private_only', pinned: false }],
        after: { content: 'Proposed memory', category: 'fact', audience: 'private_only' }
      }
    }
    responses['/approvals/pending'] = [approval]
  })

  async function openEdit() {
    await mountApproval()
    const card = root.querySelector('.approval-card')
    card.querySelector('[aria-label="Vorschlag bearbeiten"]').click()
    await nextTick()
    expect(card.querySelector('form')).not.toBeNull()
    return card
  }

  it('links a legacy Dreaming proposal to its chat instead of deciding it in settings', async () => {
    Element.prototype.scrollIntoView = vi.fn()
    approval.sessionId = 'proposal-chat'
    responses['/memories'] = { items: [], total: 0, offset: 0, limit: 20 }
    responses['/memories/settings'] = {}
    responses['/memories/dream-runs'] = { items: [] }
    responses['/sessions'] = { items: [], nextCursor: null }
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/settings/memory', name: 'settings-memory', component: { render: () => null } },
        { path: '/', name: 'chat', component: { render: () => null } }
      ]
    })
    await router.push('/settings/memory?tab=dreaming&approval=memory')
    root = document.createElement('div')
    document.body.append(root)
    app = createApp(MemorySettingsPage)
    app.use(pinia).use(router).use(Quasar, quasarOptions)
    app.mount(root)
    await vi.waitFor(() => expect(root.querySelector('[role="status"] a')?.getAttribute('href')).toBe('/?session=proposal-chat'))
    expect(root.querySelector('.approval-card')).toBeNull()
    expect(api.post).not.toHaveBeenCalled()
  })

  it.each([
    ['pin', { actionKind: 'memory_pin' }],
    ['remove', { actionKind: 'memory_remove' }],
    ['unknown action', { actionKind: 'memory_other' }],
    ['resolved', { status: 'approved' }],
    ['agent action', { requestType: 'agent_action' }],
    ['deny only', { availableDecisions: ['deny'] }],
    ['missing targets', { payload: { after: { content: 'Incomplete' } } }],
    ['missing result', { payload: { targetMemories: [{ content: 'Original' }] } }]
  ])('does not offer editing for %s', async (_, overrides) => {
    Object.assign(approval, overrides)
    await mountApproval()
    expect(root.querySelector('[aria-label="Vorschlag bearbeiten"]')).toBeNull()
    expect(root.querySelector('.approval-card form')).toBeNull()
    expect(api.post).not.toHaveBeenCalled()
  })

  it('submits all four fields only on approval and retains them after failure', async () => {
    const card = await openEdit()
    const originalPayload = structuredClone(approval.payload)
    await setContent(card, '  Edited memory  ')
    await selectOption(card, 'Kategorie', 'Ziel')
    await selectOption(card, 'Verfügbar für', 'Öffentliche und private Modelle')
    card.querySelector('[role="switch"]').click()
    await nextTick()
    expect(api.post).not.toHaveBeenCalled()
    expect(confirm).not.toHaveBeenCalled()
    expect(approval.payload).toEqual(originalPayload)

    api.post.mockRejectedValueOnce(new Error('Unavailable'))
    button(card, 'Speichern und genehmigen').click()
    const memoryEdit = { content: 'Edited memory', category: 'goal', audience: 'both', pinned: true }
    await vi.waitFor(() => expect(api.post).toHaveBeenCalledExactlyOnceWith('/approvals/memory/decisions', {
      decision: 'approve', memory_edit: memoryEdit
    }))
    await vi.waitFor(() => expect(button(card, 'Speichern und genehmigen').disabled).toBe(false))
    expect(confirm.mock.calls.map((call) => call[1])).toEqual(['Für öffentliche Modelle freigeben', 'Immer im Kontext'])
    expect(useApprovalStore().pending).toHaveLength(1)
    expect(useApprovalStore().submittingId).toBeNull()
    expect(card.querySelector('textarea').value).toBe('  Edited memory  ')
    expect(card.querySelector('form').textContent).toContain('Ziel')
    expect(card.querySelector('form').textContent).toContain('Öffentliche und private Modelle')
    expect(card.querySelector('[role="switch"]').getAttribute('aria-checked')).toBe('true')

    button(card, 'Speichern und genehmigen').click()
    await vi.waitFor(() => expect(root.querySelector('.approval-card')).toBeNull())
    expect(api.post).toHaveBeenCalledTimes(2)
    expect(api.post).toHaveBeenLastCalledWith('/approvals/memory/decisions', { decision: 'approve', memory_edit: memoryEdit })
  })

  it('discards local edits and approves the original proposal without an edit payload', async () => {
    const card = await openEdit()
    await setContent(card, 'Discarded memory')
    await selectOption(card, 'Kategorie', 'Ziel')
    await selectOption(card, 'Verfügbar für', 'Nur öffentliche Modelle')
    card.querySelector('[role="switch"]').click()
    await nextTick()
    button(card, 'Bearbeitung verwerfen').click()
    await nextTick()
    expect(card.querySelector('form')).toBeNull()
    expect(card.textContent).toContain('Proposed memory')
    expect(card.textContent).not.toContain('Discarded memory')
    expect(api.post).not.toHaveBeenCalled()
    card.querySelector('[aria-label="Vorschlag bearbeiten"]').click()
    await nextTick()
    expect(card.querySelector('textarea').value).toBe('Proposed memory')
    expect(card.querySelector('form').textContent).toContain('Fakt')
    expect(card.querySelector('form').textContent).toContain('Nur private Modelle')
    expect(card.querySelector('[role="switch"]').getAttribute('aria-checked')).toBe('false')
    button(card, 'Bearbeitung verwerfen').click()
    await nextTick()
    button(card, 'Genehmigen').click()
    await vi.waitFor(() => expect(root.querySelector('.approval-card')).toBeNull())
    expect(api.post).toHaveBeenCalledExactlyOnceWith('/approvals/memory/decisions', { decision: 'approve' })
    expect(confirm).not.toHaveBeenCalled()
  })

  it('blocks blank approval but allows denial without validating or submitting edits', async () => {
    const card = await openEdit()
    await setContent(card, '   ')
    await selectOption(card, 'Verfügbar für', 'Nur öffentliche Modelle')
    card.querySelector('[role="switch"]').click()
    await nextTick()
    button(card, 'Speichern und genehmigen').click()
    await vi.waitFor(() => expect(card.textContent).toContain('Bitte einen Inhalt eingeben.'))
    expect(api.post).not.toHaveBeenCalled()
    expect(confirm).not.toHaveBeenCalled()
    expect(card.querySelector('textarea').value).toBe('   ')
    button(card, 'Ablehnen').click()
    await vi.waitFor(() => expect(root.querySelector('.approval-card')).toBeNull())
    expect(api.post).toHaveBeenCalledExactlyOnceWith('/approvals/memory/decisions', { decision: 'deny' })
    expect(confirm).not.toHaveBeenCalled()
  })

  it.each([
    ['public access', 'Nur öffentliche Modelle', false, 1],
    ['pinning', null, true, 1],
    ['pinning after public access', 'Öffentliche und private Modelle', true, 2]
  ])('keeps edits without posting when %s confirmation is cancelled', async (_, audience, pinned, count) => {
    const card = await openEdit()
    await setContent(card, 'Keep this edit')
    if (audience) await selectOption(card, 'Verfügbar für', audience)
    if (pinned) card.querySelector('[role="switch"]').click()
    await nextTick()
    expect(confirm).not.toHaveBeenCalled()
    expect(api.post).not.toHaveBeenCalled()
    if (count === 2) confirm.mockResolvedValueOnce(true)
    let resolveConfirmation
    confirm.mockImplementationOnce(() => new Promise((resolve) => { resolveConfirmation = resolve }))
    button(card, 'Speichern und genehmigen').click()
    await vi.waitFor(() => expect(confirm).toHaveBeenCalledTimes(count))
    expect(api.post).not.toHaveBeenCalled()
    resolveConfirmation(false)
    await vi.waitFor(() => expect(button(card, 'Speichern und genehmigen').disabled).toBe(false))
    expect(api.post).not.toHaveBeenCalled()
    expect(useApprovalStore().pending).toHaveLength(1)
    expect(card.querySelector('textarea').value).toBe('Keep this edit')
    if (audience) expect(card.querySelector('form').textContent).toContain(audience)
    expect(card.querySelector('[role="switch"]').getAttribute('aria-checked')).toBe(String(pinned))
  })

  it.each([
    ['private_only', 'Nur öffentliche Modelle', 'public_only', 1],
    ['private_only', 'Öffentliche und private Modelle', 'both', 1],
    ['public_only', 'Nur private Modelle', 'private_only', 0],
    ['both', 'Nur private Modelle', 'private_only', 0],
    ['public_only', 'Öffentliche und private Modelle', 'both', 0]
  ])('confirms only widening private-only access (%s to %s)', async (initial, label, audience, confirmations) => {
    approval.payload.after.audience = initial
    const card = await openEdit()
    await selectOption(card, 'Verfügbar für', label)
    expect(confirm).not.toHaveBeenCalled()
    expect(api.post).not.toHaveBeenCalled()
    button(card, 'Speichern und genehmigen').click()
    await vi.waitFor(() => expect(root.querySelector('.approval-card')).toBeNull())
    expect(confirm).toHaveBeenCalledTimes(confirmations)
    expect(api.post).toHaveBeenCalledExactlyOnceWith('/approvals/memory/decisions', {
      decision: 'approve', memory_edit: { ...approval.payload.after, audience, pinned: false }
    })
  })

  it.each([
    ['memory_update', [false], false],
    ['memory_update', [true], true],
    ['memory_merge', [false, false], false],
    ['memory_merge', [false, true], true]
  ])('preserves initial pin state for %s targets %j', async (actionKind, pins, pinned) => {
    approval.actionKind = actionKind
    approval.payload.targetMemories = pins.map((value, index) => ({
      ...approval.payload.targetMemories[0], id: `target-${index}`, pinned: value
    }))
    const card = await openEdit()
    expect(card.querySelector('textarea').value).toBe('Proposed memory')
    expect(card.querySelector('[role="switch"]').getAttribute('aria-checked')).toBe(String(pinned))
    button(card, 'Speichern und genehmigen').click()
    await vi.waitFor(() => expect(root.querySelector('.approval-card')).toBeNull())
    expect(api.post).toHaveBeenCalledExactlyOnceWith('/approvals/memory/decisions', {
      decision: 'approve', memory_edit: { ...approval.payload.after, pinned }
    })
    expect(confirm).not.toHaveBeenCalled()
  })
})
