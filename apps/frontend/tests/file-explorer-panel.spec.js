// @vitest-environment jsdom
import { createApp, nextTick, reactive } from 'vue'
import {
  ClosePopup, QBanner, QBreadcrumbs, QBreadcrumbsEl, QBtn, QCard, QCardActions, QCardSection, QDialog,
  QForm, QIcon, QInput, QItem, QItemLabel, QItemSection, QLinearProgress, QList, QMenu, QScrollArea,
  QSelect, QSeparator, QSpinner, QToolbar, QTooltip, Quasar, Ripple
} from 'quasar'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))

const { chat, workspaceMock, openFile } = vi.hoisted(() => ({
  openFile: vi.fn(),
  chat: {
    activeContext: null, current: null, selectedSessionId: 'session-a', running: false
  },
  workspaceMock: {
    scope: 'session', sessionId: 'session-a', directoryPath: 'reports', selectedPath: 'other.txt', selectedKind: 'file',
    filter: 'hidden', entries: { reports: [] }, loading: {}, loadErrors: {}, hasMore: {}, contextVersion: 0,
    uploading: false, archiveUrl: vi.fn(), operationAvailable: vi.fn(), load: vi.fn(), configure: vi.fn(), openDirectory: vi.fn(),
    openVirtualDirectory: vi.fn(), entryRemovalPending: () => false
  }
}))

vi.mock('stores/workspace', async () => {
  const actual = await vi.importActual('stores/workspace')
  return { ...actual, useWorkspaceStore: () => workspace }
})
vi.mock('src/features/chat/store', () => ({ useChatStore: () => chat }))
vi.mock('stores/control-center', () => ({ useControlCenterStore: () => ({ ready: false, requestGeneration: 0, openFile }) }))
vi.mock('stores/execution-agents', () => ({ useExecutionAgentStore: () => ({ byId: () => null, workspaceContextFor: () => null }) }))
vi.mock('stores/instance-limits', () => ({ useInstanceLimitsStore: () => ({ maxUploadBytes: 1, maxUploadMib: 1 }) }))
vi.mock('src/composables/confirm', () => ({ useConfirm: () => ({ confirm: vi.fn() }) }))
vi.mock('src/features/files/components/FileTreeNode.vue', () => ({ default: {
  props: ['entry'], emits: ['open-directory'],
  template: '<button role="treeitem" :data-file-path="entry.path" :data-current-session="entry.currentSession || undefined" @click="$emit(\'open-directory\', entry)">{{ entry.name }}</button>'
} }))

import FileExplorerPanel from '../src/features/files/components/FileExplorerPanel.vue'
import FileExplorerFooter from '../src/features/files/components/FileExplorerFooter.vue'
import { virtualEntries } from '../src/features/files/state'

const components = {
  QBanner, QBreadcrumbs, QBreadcrumbsEl, QBtn, QCard, QCardActions, QCardSection, QDialog, QForm,
  QIcon, QInput, QItem, QItemLabel, QItemSection, QLinearProgress, QList, QMenu, QScrollArea, QSelect,
  QSeparator, QSpinner, QToolbar, QTooltip
}
const workspace = reactive(workspaceMock)
let app, root, pinia

beforeEach(() => {
  vi.clearAllMocks()
  pinia = createPinia()
  setActivePinia(pinia)
  workspace.scope = 'session'
  workspace.sessionId = 'session-a'
  workspace.directoryPath = 'reports'
  workspace.selectedPath = 'other.txt'
  workspace.selectedKind = 'file'
  workspace.filter = 'hidden'
  workspace.entries = { reports: [] }
  workspace.archiveUrl.mockReturnValue('/api/workspace/files/download?path=reports&archive=zip')
  workspace.operationAvailable.mockReturnValue(false)
  workspace.rootIdentity = 'session-a'
  workspace.storageUsage = null
  workspace.storageUsageSessionId = null
  workspace.storageUsageLoading = false
  workspace.storageUsageFailed = false
  workspace.fetchStorageUsage = vi.fn().mockResolvedValue(null)
  chat.current = null
  workspace.sessionFolder = null
  workspace.openVirtualDirectory.mockImplementation((path, folder) => {
    workspace.scope = folder ? 'session' : 'vfs'
    workspace.rootIdentity = folder?.sessionId || null
    workspace.sessionFolder = folder
    workspace.directoryPath = folder ? '.' : path
    workspace.filter = ''
  })
  root = document.createElement('div')
  document.body.append(root)
})

afterEach(() => {
  app?.unmount()
  root?.remove()
  document.querySelectorAll('.q-menu').forEach((menu) => menu.remove())
})

async function mountPanel(scope = 'session') {
  app = createApp(FileExplorerPanel, { scope })
  app.use(pinia)
  app.use(Quasar, { components, directives: { ClosePopup, Ripple } })
  app.mount(root)
  await nextTick()
}

