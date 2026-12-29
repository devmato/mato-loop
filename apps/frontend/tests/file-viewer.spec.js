// @vitest-environment jsdom
import { createApp, h, nextTick, shallowRef } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { copyToClipboard } from 'quasar'
import FileViewerApp from '../src/features/files/components/FileViewerApp.vue'
import FileViewerPanel from '../src/features/files/components/FileViewerPanel.vue'
import ImageViewerPanel from '../src/features/files/components/ImageViewerPanel.vue'
import { useControlCenterStore } from '../src/stores/control-center'
import { useWorkspaceStore } from '../src/stores/workspace'
import { useExecutionAgentStore } from '../src/stores/execution-agents'
import { useGitChangesStore } from '../src/features/files/git-store'
import { fileCommentComposerKey } from '../src/features/files/file-comments'
import { useChatStore } from '../src/features/chat/store'

const mocks = vi.hoisted(() => ({ confirm: vi.fn(), api: { get: vi.fn(), put: vi.fn() } }))

vi.mock('src/boot/axios', () => ({ api: mocks.api }))
vi.mock('quasar', () => ({
  copyToClipboard: vi.fn(),
  useQuasar: () => ({ dark: { isActive: false }, screen: { gt: { xs: true }, lt: { sm: false } }, notify: vi.fn() })
}))
vi.mock('vue-router', () => ({ useRouter: () => ({ resolve: () => ({ href: '/print' }) }) }))
vi.mock('src/composables/confirm', () => ({ useConfirm: () => ({ confirm: mocks.confirm }) }))
vi.mock('src/features/chat/components/MessageContent.vue', () => ({ default: {
  props: ['content'], render() { return h('article', this.content) }
} }))
vi.mock('src/features/files/components/StlViewerPanel.vue', () => ({ default: {
  props: ['src'], render() { return h('div', { 'data-model-src': this.src }) }
} }))
vi.mock('src/features/files/components/WorkspaceFileEditor.vue', () => ({ __esModule: true, default: {
  props: ['modelValue', 'filename', 'markdown', 'saving', 'dirty', 'session', 'showToolbar', 'diffActive', 'comparison', 'readonly'],
  emits: ['update:modelValue', 'save', 'cancel'],
  render() {
    return h('div', [
      this.showToolbar !== false ? h('div', { role: 'toolbar', 'data-editor-toolbar': '' }, [
        h('button', { disabled: !this.dirty || this.saving, onClick: () => this.$emit('save') }, 'Speichern'),
        h('button', { disabled: !this.dirty || this.saving, onClick: () => this.$emit('cancel') }, 'Änderungen verwerfen'),
        h('div', { 'data-file-menu': '' }, this.$slots['file-menu']?.())
      ]) : null,
      this.showToolbar !== false ? h('hr', { role: 'separator' }) : null,
      h('div', { 'data-before-content': '' }, this.$slots['before-content']?.()),
      this.diffActive ? h('pre', { 'aria-label': 'Git-Diff' }, this.comparison?.before) : h('textarea', {
        'aria-label': this.markdown ? 'Markdown-Quelltext' : 'Textinhalt',
        value: this.modelValue,
        onInput: (event) => this.$emit('update:modelValue', event.target.value)
      })
    ])
  }
} }))

let app
beforeEach(() => { mocks.confirm.mockReset(); mocks.api.get.mockReset(); mocks.api.put.mockReset(); copyToClipboard.mockReset() })
afterEach(() => { app?.unmount(); vi.restoreAllMocks() })

it.each(['text', 'markdown', 'image', 'stl', 'openscad'])(
  'uses the normal %s viewer read-only for a historical revision without rendering dependencies', async (kind) => {
    const pinia = createPinia()
    setActivePinia(pinia)
    const workspace = useWorkspaceStore()
    workspace.sessionId = 'session-id'
    workspace.rootIdentity = 'root-id'
    const entry = { kind: 'file', path: 'model.scad', name: 'model.scad', fileId: 'file-id', revision: 1 }
    workspace.viewedEntry = entry
    const preview = vi.spyOn(workspace, 'revisionPreview').mockResolvedValue({ kind, content: 'old source' })
    const livePreview = vi.spyOn(workspace, 'preview')
    const render = vi.spyOn(workspace, 'renderOpenScad')
    const root = document.createElement('div')
    app = createApp({ render: () => h(FileViewerPanel, { entry }) })
    app.use(pinia)
    app.config.globalProperties.$q = { screen: { gt: { xs: true }, lt: { sm: false } } }
    for (const name of ['QToolbar', 'QToolbarTitle', 'QBtn', 'QBtnToggle', 'QTooltip', 'QSeparator', 'QBanner', 'QSpinner', 'QIcon', 'QCard', 'QCardSection', 'QCardActions', 'QItem', 'QItemSection', 'QItemLabel', 'QChip', 'QList']) {
      app.component(name, { render() { return h('div', { ...this.$attrs, role: name === 'QToolbar' ? 'toolbar' : undefined }, this.$slots.default?.()) } })
    }
    app.component('QDialog', { render: () => null })
    app.directive('close-popup', {})
    app.directive('ripple', {})
    app.mount(root)
    for (let tick = 0; tick < 5; tick++) await nextTick()
    expect(preview).toHaveBeenCalledWith(entry.path, 1, 'file-id')
    expect(livePreview).not.toHaveBeenCalled()
    expect(render).not.toHaveBeenCalled()
    expect(root.textContent).toContain('Schreibgeschützt')
    expect(root.querySelectorAll('[role="toolbar"]')).toHaveLength(1)
    expect(root.querySelector('.file-viewer__toolbar')).not.toBeNull()
    expect(root.querySelector('section').getAttribute('aria-label')).toBe('model.scad · Version 1')
    expect(root.querySelector('[aria-label="Datei bearbeiten"]')).toBeNull()
    expect(root.querySelector('[aria-label="STL erzeugen und herunterladen"]')).toBeNull()
    if (kind === 'openscad') expect(root.textContent).toContain('nur den Quelltext')
    if (kind === 'markdown') expect(root.querySelector('article').textContent).toBe('old source')
    if (['text', 'openscad'].includes(kind)) expect(root.querySelector('pre').textContent).toBe('old source')
    if (kind === 'image') expect(root.querySelector('img').getAttribute('src')).toContain('/revisions/1/content?')
    if (kind === 'stl') expect(root.querySelector('[data-model-src]').dataset.modelSrc).toContain('file_id=file-id')
  }
)

