// @vitest-environment jsdom
import { createApp, h, nextTick, shallowReactive } from 'vue'
import { Quasar, ClosePopup, Dialog, QBtn, QCard, QCardActions, QCardSection, QDialog, QIcon, QInput, QItem, QItemLabel, QItemSection, QList, QMenu, QSeparator, QSpace, QSpinner, QToolbar, QTooltip } from 'quasar'
import { EditorView } from '@codemirror/view'
import { Text } from '@codemirror/state'
import { isolateHistory, redo, undo, undoDepth } from '@codemirror/commands'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import WorkspaceFileEditor from '../src/features/files/components/WorkspaceFileEditor.vue'
import { captureFileAnchor, fileCommentScope, readFileComments, resolveFileAnchor, updateFileCommentAnchor, writeFileComment } from '../src/features/files/file-comments'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))

const rangeGeometry = Object.fromEntries(['getBoundingClientRect', 'getClientRects'].map((name) => [
  name, Object.getOwnPropertyDescriptor(Range.prototype, name)
]))
const pendingFrames = new Set()
let app, root, resizeEditor

function cancelFrame(handle) {
  window.clearTimeout(handle)
  pendingFrames.delete(handle)
}

beforeEach(() => {
  // jsdom has no layout engine; keep CodeMirror's real measurement scheduling.
  vi.stubGlobal('scrollTo', vi.fn())
  Object.defineProperties(Range.prototype, {
    getBoundingClientRect: { configurable: true, value: () => new DOMRect(0, 0, 1, 16) },
    getClientRects: { configurable: true, value: () => [new DOMRect(0, 0, 1, 16)] }
  })
  vi.stubGlobal('requestAnimationFrame', (callback) => {
    const handle = window.setTimeout(() => {
      pendingFrames.delete(handle)
      callback(performance.now())
    }, 16)
    pendingFrames.add(handle)
    return handle
  })
  vi.stubGlobal('cancelAnimationFrame', cancelFrame)
})

afterEach(() => {
  app?.unmount()
  root?.remove()
  document.body.classList.remove('body--dark', 'body--light')
  // Vue transitions can leave frames queued even after unmounting.
  pendingFrames.forEach(cancelFrame)
  vi.unstubAllGlobals()
  for (const [name, descriptor] of Object.entries(rangeGeometry)) {
    if (descriptor) Object.defineProperty(Range.prototype, name, descriptor)
    else delete Range.prototype[name]
  }
})

async function mountEditor(initial = {}) {
  const props = shallowReactive({ modelValue: 'alpha alpha', filename: 'note.txt', dirty: true, ...initial })
  const onContent = vi.fn((content) => { props.modelValue = content })
  const onSession = vi.fn()
  const onSave = vi.fn()
  const onCancel = vi.fn()
  root = document.createElement('div')
  document.body.append(root)
  app = createApp({ render: () => h(WorkspaceFileEditor, {
    ...props, 'onUpdate:modelValue': onContent, 'onUpdate:session': onSession,
    'onUpdate:diffActive': (value) => { props.diffActive = value }, onSave, onCancel
  }) })
  app.use(Quasar, {
    components: { QBtn, QCard, QCardActions, QCardSection, QDialog, QIcon, QInput, QItem, QItemLabel, QItemSection, QList, QMenu, QSeparator, QSpace, QSpinner, QToolbar, QTooltip },
    directives: { ClosePopup }, plugins: { Dialog }, config: { dark: false }
  })
  app.config.globalProperties.$q.dark.set(false)
  app.component('QResizeObserver', { setup(_props, { emit }) { resizeEditor = (width) => emit('resize', { width }); return () => null } })
  app.mount(root)
  await nextTick()
  const view = EditorView.findFromDOM(root.querySelector('.cm-editor'))
  expect(view).toBeInstanceOf(EditorView)
  return { props, view, onContent, onSession, onSave, onCancel }
}

function keydown(target, key, ctrlKey = false) {
  const event = new KeyboardEvent('keydown', { key, ctrlKey, bubbles: true, cancelable: true })
  target.dispatchEvent(event)
  return event
}

