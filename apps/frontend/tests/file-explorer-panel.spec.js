// @vitest-environment jsdom
import { createApp, nextTick, reactive } from 'vue'
import {
  ClosePopup, Notify, QBanner, QBreadcrumbs, QBreadcrumbsEl, QBtn, QCard, QCardActions, QCardSection, QCheckbox, QDialog,
  QForm, QIcon, QInput, QItem, QItemLabel, QItemSection, QLinearProgress, QList, QMenu, QScrollArea,
  QSelect, QSeparator, QSpace, QSpinner, QToolbar, QTooltip, Quasar, Ripple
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
vi.mock('stores/execution-agents', () => ({ useExecutionAgentStore: () => ({
  byId: id => id === 'source' ? { connected: true, operations: ['filesystem.export'] } : null,
  workspaceContextFor: () => null
}) }))
vi.mock('stores/instance-limits', () => ({ useInstanceLimitsStore: () => ({ maxUploadBytes: 1, maxUploadMib: 1 }) }))
vi.mock('src/composables/confirm', () => ({ useConfirm: () => ({ confirm: vi.fn() }) }))
vi.mock('src/boot/axios', () => ({ api: { get: vi.fn(), post: vi.fn(), delete: vi.fn() } }))

import { api } from 'src/boot/axios'
import { useCopyJobsStore } from '../src/features/files/copy-jobs'
import CopyJobNotices from '../src/features/files/components/CopyJobNotices.vue'
import FileExplorerPanel from '../src/features/files/components/FileExplorerPanel.vue'
import FileExplorerFooter from '../src/features/files/components/FileExplorerFooter.vue'
import { virtualEntries } from '../src/features/files/state'

const components = {
  QBanner, QBreadcrumbs, QBreadcrumbsEl, QBtn, QCard, QCardActions, QCardSection, QCheckbox, QDialog, QForm,
  QIcon, QInput, QItem, QItemLabel, QItemSection, QLinearProgress, QList, QMenu, QScrollArea, QSelect,
  QSeparator, QSpace, QSpinner, QToolbar, QTooltip
}
const workspace = reactive(workspaceMock)
let app, root, pinia, resizePanel

beforeEach(() => {
  vi.clearAllMocks()
  pinia = createPinia()
  setActivePinia(pinia)
  workspace.scope = 'session'
  workspace.workspaceContext = null
  chat.draftOwnerUserId = 'owner'
  workspace.explorerLayout = null
  workspace.explorerHistory = {}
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
  workspace.refreshStorageUsage = vi.fn()
  workspace.fetchWorkingFolder = vi.fn()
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
  app = null
  vi.useRealTimers()
  root?.remove()
  document.querySelectorAll('.q-menu').forEach((menu) => menu.remove())
})

async function mountPanel(props) {
  app = createApp(FileExplorerPanel, props)
  app.component('QResizeObserver', { setup(_props, { emit }) { resizePanel = width => emit('resize', { width }); return () => null } })
  app.use(pinia)
  app.use(Quasar, { components, directives: { ClosePopup, Ripple } })
  const panel = app.mount(root)
  await nextTick()
  return panel
}

it('uses panel width until a manual layout is selected', async () => {
  await mountPanel()
  const grid = () => Boolean(root.querySelector('.file-explorer--grid'))
  resizePanel(340)
  await nextTick()
  expect(grid()).toBe(false)
  resizePanel(920)
  await nextTick()
  expect(grid()).toBe(true)
  root.querySelector('[aria-label="Listenansicht"]').click()
  resizePanel(800)
  await nextTick()
  expect(grid()).toBe(false)
  root.querySelector('[aria-label="Symbolansicht"]').click()
  resizePanel(340)
  await nextTick()
  expect(grid()).toBe(true)
})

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

it('keeps focus in the rename input after the context menu closes', async () => {
  workspace.operationAvailable.mockReturnValue(true)
  workspace.filter = ''
  workspace.entries.reports = [{ kind: 'file', path: 'reports/Test.txt', name: 'Test.txt' }]
  await mountPanel()
  const row = root.querySelector('[role="treeitem"]')
  row.focus()
  row.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true }))
  const rename = await vi.waitUntil(() => [...document.querySelectorAll('.q-menu .q-item')].find(item => item.textContent.includes('Umbenennen')))
  rename.click()
  await vi.waitFor(() => expect(document.activeElement.closest('.file-tree-row__rename input')).not.toBeNull())
})

it('dismisses the folder menu instead of leaving an empty popup on the explorer background', async () => {
  workspace.operationAvailable.mockReturnValue(true)
  workspace.filter = ''
  workspace.entries.reports = [{ kind: 'directory', path: 'reports/Test', name: 'Test' }]
  await mountPanel()
  root.querySelector('[role="treeitem"]').dispatchEvent(new MouseEvent('contextmenu', { bubbles: true }))
  await vi.waitFor(() => expect(document.querySelector('.q-menu .q-item')).not.toBeNull())
  const background = root.querySelector('[role="tree"]')
  background.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true }))
  background.click()
  await vi.waitFor(() => expect(document.querySelector('.q-menu')).toBeNull())
})