it('checks restored personal tabs against current storage before previewing', async () => {
  const pinia = createPinia()
  setActivePinia(pinia)
  useControlCenterStore().sessionId = 'session-id'
  const fileTarget = { scope: 'vfs', rootIdentity: 'a'.repeat(64), path: '/note.txt', name: 'note.txt' }
  mocks.api.get.mockResolvedValue({ data: { binding: 'b'.repeat(64) } })
  const root = document.createElement('div')
  app = createApp(FileViewerApp, { tab: { tabId: 'file-a', kind: 'file', fileTarget } })
  app.use(pinia)
  app.mount(root)
  await vi.waitFor(() => expect(root.textContent).toContain('Speicher wurde gewechselt'))
  expect(mocks.api.get.mock.calls).toEqual([['/vfs/settings']])
})

it('activates a historical revision only after confirmation', async () => {
  const pinia = createPinia()
  setActivePinia(pinia)
  const workspace = useWorkspaceStore()
  workspace.sessionId = 'session-id'
  workspace.scope = 'session'
  workspace.rootIdentity = 'root-id'
  const entry = { kind: 'file', path: 'note.txt', name: 'note.txt' }
  workspace.viewedEntry = entry
  vi.spyOn(workspace, 'preview').mockResolvedValue({ kind: 'text', content: 'current' })
  const state = {
    fileId: 'file-id',
    items: [
      { revision: 2, current: true, sha256: 'b'.repeat(64), createdAt: new Date().toISOString() },
      { revision: 1, current: false, sha256: 'a'.repeat(64), createdAt: new Date().toISOString() }
    ]
  }
  vi.spyOn(workspace, 'loadRevisions').mockImplementation(async (path) => {
    workspace.fileRevisions[path] = state
    return state
  })
  const activate = vi.spyOn(workspace, 'activateRevision').mockResolvedValue({ currentRevision: 1 })
  mocks.confirm.mockResolvedValue(true)
  const root = document.createElement('div')
  app = createApp({ render: () => h(FileViewerPanel, { entry }) })
  app.use(pinia)
  app.config.globalProperties.$q = { screen: { gt: { xs: true }, lt: { sm: false } } }
  for (const name of ['QToolbar', 'QToolbarTitle', 'QBtnToggle', 'QTooltip', 'QSeparator', 'QBanner', 'QSpinner', 'QIcon', 'QCard', 'QCardSection', 'QCardActions', 'QItem', 'QItemSection', 'QItemLabel', 'QChip', 'QList', 'QDialog']) {
    app.component(name, { render() { return h('div', this.$attrs, this.$slots.default?.()) } })
  }
  app.component('QBtn', { render() { return h('button', this.$attrs, this.$slots.default?.()) } })
  app.directive('close-popup', {})
  app.directive('ripple', {})
  app.mount(root)
  await vi.waitFor(() => expect(root.querySelector('textarea')).not.toBeNull())

  root.querySelector('[aria-label="Versionsverlauf öffnen"]').click()
  for (let tick = 0; tick < 3; tick++) await nextTick()
  root.querySelector('[aria-label="Version 1 aktivieren"]').click()
  for (let tick = 0; tick < 3; tick++) await nextTick()

  expect(mocks.confirm).toHaveBeenCalledWith(
    'Soll Version 1 aktiviert werden? Die Datei wird auf diesen Stand gesetzt. Alle Versionen bleiben erhalten.',
    'Version aktivieren?',
    { okLabel: 'Aktivieren', okColor: 'primary' }
  )
  expect(activate).toHaveBeenCalledWith('note.txt', 1, state)
})