function button(label, container = root) {
  const element = [...container.querySelectorAll('button')].find((item) =>
    item.textContent.trim() === label || item.getAttribute('aria-label') === label
  )
  expect(element, label).toBeTruthy()
  return element
}

it('saves an editor selection, can jump back and reattach it without editing the file', async () => {
  const scope = fileCommentScope('owner', { scope: 'session', rootIdentity: 'root', path: 'note.txt' })
  const attach = vi.fn()
  try {
    const { view, props, onContent } = await mountEditor({ commentScope: scope, canAttachComment: true, onAttachComment: attach })
    view.dispatch({ selection: { anchor: 6, head: 11 } })
    await nextTick()
    expect(root.querySelector('.workspace-editor__actions [aria-label="Auswahl kommentieren"]')).toBeNull()
    button('Weitere Editor-Aktionen').click()
    const menuAction = () => [...document.querySelectorAll('.file-actions-menu .q-item')]
      .find(item => item.textContent.includes('Auswahl kommentieren'))
    await vi.waitFor(() => expect(menuAction()).toBeDefined())
    menuAction().click()
    await vi.waitFor(() => expect(document.querySelector('textarea[aria-label="Kommentar"]')).not.toBeNull())
    expect(document.querySelector('.q-dialog textarea[aria-label="Kommentar"]')).not.toBeNull()
    const input = document.querySelector('textarea[aria-label="Kommentar"]')
    input.value = 'Bitte prüfen.'
    input.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    button('Speichern und zum Chatentwurf hinzufügen', document.body).click()
    await nextTick()
    expect(attach).toHaveBeenLastCalledWith({ text: 'alpha', comment: 'Bitte prüfen.', file: {
      path: 'note.txt', firstLine: 1, lastLine: 1, commentId: readFileComments(scope)[0].id
    } })
    expect(onContent).not.toHaveBeenCalled()
    button('Zum Chatentwurf hinzufügen', document.body).click()
    expect(attach).toHaveBeenCalledTimes(2)
    button('Kommentare schließen', document.body).click()
    view.dispatch({ selection: { anchor: 0 } })
    props.commentJump = { commentId: readFileComments(scope)[0].id }
    await nextTick()
    expect(view.state.selection.main).toMatchObject({ from: 6, to: 11 })
    expect(root.querySelector('.cm-file-comment-mark').textContent).toBe('alpha')
    view.dispatch({ changes: { from: 0, insert: 'new line\n' } })
    await nextTick()
    expect(root.querySelector('.cm-file-comment-mark').closest('.cm-line').textContent).toBe('alpha alpha')
    props.savedContent = props.modelValue
    await nextTick()
    expect(readFileComments(scope)[0].anchor).toMatchObject({ firstLine: 2, from: 15 })
    props.modelValue = 'No matching text'
    await nextTick()
    expect(root.querySelector('.cm-file-comment-mark')).toBeNull()
    await vi.waitFor(() => expect(document.body.textContent).toContain('Textstelle nicht mehr gefunden'))
  } finally {
    localStorage.clear()
  }
})

it('keeps the original excerpt when the file reloads while a comment is being written', async () => {
  const scope = fileCommentScope('owner', { scope: 'session', rootIdentity: 'root', path: 'note.txt' })
  try {
    const { props, view } = await mountEditor({ commentScope: scope, modelValue: 'alpha tail' })
    view.dispatch({ selection: { anchor: 0, head: 5 } })
    view.contentDOM.dispatchEvent(new KeyboardEvent('keydown', { key: 'm', ctrlKey: true, altKey: true, bubbles: true }))
    await vi.waitFor(() => expect(document.querySelector('textarea[aria-label="Kommentar"]')).not.toBeNull())
    const input = document.querySelector('textarea[aria-label="Kommentar"]')
    input.value = 'About alpha'
    input.dispatchEvent(new Event('input', { bubbles: true }))
    props.modelValue = 'omega tail'
    await nextTick()
    button('Kommentar speichern', document.body).click()
    expect(readFileComments(scope).map(item => item.anchor.text)).toEqual(['alpha'])
  } finally {
    localStorage.clear()
  }
})