it.each([
  ['read-only session', 'session'],
  ['computer', 'filesystem']
])('shows the current-directory archive action in the %s view', async (_, scope) => {
  workspace.scope = scope
  await mountPanel()

  expect(root.querySelector('[aria-label="Weitere Dateiaktionen"]')).not.toBeNull()
  root.querySelector('[aria-label="Weitere Dateiaktionen"]').click()
  await vi.waitFor(() => expect(document.querySelector('.q-menu')).not.toBeNull())
  const action = [...document.querySelectorAll('.q-menu .q-item')]
    .find((item) => item.textContent.includes('Ordner als ZIP herunterladen'))

  expect(workspace.archiveUrl).toHaveBeenCalledWith('reports')
  expect(action).toMatchObject({ tagName: 'A' })
  expect(action.getAttribute('href')).toBe('/api/workspace/files/download?path=reports&archive=zip')
  expect(action.hasAttribute('download')).toBe(true)
})

it('hides the archive action when its computer operations are unavailable', async () => {
  workspace.scope = 'filesystem'
  workspace.archiveUrl.mockReturnValue('')
  await mountPanel()

  expect(root.querySelector('[aria-label="Weitere Dateiaktionen"]')).toBeNull()
})

it('starts in the session folder and opens sibling sessions through the parent project folder', async () => {
  chat.current = { id: 'session-a', title: 'Eigene', projectId: 'project-a' }
  workspace.directoryPath = '.'
  workspace.entries = { '.': [] }
  workspace.operationAvailable.mockReturnValue(true)
  await mountPanel()

  expect(root.textContent).not.toContain('Andere')
  expect(workspace.openVirtualDirectory).not.toHaveBeenCalled()
  root.querySelector('[aria-label="Zum übergeordneten Ordner"]').click()
  await nextTick()
  expect(workspace.openVirtualDirectory).toHaveBeenCalledWith('/Projekte/project-a', null)
  expect(root.textContent).not.toContain('Keine Dateien oder Ordner entsprechen dem Filter.')
  workspace.entries['/Projekte/project-a'] = virtualEntries([
    { path: '/Projekte/project-a/session-a', sessionId: 'session-a', name: 'Eigene' },
    { path: '/Projekte/project-a/session-b', sessionId: 'session-b', name: 'Andere' }
  ], chat.current.id)
  await nextTick()
  const folders = [...root.querySelectorAll('[data-file-path^="/Projekte/"]')]
  expect(folders.map((folder) => folder.textContent)).toEqual([
    expect.stringContaining('Eigene'),
    expect.stringContaining('Andere')
  ])
  expect(folders[0].dataset.currentSession).toBe('true')
  expect(folders[1].dataset.currentSession).toBeUndefined()
  folders[1].click()

  expect(workspace.openVirtualDirectory).toHaveBeenLastCalledWith('/Projekte/project-a/session-b', expect.objectContaining({ sessionId: 'session-b' }))
  expect(chat.current.id).toBe('session-a')
})

it('distinguishes duplicate session folders and picks up removals when reopening the project', async () => {
  chat.current = { id: 'session-a', title: 'Gleich', projectId: 'project-a' }
  workspace.directoryPath = '.'
  workspace.entries = { '.': [] }
  workspace.operationAvailable.mockReturnValue(true)
  const sessions = [
    chat.current,
    { id: 'session-b', title: 'Gleich', projectId: 'project-a' },
    { id: 'session-c', title: '  ', projectId: 'project-a' },
    { id: 'session-d', title: '', projectId: 'project-a' }
  ]
  const path = '/Projekte/project-a'
  workspace.entries[path] = virtualEntries(sessions.map(s => ({ name: s.title, sessionId: s.id, path: `${path}/${s.id}` })), chat.current.id)
  workspace.entries[path] = virtualEntries([
    ...workspace.entries[path], { name: 'Gleich', sessionId: 'session-e', path: `${path}/session-e` }
  ], chat.current.id)
  await mountPanel()

  root.querySelector('[aria-label="Zum übergeordneten Ordner"]').click()
  await nextTick()
  const folders = [...root.querySelectorAll('[data-file-path^="/Projekte/"]')]
  expect(folders.map((folder) => folder.textContent.trim())).toEqual([
    'Gleich · session-a',
    'Gleich · session-b',
    'Unbenannte Session · session-c',
    'Unbenannte Session · session-d',
    'Gleich · session-e'
  ])
  folders[1].click()
  await nextTick()

  workspace.entries[path] = workspace.entries[path].filter(entry => entry.sessionId !== 'session-b')
  root.querySelector('[aria-label="Zum übergeordneten Ordner"]').click()
  await nextTick()
  expect(root.querySelector('[data-file-path="/Projekte/project-a/session-b"]')).toBeNull()
  expect(root.textContent).toContain('Gleich · session-a')
})

it('retries storage usage for the selected session root', async () => {
  chat.current = { id: 'session-a' }
  workspace.rootIdentity = 'session-b'
  workspace.storageUsageSessionId = 'session-b'
  workspace.storageUsageFailed = true
  app = createApp(FileExplorerFooter)
  app.use(Quasar, { components, directives: { ClosePopup, Ripple } })
  app.mount(root)
  await nextTick()
  workspace.fetchStorageUsage.mockClear()

  root.querySelector('[aria-label="Speichernutzung erneut laden"]').click()

  expect(workspace.fetchStorageUsage).toHaveBeenCalledWith('session-b')
})