async function mountLiveViewer({ kind = 'text', path = 'note.txt', fileAction = null, agentConnected = true, toolbar, viaApp = false, fullscreen = false, fullscreenToggle = false, previewError = null, deletedDiff = false, historical = false, composer } = {}) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const workspace = useWorkspaceStore()
  useControlCenterStore().sessionId = 'session-id'
  workspace.configure({ sessionId: 'session-id', rootIdentity: 'root-id' })
  if (fileAction) useExecutionAgentStore().items = [{
    id: fileAction.executionAgentId, connected: agentConnected,
    operations: ['filesystem.read', 'filesystem.write', 'filesystem.export']
  }]
  workspace.openEntry({ kind: 'file', path, name: path.split('/').at(-1), ...(historical ? { fileId: 'file-id', revision: 1 } : {}) })
  if (previewError) mocks.api.get.mockRejectedValue(previewError)
  else mocks.api.get.mockResolvedValue({ data: { kind, content: 'original', revision: 'a'.repeat(64) } })
  const preview = vi.spyOn(workspace, 'preview')
  const saveFile = vi.spyOn(workspace, 'saveFile')
  const render = vi.spyOn(workspace, 'renderOpenScad').mockResolvedValue(null)
  vi.spyOn(workspace, 'refreshStorageUsage').mockResolvedValue(null)
  const root = document.createElement('div')
  const toggleFullscreen = vi.fn()
  const tab = { tabId: 'file-a', kind: 'file', fileTarget: fileAction
    ? workspace.fileTargetFromAction(fileAction) : workspace.fileTarget(workspace.viewedEntry) }
  if (deletedDiff) {
    useControlCenterStore().fileDiffModes[tab.tabId] = true
    const git = useGitChangesStore()
    git.setContext({ sessionId: 'session-id', executionAgentId: fileAction.executionAgentId, currentDirectory: '/project' })
    const file = { path: 'deleted.txt', status: 'deleted', additions: 0, deletions: 1 }
    Object.assign(git.current, { repository: '/project', files: [file] })
    mocks.api.get.mockResolvedValue({ data: { repository: '/project', file, before: 'old', after: '', reason: null } })
  }
  app = createApp({ render: () => h(
    viaApp ? FileViewerApp : FileViewerPanel,
    viaApp ? { tab } : { entry: workspace.viewedEntry, fullscreen, fullscreenToggle, onToggleFullscreen: toggleFullscreen },
    toolbar ? { toolbar } : undefined
  ) })
  app.use(pinia)
  if (composer) app.provide(fileCommentComposerKey, shallowRef(composer))
  app.config.globalProperties.$q = { screen: { gt: { xs: true }, lt: { sm: false } } }
  for (const name of ['QToolbar', 'QToolbarTitle', 'QTooltip', 'QSeparator', 'QBanner', 'QSpinner', 'QIcon', 'QCard', 'QCardSection', 'QCardActions', 'QItemSection', 'QItemLabel', 'QChip', 'QList']) {
    app.component(name, { render() { return h('div', {
      ...this.$attrs, ...(name === 'QToolbar' ? { role: 'toolbar' } : name === 'QSeparator' ? { role: 'separator' } : {})
    }, [this.$slots.default?.(), this.$slots.action?.()]) } })
  }
  app.component('QItem', {
    props: ['disable', 'clickable'],
    render() { return h('button', { ...this.$attrs, disabled: this.disable, 'aria-disabled': Boolean(this.disable) }, this.$slots.default?.()) }
  })
  app.component('QBtn', {
    props: ['label', 'disable', 'loading'],
    render() { return h('button', { ...this.$attrs, disabled: this.disable || this.loading }, [this.label, this.$slots.default?.()]) }
  })
  app.component('QBtnToggle', {
    props: ['modelValue', 'options'],
    emits: ['update:modelValue'],
    render() {
      return h('div', this.options.map((option) => h('button', {
        ...option.attrs, disabled: option.disable,
        onClick: () => this.$emit('update:modelValue', option.value)
      }, option.label)))
    }
  })
  app.component('QDialog', {
    props: ['modelValue'],
    render() { return this.modelValue ? h('div', this.$slots.default?.()) : null }
  })
  app.directive('close-popup', {})
  app.directive('ripple', {})
  app.mount(root)
  await vi.waitFor(() => expect(root.querySelector('textarea, pre, article, img, audio, [data-model-src], [aria-label="OpenSCAD-Ansicht wählen"], .app-state-message')).not.toBeNull())
  return { root, workspace, preview, saveFile, render, toggleFullscreen }
}

function button(root, label) {
  const element = [...root.querySelectorAll('button')].find((item) =>
    item.textContent.trim() === label || item.getAttribute('aria-label') === label
  )
  expect(element, label).toBeTruthy()
  return element
}

it('switches a historical HTML revision between source and preview', async () => {
  mocks.confirm.mockResolvedValue(true)
  const { root } = await mountLiveViewer({ path: 'report.html', historical: true })
  expect(root.querySelector('pre')?.textContent).toBe('original')
  button(root, 'Vorschau anzeigen').click()
  await vi.waitFor(() => expect(root.querySelector('iframe')).not.toBeNull())
  const frame = root.querySelector('iframe')
  expect([frame.getAttribute('sandbox'), frame.getAttribute('srcdoc').endsWith('original')]).toEqual(['allow-scripts', true])
  button(root, 'Quelltext anzeigen').click()
  await nextTick()
  expect([root.querySelector('iframe'), root.querySelector('pre')?.textContent]).toEqual([null, 'original'])
})