it('updates the stored position without reverting a newer edit or restoring a deleted comment', () => {
  const scope = fileCommentScope('owner', { scope: 'session', rootIdentity: 'root', path: 'note.txt' })
  try {
    const anchor = captureFileAnchor(Text.of(['alpha tail']), 0, 5)
    const previous = writeFileComment(scope, { anchor, body: 'Old body' })
    writeFileComment(scope, { ...previous, body: 'New body' })
    updateFileCommentAnchor(scope, previous, { ...anchor, from: 6 })
    const [updated] = readFileComments(scope)
    localStorage.clear()
    const deleted = updateFileCommentAnchor(scope, previous, anchor)
    expect([updated.body, updated.anchor.from, deleted, readFileComments(scope)]).toEqual(['New body', 6, null, []])
  } finally {
    localStorage.clear()
  }
})

it('does not move the comment to an identical copy when the marked copy was deleted externally', () => {
  const section = `${'a'.repeat(40)}selected${'b'.repeat(40)}`
  const doc = Text.of([section, section])
  const anchor = captureFileAnchor(doc, 40, 48)
  expect(resolveFileAnchor(anchor, doc.toString())).toEqual({ from: 40, to: 48 })
  expect(resolveFileAnchor(anchor, section)).toBeNull()
})

it('opens the shared comment field beside a visible desktop selection instead of opening a dialog', async () => {
  const scope = fileCommentScope('owner', { scope: 'session', rootIdentity: 'root', path: 'note.txt' })
  const { view } = await mountEditor({ commentScope: scope })
  vi.spyOn(view.scrollDOM, 'getBoundingClientRect').mockReturnValue(new DOMRect(100, 100, 520, 450))
  const textBox = new DOMRect(180, 220, 60, 20)
  vi.spyOn(Range.prototype, 'getClientRects').mockReturnValue([textBox])
  vi.spyOn(view, 'coordsAtPos').mockReturnValue(textBox)
  view.dispatch({ selection: { anchor: 0, head: 5 } })
  await vi.waitFor(() => expect(document.querySelector('[aria-label="Markierten Text kommentieren"]')).not.toBeNull())
  button('Markierten Text kommentieren', document.body).click()
  await vi.waitFor(() => expect(document.querySelector('.q-menu textarea[aria-label="Kommentar"]')).not.toBeNull())
})

it('does not open annotations from another account or the same path on another computer', () => {
  const target = { scope: 'filesystem', executionAgentId: 'original', path: '/note.txt' }
  const scope = fileCommentScope('owner', target)
  try {
    writeFileComment(scope, { body: 'Private annotation' })
    expect(readFileComments(fileCommentScope('other', target))).toEqual([])
    expect(readFileComments(fileCommentScope('owner', { ...target, executionAgentId: 'different' }))).toEqual([])
  } finally {
    localStorage.clear()
  }
})

it('replaces the split diff with a single read-only unified view when the pane narrows', async () => {
  const { props, view, onSave } = await mountEditor({ comparison: { before: 'old\n', after: 'new\n', reason: null }, diffActive: false })
  view.dispatch({ changes: { from: 0, insert: 'draft ' } })
  button('Git-Diff umschalten').click()
  resizeEditor(1000)
  await vi.waitFor(() => expect(root.querySelectorAll('.cm-mergeView')).toHaveLength(1))
  resizeEditor(390)
  await vi.waitFor(() => {
    expect(root.querySelectorAll('.cm-mergeView')).toHaveLength(0)
    expect(root.querySelectorAll('.cm-editor')).toHaveLength(2)
  })
  const diff = EditorView.findFromDOM(root.querySelector('[aria-label="Git-Vergleich mit HEAD"] .cm-editor'))
  expect(diff.state.readOnly).toBe(true)
  keydown(diff.contentDOM, 's', true)
  expect(onSave).not.toHaveBeenCalled()
  button('Git-Diff umschalten').click()
  await nextTick()
  expect(props.modelValue).toBe('draft alpha alpha')
  undo(view)
  expect(props.modelValue).toBe('alpha alpha')
})