it('opens a folder on one touch even when it was already selected', async () => {
  workspace.operationAvailable.mockReturnValue(true)
  workspace.filter = ''
  workspace.entries.reports = [{ kind: 'directory', path: 'reports/Test', name: 'Test' }]
  await mountPanel()
  const row = root.querySelector('[role="treeitem"]')
  row.click()
  row.dispatchEvent(Object.assign(new MouseEvent('pointerdown', { bubbles: true }), { pointerType: 'touch' }))
  row.dispatchEvent(new MouseEvent('pointerup', { bubbles: true }))
  row.click()
  expect(workspace.openDirectory).toHaveBeenCalledWith('reports/Test')
})

it('copies the selected range to the other pane without opening a file', async () => {
  workspace.operationAvailable.mockReturnValue(true)
  workspace.fileTarget = entry => ({ ...entry, rootIdentity: workspace.rootIdentity, scope: 'session' })
  workspace.filter = ''
  workspace.entries.reports = ['a', 'b', 'c', 'd'].map(name => ({ kind: 'file', path: `reports/${name}`, name, size: 12 }))
  const transfer = vi.fn()
  await mountPanel({ split: true, onTransfer: transfer })
  const rows = root.querySelectorAll('[role="treeitem"]')
  rows[1].click()
  rows[3].dispatchEvent(new MouseEvent('click', { shiftKey: true }))
  rows[3].dispatchEvent(new KeyboardEvent('keydown', { bubbles: true, key: 'F5' }))
  expect(openFile).not.toHaveBeenCalled()
  expect(transfer.mock.calls[0][0].entries.map(entry => entry.name)).toEqual(['b', 'c', 'd'])
})

it('drops into the hovered folder even when a nested row replaces it under the pointer', async () => {
  vi.useFakeTimers()
  workspace.operationAvailable.mockReturnValue(true)
  workspace.filter = ''
  workspace.entries.reports = [{ kind: 'directory', name: 'April', path: 'reports/April' }]
  workspace.openDirectory.mockImplementationOnce(path => {
    workspace.directoryPath = path
    workspace.entries[path] = [{ kind: 'directory', name: 'Fotos', path: `${path}/Fotos` }]
  })
  const drag = { sessionId: 'session-a', owner: 'owner', source: { scope: 'session', rootIdentity: 'session-a' },
    entries: [{ kind: 'file', path: 'a.txt', name: 'a.txt' }] }
  await mountPanel({ split: true, shared: reactive({ drag }) })
  app.config.globalProperties.$q.notify = vi.fn()
  api.post.mockResolvedValueOnce({ data: { entry: { name: 'a.txt' } } })
  const dataTransfer = { types: ['application/x-matoloop-files'] }
  function fire(type) {
    const event = new MouseEvent(type, { bubbles: true, cancelable: true, ctrlKey: true })
    root.querySelector('.file-tree-row__name').dispatchEvent(Object.assign(event, { dataTransfer }))
  }
  fire('dragenter')
  await vi.advanceTimersByTimeAsync(500)
  fire('dragover')
  await vi.advanceTimersByTimeAsync(200)
  fire('dragenter')
  await vi.advanceTimersByTimeAsync(800)
  fire('drop')
  await vi.advanceTimersByTimeAsync(0)
  expect(workspace.openDirectory.mock.calls).toEqual([['reports/April']])
  expect(api.post.mock.calls[0][1].destination).toBe('reports/April/a.txt')
})

const running = {
  id: 'job', sourceAgentId: 'source', destinationAgentId: 'target', folder: '/out', status: 'running',
  count: 2, index: 1, name: 'a', bytes: 0, total: 4096, completed: []
}

it.each(['source', 'target'])('submits one computer batch to %s and respects later selection changes', async destination => {
  vi.useFakeTimers()
  const job = { ...running, destinationAgentId: destination }
  const entries = ['a', 'b'].map(name => ({ kind: 'file', name, path: `/out/${name}` }))
  const completed = ['/out/a - Kopie', '/out/b - Kopie']
  api.get.mockResolvedValueOnce({ data: { jobs: [] } })
    .mockResolvedValueOnce({ data: { jobs: [{ ...job, status: 'completed', completed }] } })
  api.post.mockResolvedValueOnce({ data: job })
  useCopyJobsStore().bind('owner')
  workspace.scope = 'filesystem'
  workspace.workspaceContext = { executionAgentId: destination }
  workspace.directoryPath = '/out'
  workspace.entries = { '/out': entries }
  workspace.filter = ''
  workspace.operationAvailable.mockImplementation(op => ['filesystem.list', 'filesystem.copy', 'filesystem.import'].includes(op))
  const panel = await mountPanel()
  workspace.load.mockImplementationOnce(async () => {
    workspace.entries['/out'] = [...entries, ...completed.map(path => ({ kind: 'file', name: path.split('/').at(-1), path }))]
    return true
  })
  await panel.paste({ source: { scope: 'filesystem', executionAgentId: 'source' }, entries, owner: 'owner', sessionId: 'session-a' })
  expect(api.post).toHaveBeenCalledTimes(1)
  expect(api.post).toHaveBeenCalledWith('/workspace/copy-jobs', {
    source_agent_id: 'source', destination_agent_id: destination, folder: '/out', paths: ['/out/a', '/out/b']
  }, expect.anything())
  if (destination === 'target') root.querySelector('[role="treeitem"]').click()
  await vi.advanceTimersByTimeAsync(500)
  expect([...root.querySelectorAll('[aria-selected="true"]')].map(row => row.dataset.filePath))
    .toEqual(destination === 'target' ? ['/out/a'] : completed)
})