it('plays audio through the binary content endpoint', async () => {
  const { root, workspace } = await mountLiveViewer({ kind: 'audio', path: 'song.mp3' })
  expect(root.querySelector('audio[controls]').getAttribute('src')).toBe(workspace.fileUrl('content', 'song.mp3'))
})

it.each(['image', 'model'])('downloads the original %s from fullscreen instead of its preview', (kind) => {
  const root = document.createElement('div')
  app = createApp({ render: () => h(FileViewerPanel, {
    [kind]: { url: '/preview', downloadUrl: '/original', name: 'file', format: 'stl' }, fullscreen: true
  }) })
  app.use(createPinia())
  app.config.globalProperties.$q = { screen: { gt: { xs: true }, lt: { sm: false } } }
  for (const name of ['QToolbar', 'QToolbarTitle', 'QBtn', 'QBtnToggle', 'QTooltip', 'QSeparator', 'QSpinner', 'QBanner', 'QIcon', 'QItem', 'QItemSection', 'QItemLabel', 'QCard', 'QCardSection', 'QCardActions', 'QChip', 'QList']) {
    app.component(name, { render() { return h('div', this.$attrs, this.$slots.default?.()) } })
  }
  app.component('QDialog', { render: () => null })
  app.directive('close-popup', {})
  app.directive('ripple', {})
  let destination
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function () { destination = this.getAttribute('href') })
  app.mount(root)
  root.querySelector('[icon="download"]').click()
  expect(destination).toBe('/original')
})

it.each(['/image.png', 'blob:local-svg'])('offers fullscreen exit and only safe document navigation for %s', (url) => {
  const root = document.createElement('div')
  const exit = vi.fn()
  app = createApp({ render: () => h(ImageViewerPanel, {
    image: { url, name: 'image.png' }, fullscreen: true, onToggleFullscreen: exit
  }) })
  for (const name of ['QToolbar', 'QToolbarTitle', 'QTooltip', 'QSeparator', 'QSpinner']) {
    app.component(name, { render() { return h('div', this.$attrs, this.$slots.default?.()) } })
  }
  app.component('QBtn', { render() { return h('button', this.$attrs, this.$slots.default?.()) } })
  app.mount(root)

  button(root, 'Vollbild verlassen').click()
  expect(exit).toHaveBeenCalledOnce()
  expect(root.querySelector('[aria-label="Bild in neuem Tab öffnen"]')?.getAttribute('href'))
    .toBe(url.startsWith('blob:') ? undefined : url)
})

it.each(['image', 'text'])('offers an exit for fullscreen %s without enabling the fullscreen toggle', async (kind) => {
  const { root, toggleFullscreen } = await mountLiveViewer({ kind, fullscreen: true })
  button(root, 'Vollbild verlassen').click()
  expect(toggleFullscreen).toHaveBeenCalledOnce()
})

it('explains that a computer output can have been moved or deleted', async () => {
  const error = { response: { status: 404, data: { error: { code: 'file.pathNotFound' } } } }
  const { root } = await mountLiveViewer({
    viaApp: true,
    fileAction: {
      root: 'workspace', executionAgentId: 'original-agent', currentDirectory: '/project',
      path: '/project/_probe2.py', filename: '_probe2.py'
    },
    previewError: error
  })

  expect(root.textContent).toContain('Datei nicht gefunden')
  expect(root.textContent).toContain('Unter „/project/_probe2.py“ ist keine Datei mehr verfügbar.')
  expect(root.textContent).toContain('Sie wurde möglicherweise verschoben oder gelöscht.')
  expect(button(root, 'Erneut versuchen')).toBeTruthy()
})

it('opens a deleted Git file in the existing editor without reading the missing working copy', async () => {
  const { root, preview } = await mountLiveViewer({ viaApp: true, deletedDiff: true, fileAction: {
    root: 'workspace', executionAgentId: 'original-agent', currentDirectory: '/project',
    path: '/project/deleted.txt', filename: 'deleted.txt'
  } })
  await vi.waitFor(() => expect(root.querySelector('[aria-label="Git-Diff"]')?.textContent).toBe('old'))
  expect(preview).not.toHaveBeenCalled()
})