it('emits DOM typing and provides German search/replace with Ctrl+F/H/S and contained Escape', async () => {
  const { view, props, onContent, onSave } = await mountEditor()
  expect(view.contentDOM.getAttribute('aria-label')).toBe('Textinhalt')
  expect(onContent).not.toHaveBeenCalled()

  // Synthetic keys do not edit contenteditable in jsdom. Apply the browser's DOM mutation.
  const text = view.contentDOM.querySelector('.cm-line').firstChild
  text.textContent += '!'
  document.getSelection().collapse(text, text.textContent.length)
  view.contentDOM.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText', data: '!' }))
  await vi.waitFor(() => expect(onContent).toHaveBeenLastCalledWith('alpha alpha!'))
  await nextTick()

  expect(keydown(view.contentDOM, 'f', true).defaultPrevented).toBe(true)
  await nextTick()
  const panel = root.querySelector('.cm-search')
  const search = panel.querySelector('input[aria-label="Suchen"]')
  const replace = panel.querySelector('input[aria-label="Ersetzen"]')
  expect(search.placeholder).toBe('Suchen')
  expect(replace.placeholder).toBe('Ersetzen')
  expect([...panel.querySelectorAll('label')].map((label) => label.textContent)).toEqual([
    'Groß-/Kleinschreibung', 'Regulärer Ausdruck', 'Ganzes Wort'
  ])
  button('Alle auswählen', panel)
  button('Schließen', panel)
  search.value = 'alpha'
  search.dispatchEvent(new Event('change', { bubbles: true }))
  replace.value = 'beta'
  replace.dispatchEvent(new Event('change', { bubbles: true }))
  button('Weiter', panel).click()
  expect(view.state.selection.main).toMatchObject({ from: 0, to: 5 })
  button('Zurück', panel).click()
  expect(view.state.selection.main).toMatchObject({ from: 6, to: 11 })
  button('Ersetzen', panel).click()
  expect(onContent).toHaveBeenLastCalledWith('alpha beta!')
  button('Alle ersetzen', panel).click()
  expect(onContent).toHaveBeenLastCalledWith('beta beta!')
  await nextTick()

  const escaped = vi.fn()
  root.addEventListener('keydown', escaped)
  keydown(search, 'Escape')
  expect(root.querySelector('.cm-search')).toBeNull()
  keydown(view.contentDOM, 'Escape')
  expect(escaped).not.toHaveBeenCalled()
  root.removeEventListener('keydown', escaped)

  expect(keydown(view.contentDOM, 'h', true).defaultPrevented).toBe(true)
  await nextTick()
  expect(root.querySelector('.cm-search input[aria-label="Ersetzen"]')).not.toBeNull()
  button('Schließen').click()
  button('Suchen und ersetzen').click()
  await nextTick()
  expect(root.querySelector('.cm-search')).not.toBeNull()

  expect(keydown(view.contentDOM, 's', true).defaultPrevented).toBe(true)
  expect(onSave).toHaveBeenCalledOnce()
  props.saving = true
  await nextTick()
  expect(keydown(view.contentDOM, 's', true).defaultPrevented).toBe(true)
  props.saving = false
  props.dirty = false
  await nextTick()
  expect(keydown(view.contentDOM, 's', true).defaultPrevented).toBe(true)
  expect(onSave).toHaveBeenCalledOnce()
})

it.each([
  ['CRLF', 'alpha\r\nbeta\r\n'],
  ['BOM', '\ufeffalpha\nbeta\n'],
  ['BOM and mixed line endings', '\ufeffalpha\r\nbeta\ngamma\rdelta\r\n']
])('preserves %s on open and edit without emitting a normalized baseline', async (_, content) => {
  const { view, onContent, onSession } = await mountEditor({ modelValue: content })
  expect(view.state.sliceDoc()).toBe(content)
  expect(onContent).not.toHaveBeenCalled()
  const from = view.state.sliceDoc().indexOf('alpha')
  view.dispatch({ changes: { from, to: from + 5, insert: 'ALPHA' }, userEvent: 'input.type' })
  await nextTick()
  const edited = content.replace('alpha', 'ALPHA')
  expect(view.state.sliceDoc()).toBe(edited)
  expect(onContent).toHaveBeenCalledExactlyOnceWith(edited)
  expect(onSession.mock.lastCall[0].bytes).toBe(new TextEncoder().encode(edited).byteLength)
  expect(undo(view)).toBe(true)
  expect(onContent).toHaveBeenLastCalledWith(content)
})