it('restores active copies without replaying history and stops polling after cancellation', async () => {
  vi.useFakeTimers()
  api.get.mockResolvedValueOnce({ data: { jobs: [running, { ...running, id: 'old', status: 'failed' }] } })
    .mockResolvedValueOnce({ data: { jobs: [{ ...running, bytes: 1024 }] } })
    .mockResolvedValueOnce({ data: { jobs: [{ ...running, status: 'cancelled', completed: ['/out/a'] }] } })
  api.delete.mockResolvedValueOnce({ data: { ...running, status: 'cancelling' } })
  app = createApp(CopyJobNotices, { owner: 'owner' })
  app.use(pinia).use(Quasar, { components, plugins: { Notify } }).mount(root)
  await vi.advanceTimersByTimeAsync(1000)
  expect(document.querySelector('.q-notification')).toBeNull()
  expect(root.textContent).toContain('1 KB/s · noch ca. 3 s')
  root.querySelector('.app-notice__actions button').click()
  await vi.advanceTimersByTimeAsync(0)
  expect(api.delete).toHaveBeenCalledWith('/workspace/copy-jobs/job', expect.anything())
  expect(root.textContent).toContain('Kopieren wird abgebrochen')
  await vi.advanceTimersByTimeAsync(2100)
  expect(document.querySelector('.q-notification').textContent).toContain('Abgebrochen. 1 von 2 kopiert.')
  expect(api.get).toHaveBeenCalledTimes(3)
})

it('discards late copy responses from the previous account after reconnect', async () => {
  const copies = useCopyJobsStore()
  let release
  api.get.mockResolvedValueOnce({ data: { jobs: [] } })
    .mockReturnValueOnce(new Promise(resolve => { release = resolve }))
    .mockResolvedValueOnce({ data: { jobs: [] } })
  copies.bind('owner')
  const late = copies.refresh()
  copies.bind('other')
  release({ data: { jobs: [running] } })
  await late
  expect(copies.visible).toEqual([])
})

it('hides the archive action when its computer operations are unavailable', async () => {
  workspace.scope = 'filesystem'
  workspace.archiveUrl.mockReturnValue('')
  await mountPanel()

  root.querySelector('[aria-label="Weitere Dateiaktionen"]').click()
  await vi.waitFor(() => expect(document.querySelector('.q-menu')).not.toBeNull())
  expect(document.querySelector('.q-menu').textContent).not.toContain('Ordner als ZIP herunterladen')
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
    { path: '/Projekte/project-a/session-a', kind: 'directory', system: true, sessionId: 'session-a', name: 'Eigene' },
    { path: '/Projekte/project-a/session-b', kind: 'directory', system: true, sessionId: 'session-b', name: 'Andere' }
  ], chat.current.id)
  await nextTick()
  const folders = [...root.querySelectorAll('[data-file-path^="/Projekte/"]')]
  expect(folders.map((folder) => folder.textContent)).toEqual([
    expect.stringContaining('Eigene'),
    expect.stringContaining('Andere')
  ])
  expect(folders[0].getAttribute('aria-label')).toContain('Diese Session')
  expect(folders[1].getAttribute('aria-label')).toBe('Andere')
  folders[1].click()
  await nextTick()
  expect(folders[1].getAttribute('aria-selected')).toBe('true')
  expect(workspace.openVirtualDirectory).toHaveBeenCalledTimes(1)
  folders[1].dispatchEvent(new MouseEvent('dblclick'))

  expect(workspace.openVirtualDirectory).toHaveBeenLastCalledWith('/Projekte/project-a/session-b', expect.objectContaining({ sessionId: 'session-b' }), '.')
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
  workspace.entries[path] = virtualEntries(sessions.map(s => ({ kind: 'directory', system: true, name: s.title, sessionId: s.id, path: `${path}/${s.id}` })), chat.current.id)
  workspace.entries[path] = virtualEntries([
    ...workspace.entries[path], { name: 'Gleich', sessionId: 'session-e', path: `${path}/session-e` }
  ], chat.current.id)
  await mountPanel()

  root.querySelector('[aria-label="Zum übergeordneten Ordner"]').click()
  await nextTick()
  const folders = [...root.querySelectorAll('[data-file-path^="/Projekte/"]')]
  expect(folders.map((folder) => folder.querySelector('.file-tree-row__name').textContent.trim())).toEqual([
    'Gleich · session-a',
    'Gleich · session-b',
    'Unbenannte Session · session-c',
    'Unbenannte Session · session-d',
    'Gleich · session-e'
  ])
  folders[1].dispatchEvent(new MouseEvent('dblclick'))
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