it('refreshes a clean cached source when returning from an updated Git comparison', async () => {
  const { root } = await mountLiveViewer({ viaApp: true, fileAction: {
    root: 'workspace', executionAgentId: 'original-agent', currentDirectory: '/project',
    path: '/project/edited.txt', filename: 'edited.txt'
  } })
  const git = useGitChangesStore()
  git.setContext({ sessionId: 'session-id', executionAgentId: 'original-agent', currentDirectory: '/project' })
  const file = { path: 'edited.txt', status: 'modified', additions: 1, deletions: 1 }
  Object.assign(git.current, { repository: '/project', files: [file] })
  mocks.api.get.mockResolvedValueOnce({ data: { repository: '/project', file, before: 'original', after: 'external', reason: null } })
  useControlCenterStore().fileDiffModes['file-a'] = true
  await vi.waitFor(() => expect(root.querySelector('[aria-label="Git-Diff"]')?.textContent).toBe('original'))
  mocks.api.get.mockResolvedValueOnce({ data: { kind: 'text', content: 'external', revision: 'b'.repeat(64) } })
  useControlCenterStore().fileDiffModes['file-a'] = false
  await vi.waitFor(() => expect(root.querySelector('textarea')?.value).toBe('external'))
})

async function type(root, content) {
  const editor = root.querySelector('textarea')
  editor.value = content
  editor.dispatchEvent(new Event('input', { bubbles: true }))
  await nextTick()
}

async function rejectSave(root) {
  mocks.api.put.mockRejectedValueOnce({ response: { status: 409, data: { error: { code: 'file.changed' } } } })
  await type(root, 'my draft')
  button(root, 'Speichern').click()
  await vi.waitFor(() => expect(button(root, 'Änderungen vergleichen').disabled).toBe(false))
}

it.each(['text', 'markdown'])('opens writable %s in the editor by default and confirms discarding changes', async (kind) => {
  const { root, workspace } = await mountLiveViewer({ kind, path: kind === 'markdown' ? 'note.md' : 'note.txt' })
  expect(root.querySelector('textarea').value).toBe('original')
  expect(root.querySelector('textarea').getAttribute('aria-label')).toBe(kind === 'markdown' ? 'Markdown-Quelltext' : 'Textinhalt')
  expect(workspace.editorActive).toBe(true)
  expect(workspace.editorDirty).toBe(false)
  expect(button(root, 'Speichern').disabled).toBe(true)
  expect(root.querySelectorAll('[role="toolbar"]')).toHaveLength(1)
  expect(root.querySelector('[data-editor-toolbar]')).not.toBeNull()
  expect(root.querySelector('.file-viewer__toolbar')).toBeNull()
  expect(root.querySelectorAll('[role="separator"]')).toHaveLength(1)
  expect(root.querySelector('section').getAttribute('aria-label')).toBe(workspace.viewedEntry.name)
  expect(root.querySelector('[aria-label="Im Vollbild öffnen"]')).toBeNull()

  await type(root, 'my draft')
  expect(workspace.editorDraft).toBe('my draft')
  expect(workspace.editorDirty).toBe(true)
  mocks.confirm.mockResolvedValueOnce(false)
  button(root, 'Änderungen verwerfen').click()
  await nextTick()
  expect(mocks.confirm).toHaveBeenCalledWith(
    'Sollen die ungespeicherten Änderungen verworfen werden?', 'Änderungen verwerfen?', { okLabel: 'Verwerfen' }
  )
  expect(workspace.editorDraft).toBe('my draft')
  expect(workspace.editorDirty).toBe(true)

  mocks.confirm.mockResolvedValueOnce(true)
  button(root, 'Änderungen verwerfen').click()
  await vi.waitFor(() => expect(root.querySelector('textarea').value).toBe('original'))
  expect(workspace.editorActive).toBe(true)
  expect(workspace.editorDirty).toBe(false)
  expect(mocks.api.put).not.toHaveBeenCalled()
})

it('keeps typing during a real store save and uses the saved content as the new dirty baseline', async () => {
  const { root, workspace, saveFile } = await mountLiveViewer()
  let resolveSave
  mocks.api.put.mockImplementationOnce(() => new Promise((resolve) => { resolveSave = resolve }))
  await type(root, 'sent')
  const editor = root.querySelector('textarea')
  button(root, 'Speichern').click()
  await nextTick()
  expect(button(root, 'Speichern').disabled).toBe(true)
  expect(button(root, 'Versionsverlauf öffnen').disabled).toBe(true)
  expect(editor.disabled).toBe(false)
  await type(root, 'original')
  expect(workspace.editorDirty).toBe(false)
  expect(button(root, 'Versionsverlauf öffnen').disabled).toBe(true)
  await type(root, 'typed while saving')
  expect(mocks.api.put).toHaveBeenCalledWith('/workspace/files', {
    path: 'note.txt', content: 'sent', expected_revision: 'a'.repeat(64)
  }, {
    params: { scope: 'session', session_id: 'session-id', root_identity: 'root-id' },
    suppressErrorToast: true
  })
  resolveSave({ data: { revision: 'b'.repeat(64) } })
  await saveFile.mock.results[0].value
  await nextTick()

  expect(root.querySelector('textarea')).toBe(editor)
  expect(editor.value).toBe('typed while saving')
  expect(workspace.editorActive).toBe(true)
  expect(workspace.editorDirty).toBe(true)
  expect(button(root, 'Speichern').disabled).toBe(false)
  expect(workspace.filePreviews['note.txt']).toMatchObject({ content: 'sent', revision: 'b'.repeat(64) })
  await type(root, 'sent')
  expect(workspace.editorDirty).toBe(false)
  await type(root, 'original')
  expect(workspace.editorDirty).toBe(true)
})