it('restores cursor and undo/redo with fresh listeners and keeps history through theme changes', async () => {
  const first = await mountEditor({ modelValue: 'alpha\nbeta' })
  first.view.dispatch({ changes: { from: 5, insert: '!' }, selection: { anchor: 6 }, userEvent: 'input.type' })
  first.view.dispatch({ selection: { anchor: 9 } })
  await nextTick()
  const saved = first.onSession.mock.lastCall[0]
  expect(saved).toMatchObject({ line: 2, column: 3 })
  expect(undoDepth(saved.state)).toBe(1)
  app.unmount()
  root.remove()
  first.onContent.mockClear()
  first.onSession.mockClear()

  const restored = await mountEditor({ modelValue: 'alpha!\nbeta', session: saved })
  expect(restored.view).not.toBe(first.view)
  expect(restored.view.state.selection.main.head).toBe(9)
  expect(undoDepth(restored.view.state)).toBe(1)
  expect(restored.onContent).not.toHaveBeenCalled()

  for (const dark of [true, false]) {
    app.config.globalProperties.$q.dark.set(dark)
    await nextTick()
    expect(restored.view.state.facet(EditorView.darkTheme)).toBe(dark)
    expect(restored.view.state.selection.main.head).toBe(9)
    expect(undoDepth(restored.view.state)).toBe(1)
    expect(restored.onContent).not.toHaveBeenCalled()
  }

  restored.onSession.mockClear()
  expect(undo(restored.view)).toBe(true)
  await nextTick()
  expect(restored.onContent).toHaveBeenCalledExactlyOnceWith('alpha\nbeta')
  expect(restored.onSession.mock.lastCall[0].state).toBe(restored.view.state)
  expect(redo(restored.view)).toBe(true)
  await nextTick()
  expect(restored.onContent).toHaveBeenLastCalledWith('alpha!\nbeta')
  restored.view.dispatch({ changes: { from: restored.view.state.doc.length, insert: '?' }, userEvent: 'input.type' })
  await nextTick()
  expect(restored.onContent).toHaveBeenLastCalledWith('alpha!\nbeta?')
  expect(first.onContent).not.toHaveBeenCalled()
  expect(first.onSession).not.toHaveBeenCalled()
})

it('keeps the original separator when edits leave only CRLF in a mixed-ending document', async () => {
  const first = await mountEditor({ modelValue: 'a\r\nb\n' })
  first.view.dispatch({ changes: { from: 4, to: 5 }, userEvent: 'delete.backward' })
  await nextTick()
  const saved = first.onSession.mock.lastCall[0]
  app.unmount()
  root.remove()
  const restored = await mountEditor({ modelValue: 'a\r\nb', session: saved })
  expect(restored.view.state.sliceDoc()).toBe('a\r\nb')
  restored.view.dispatch({ changes: { from: 4, insert: '!' }, userEvent: 'input.type', annotations: isolateHistory.of('before') })
  expect(restored.onContent).toHaveBeenLastCalledWith('a\r\nb!')
  expect(undo(restored.view)).toBe(true)
  expect(restored.onContent).toHaveBeenLastCalledWith('a\r\nb')
})

it('previews the unsaved Markdown draft safely without replacing the editor', async () => {
  const { view, onContent, onSave } = await mountEditor({ markdown: true, modelValue: '# Original' })
  expect(view.contentDOM.getAttribute('aria-label')).toBe('Markdown-Quelltext')
  const draft = [
    '# Entwurf', '', '**Ungespeichert**', '',
    '<script>alert(1)</script>', '<img src="x" onerror="alert(2)">', '',
    '[Gefahr](javascript:alert(3))', '', '![Extern](https://example.com/pixel.png)'
  ].join('\n')
  view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: draft }, userEvent: 'input.type' })
  await nextTick()
  button('Markdown-Vorschau').click()
  await nextTick()
  const preview = root.querySelector('.workspace-editor__preview')
  expect(preview.querySelector('h1')?.textContent).toBe('Entwurf')
  expect(preview.querySelector('strong')?.textContent).toBe('Ungespeichert')
  expect(preview.textContent).toContain('[Bild: Extern]')
  expect(preview.textContent).not.toContain('Original')
  expect(preview.querySelector('script, img, [onerror], a[href^="javascript:"], [data-markdown-image]')).toBeNull()
  expect(root.querySelector('.workspace-editor__source').style.display).toBe('none')
  expect(onContent).toHaveBeenCalledExactlyOnceWith(draft)
  expect(onSave).not.toHaveBeenCalled()

  button('Markdown-Vorschau').click()
  await nextTick()
  expect(root.querySelector('.workspace-editor__preview')).toBeNull()
  expect(EditorView.findFromDOM(root.querySelector('.cm-editor'))).toBe(view)
  expect(undo(view)).toBe(true)
  expect(onContent).toHaveBeenLastCalledWith('# Original')
})