it('can reload a known external change after undo returns the draft to its baseline', async () => {
  const { root, workspace } = await mountLiveViewer()
  await type(root, 'my draft')
  workspace.noteFileMutation('note.txt')
  await type(root, 'original')
  expect(workspace.editorDirty).toBe(false)
  expect(workspace.editorExternalChange).toBe(true)
  const banner = root.querySelector('[data-before-content] [role="alert"]')
  expect(banner).not.toBeNull()
  expect(root.querySelector('[role="toolbar"]').compareDocumentPosition(banner) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  expect(banner.compareDocumentPosition(root.querySelector('textarea')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  mocks.api.get.mockResolvedValueOnce({ data: { kind: 'text', content: 'external', revision: 'b'.repeat(64) } })
  button(root, 'Aktuelle Datei laden').click()
  await vi.waitFor(() => expect(root.querySelector('textarea')?.value).toBe('external'))
  expect(workspace.editorActive).toBe(true)
  expect(workspace.editorExternalChange).toBe(false)
  expect(mocks.confirm).not.toHaveBeenCalled()
})

it('compares without caching, leaves cancelled decisions untouched, and adopts a confirmed baseline without saving', async () => {
  const { root, workspace, preview, saveFile } = await mountLiveViewer()
  await rejectSave(root)
  const saveError = root.querySelector('[data-before-content] .file-save-error')
  expect(saveError).not.toBeNull()
  expect(root.querySelector('[role="toolbar"]').compareDocumentPosition(saveError) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  expect(root.querySelectorAll('[role="toolbar"]')).toHaveLength(1)
  workspace.editorExternalChange = true
  const original = workspace.filePreviews['note.txt']
  const latest = { kind: 'text', content: 'external content', revision: 'b'.repeat(64) }
  mocks.api.get.mockResolvedValueOnce({ data: latest })
  button(root, 'Änderungen vergleichen').click()
  await vi.waitFor(() => expect(root.querySelector('[aria-label="Aktuelle Datei"]')?.textContent).toBe(latest.content))
  expect(preview).toHaveBeenLastCalledWith('note.txt', { cache: false })
  expect(root.querySelector('[aria-label="Dein Entwurf"]').textContent).toBe('my draft')
  expect(workspace.filePreviews['note.txt']).toBe(original)
  expect(original.revision).toBe('a'.repeat(64))
  expect(mocks.confirm).not.toHaveBeenCalled()
  await type(root, 'original')
  expect(workspace.editorDirty).toBe(false)
  await type(root, 'my draft')

  for (const label of ['Aktuelle Datei übernehmen', 'Entwurf weiterbearbeiten']) {
    mocks.confirm.mockResolvedValueOnce(false)
    button(root, label).click()
    await nextTick()
    expect(mocks.confirm).toHaveBeenLastCalledWith(
      expect.any(String),
      label === 'Aktuelle Datei übernehmen' ? 'Entwurf verwerfen?' : 'Neue Speichergrundlage übernehmen?',
      { okLabel: label === 'Aktuelle Datei übernehmen' ? 'Verwerfen' : 'Weiterbearbeiten' }
    )
    expect(workspace.filePreviews['note.txt']).toBe(original)
    expect(workspace.filePreviews['note.txt'].revision).toBe('a'.repeat(64))
    expect(workspace.editorDraft).toBe('my draft')
    expect(workspace.editorDirty).toBe(true)
    expect(workspace.editorExternalChange).toBe(true)
    expect(root.querySelector('[aria-label="Aktuelle Datei"]')).not.toBeNull()
    expect(saveFile).toHaveBeenCalledTimes(1)
  }

  let confirmBaseline
  mocks.confirm.mockImplementationOnce(() => new Promise((resolve) => { confirmBaseline = resolve }))
  button(root, 'Entwurf weiterbearbeiten').click()
  await nextTick()
  expect(mocks.confirm).toHaveBeenLastCalledWith(
    expect.any(String), 'Neue Speichergrundlage übernehmen?', { okLabel: 'Weiterbearbeiten' }
  )
  expect(workspace.filePreviews['note.txt']).toBe(original)
  confirmBaseline(true)
  await vi.waitFor(() => expect(root.querySelector('[aria-label="Aktuelle Datei"]')).toBeNull())
  expect(workspace.filePreviews['note.txt']).toEqual(latest)
  expect(workspace.editorDraft).toBe('my draft')
  expect(workspace.editorActive).toBe(true)
  expect(workspace.editorDirty).toBe(true)
  expect(workspace.editorExternalChange).toBe(false)
  expect(mocks.api.put).toHaveBeenCalledTimes(1)
  await type(root, latest.content)
  expect(workspace.editorDirty).toBe(false)
  await type(root, 'my draft')
  mocks.api.put.mockResolvedValueOnce({ data: { revision: 'c'.repeat(64) } })
  button(root, 'Speichern').click()
  await saveFile.mock.results[1].value
  await nextTick()
  expect(saveFile).toHaveBeenLastCalledWith('note.txt', 'my draft', latest.revision)
  expect(workspace.editorDirty).toBe(false)
})

it.each(['path', 'tab', 'context'])('ignores a late conflict comparison after a %s change', async (change) => {
  const { root, workspace, preview } = await mountLiveViewer()
  workspace.activeFileTabId = 'file-a'
  await rejectSave(root)
  let resolveLatest
  mocks.api.get.mockImplementationOnce(() => new Promise((resolve) => { resolveLatest = resolve }))
  button(root, 'Änderungen vergleichen').click()
  const pending = preview.mock.results.at(-1).value
  const next = { kind: 'text', content: 'other original', revision: 'c'.repeat(64) }
  mocks.api.get.mockResolvedValue({ data: next })
  if (change === 'tab') {
    workspace.activateFileTab({
      tabId: 'file-b', kind: 'file',
      fileTarget: { scope: 'session', path: 'other.txt', name: 'other.txt', rootIdentity: 'root-id', readOnly: false }
    })
  } else {
    if (change === 'context') workspace.configure({ sessionId: 'other-session', rootIdentity: 'other-root' })
    workspace.openEntry({ kind: 'file', path: 'other.txt', name: 'other.txt' })
  }
  await vi.waitFor(() => expect(root.querySelector('textarea')?.value).toBe(next.content))
  await type(root, 'other draft')
  resolveLatest({ data: { kind: 'text', content: 'late external content', revision: 'b'.repeat(64) } })
  await pending
  await nextTick()

  expect(root.querySelector('[aria-label="Aktuelle Datei"]')).toBeNull()
  expect(workspace.viewedEntry.path).toBe('other.txt')
  expect(workspace.filePreviews['other.txt']).toEqual(next)
  expect(root.querySelector('textarea').value).toBe('other draft')
  expect(workspace.editorActive).toBe(true)
  expect(workspace.editorDirty).toBe(true)
  expect(mocks.confirm).not.toHaveBeenCalled()
  expect(mocks.api.put).toHaveBeenCalledTimes(1)
})

it('opens a computer file action after its agent connects and saves to its original computer', async () => {
  const { root, saveFile } = await mountLiveViewer({
    viaApp: true,
    agentConnected: false,
    fileAction: {
      root: 'workspace', executionAgentId: 'original-agent', currentDirectory: '/project',
      path: '/project/note.txt', filename: 'note.txt'
    }
  })
  useExecutionAgentStore().items[0].connected = true
  await vi.waitFor(() => expect(root.querySelector('textarea')?.value).toBe('original'))
  mocks.api.put.mockResolvedValue({ data: { revision: 'b'.repeat(64) } })
  await type(root, 'edited')
  expect(saveFile).not.toHaveBeenCalled()
  button(root, 'Speichern').click()
  await vi.waitFor(() => expect(mocks.api.put).toHaveBeenCalledWith('/workspace/files', {
    path: '/project/note.txt', content: 'edited', expected_revision: 'a'.repeat(64)
  }, {
    params: { scope: 'filesystem', session_id: 'session-id', execution_agent_id: 'original-agent', current_directory: '/project' },
    suppressErrorToast: true
  }))
})

it('opens the writable OpenSCAD source in the editor and blocks returning to 3D while dirty or saving', async () => {
  const { root, workspace, render, saveFile } = await mountLiveViewer({ kind: 'openscad', path: 'model.scad' })
  expect(workspace.editorActive).toBe(false)
  expect(root.querySelector('textarea')).toBeNull()
  expect(render).toHaveBeenCalledTimes(1)
  expect(root.querySelectorAll('[role="toolbar"]')).toHaveLength(1)
  expect(root.querySelector('.file-viewer__toolbar')).not.toBeNull()
  button(root, 'OpenSCAD-Quelltext anzeigen').click()
  await vi.waitFor(() => expect(root.querySelector('textarea')?.value).toBe('original'))
  expect(workspace.editorActive).toBe(true)
  expect(root.querySelectorAll('[role="toolbar"]')).toHaveLength(1)
  expect(root.querySelector('.file-viewer__toolbar')).toBeNull()
  expect(button(root, 'OpenSCAD-3D-Modell anzeigen').closest('[data-file-menu]')).not.toBeNull()
  await type(root, 'cube(2);')
  expect(button(root, 'OpenSCAD-3D-Modell anzeigen').disabled).toBe(true)
  button(root, 'OpenSCAD-3D-Modell anzeigen').click()
  expect(workspace.editorDraft).toBe('cube(2);')
  expect(workspace.editorActive).toBe(true)
  expect(render).toHaveBeenCalledTimes(1)

  let resolveSave
  mocks.api.put.mockImplementationOnce(() => new Promise((resolve) => { resolveSave = resolve }))
  button(root, 'Speichern').click()
  await type(root, 'original')
  expect(workspace.editorDirty).toBe(false)
  expect(button(root, 'OpenSCAD-3D-Modell anzeigen').disabled).toBe(true)
  button(root, 'OpenSCAD-3D-Modell anzeigen').click()
  expect(workspace.editorActive).toBe(true)
  resolveSave({ data: { revision: 'b'.repeat(64) } })
  await saveFile.mock.results[0].value
  await type(root, 'cube(2);')
  button(root, 'OpenSCAD-3D-Modell anzeigen').click()
  await nextTick()
  expect(workspace.editorActive).toBe(false)
  expect(root.querySelector('textarea')).toBeNull()
  expect(root.querySelectorAll('[role="toolbar"]')).toHaveLength(1)
  expect(root.querySelector('.file-viewer__toolbar')).not.toBeNull()
  expect(render).toHaveBeenCalledTimes(2)
})

it.each(['image', 'stl'])('keeps the default toolbar for a current %s preview', async (kind) => {
  const { root } = await mountLiveViewer({ kind })
  expect(root.querySelectorAll('[role="toolbar"]')).toHaveLength(1)
  expect(root.querySelector('.file-viewer__toolbar')).not.toBeNull()
  expect(root.querySelector('[data-editor-toolbar]')).toBeNull()
  expect(button(root, 'Datei herunterladen').disabled).toBe(false)
})

it.each(['text', 'image'])('forwards an app toolbar that replaces the %s toolbar and keeps the region labelled', async (kind) => {
  const { root, workspace } = await mountLiveViewer({
    kind, viaApp: true, toolbar: () => h('div', { role: 'toolbar', 'data-app-toolbar': '' }, 'App-Werkzeuge')
  })
  expect(root.querySelectorAll('[role="toolbar"]')).toHaveLength(1)
  expect(root.querySelector('[data-app-toolbar]')).not.toBeNull()
  expect(root.querySelector('.file-viewer__toolbar, [data-editor-toolbar]')).toBeNull()
  expect(root.querySelectorAll('[role="separator"]')).toHaveLength(1)
  expect(root.querySelector('section').getAttribute('aria-label')).toBe('note.txt')
  expect(root.querySelector('section').hasAttribute('aria-labelledby')).toBe(false)
  expect(root.querySelector(kind === 'text' ? 'textarea' : 'img')).not.toBeNull()
  if (kind === 'text') {
    workspace.editorExternalChange = true
    await nextTick()
    expect(root.querySelector('[data-before-content] [role="alert"]')).not.toBeNull()
    expect(root.querySelectorAll('[role="toolbar"]')).toHaveLength(1)
  }
})

it('does not forward an absent app toolbar over the editor default', async () => {
  const { root } = await mountLiveViewer({ viaApp: true })
  expect(root.querySelectorAll('[role="toolbar"]')).toHaveLength(1)
  expect(root.querySelector('[data-editor-toolbar]')).not.toBeNull()
})

it('adds the saved file from the editor menu to the active chat draft', async () => {
  const { root } = await mountLiveViewer({ viaApp: true, composer: {
    available: shallowRef(true), attachmentScope: shallowRef('draft'),
    attachFile: file => useChatStore().addAttachmentFiles([file])
  } })
  const chat = useChatStore()
  chat.draftOwnerUserId = 'owner'
  chat.current = { id: 'session-id' }
  await nextTick()
  mocks.api.get.mockResolvedValueOnce({ data: new Blob(['original']) })
  button(root.querySelector('[data-file-menu]'), 'Zum Chat hinzufügen').click()
  await vi.waitFor(() => expect(chat.activeAttachmentDraft.map(item => item.file.name)).toEqual(['note.txt']))
})

it('uses existing file actions from the editor menu without exporting an unsaved PDF or switching versions', async () => {
  const { root, workspace, toggleFullscreen } = await mountLiveViewer({ kind: 'markdown', path: 'note.md', fullscreenToggle: true })
  const download = vi.spyOn(workspace, 'download').mockImplementation(() => {})
  const revisions = vi.spyOn(workspace, 'loadRevisions').mockResolvedValue(null)
  const menu = root.querySelector('[data-file-menu]')
  expect(button(menu, 'Markdown als PDF speichern').getAttribute('href')).toBe('/print')
  expect(button(menu, 'Markdown als PDF speichern').getAttribute('rel')).toBe('noopener noreferrer')
  expect(button(menu, 'Markdown als PDF speichern').disabled).toBe(false)
  button(menu, 'Versionsverlauf öffnen').click()
  await nextTick()
  expect(revisions).toHaveBeenCalledWith('note.md')

  await type(root, 'unsaved draft')
  expect(button(menu, 'Markdown als PDF speichern').disabled).toBe(true)
  expect(button(menu, 'Versionsverlauf öffnen').disabled).toBe(true)
  button(menu, 'Versionsverlauf öffnen').click()
  expect(revisions).toHaveBeenCalledTimes(1)
  button(menu, 'Dateiinhalt kopieren').click()
  expect(copyToClipboard).toHaveBeenCalledWith('unsaved draft')
  button(menu, 'Datei herunterladen').click()
  expect(download).toHaveBeenCalledWith('note.md')
  button(menu, 'Im Vollbild öffnen').click()
  expect(toggleFullscreen).toHaveBeenCalledTimes(1)
  expect(workspace.filePreviews['note.md'].content).toBe('original')
})