it('asks before previewing unsaved HTML and keeps the editor on cancellation', async () => {
  const { view, onSave } = await mountEditor({ html: true, filename: 'report.html', modelValue: '<p>Original</p>' })
  view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: '<p>Entwurf</p>' }, userEvent: 'input.type' })
  await nextTick()
  button('Vorschau anzeigen').click()
  await vi.waitFor(() => button('Abbrechen', document.body))
  button('Abbrechen', document.body).click()
  await vi.waitFor(() => expect(document.body.textContent).not.toContain('Interaktive Vorschau ausführen?'))
  expect(root.querySelector('iframe')).toBeNull()
  expect(EditorView.findFromDOM(root.querySelector('.cm-editor'))).toBe(view)
  button('Vorschau anzeigen').click()
  await vi.waitFor(() => button('Ausführen', document.body))
  button('Ausführen', document.body).click()
  const frame = await vi.waitFor(() => {
    const iframe = root.querySelector('iframe')
    expect(iframe).not.toBeNull()
    return iframe
  })
  expect(frame.getAttribute('srcdoc')).toContain('<p>Entwurf</p>')
  expect(onSave).not.toHaveBeenCalled()
})

it('uses real undo/redo icon actions independently of saving and keeps discard in the menu', async () => {
  const { props, view, onContent, onCancel } = await mountEditor({ dirty: false, markdown: true })
  expect(root.querySelectorAll('[aria-label="Editor-Werkzeuge"]')).toHaveLength(1)
  expect(button('Speichern').disabled).toBe(true)
  expect(button('Rückgängig').disabled).toBe(true)
  expect(button('Wiederholen').disabled).toBe(true)
  expect(root.querySelector('[aria-label="Änderungen verwerfen"]')).toBeNull()
  view.dispatch({ changes: { from: 0, insert: 'new ' }, userEvent: 'input.type' })
  await nextTick()
  expect(button('Rückgängig').disabled).toBe(false)
  props.saving = true
  button('Markdown-Vorschau').click()
  await nextTick()
  button('Rückgängig').click()
  await nextTick()
  await nextTick()
  expect(onContent).toHaveBeenLastCalledWith('alpha alpha')
  expect(root.querySelector('.workspace-editor__preview')).toBeNull()
  expect(button('Rückgängig').disabled).toBe(true)
  expect(button('Wiederholen').disabled).toBe(false)
  button('Wiederholen').click()
  await nextTick()
  await nextTick()
  expect(onContent).toHaveBeenLastCalledWith('new alpha alpha')
  expect(onCancel).not.toHaveBeenCalled()

  props.saving = false
  props.dirty = true
  await nextTick()
  button('Weitere Editor-Aktionen').click()
  await vi.waitFor(() => expect(document.querySelector('[aria-label="Zeilenumbruch umschalten"]')).not.toBeNull())
  document.querySelector('[aria-label="Zeilenumbruch umschalten"]').click()
  await nextTick()
  expect(button('Zeilenumbruch').getAttribute('aria-pressed')).toBe('true')
  expect(onCancel).not.toHaveBeenCalled()
  await vi.waitFor(() => expect(document.querySelector('[aria-label="Änderungen verwerfen"]')).toBeNull())
  button('Weitere Editor-Aktionen').click()
  await vi.waitFor(() => expect(document.querySelector('[aria-label="Änderungen verwerfen"]')).not.toBeNull())
  document.querySelector('[aria-label="Änderungen verwerfen"]').click()
  expect(onCancel).toHaveBeenCalledOnce()
})
