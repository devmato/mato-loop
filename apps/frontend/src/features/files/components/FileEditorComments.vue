<template>
  <div class="file-editor-comments">
    <div v-if="panel === 'list'" class="file-editor-comments__panel app-surface-tonal scroll" aria-label="Dateikommentare" @keydown.esc.stop.prevent="close(true)">
      <div class="row items-center no-wrap q-px-sm q-py-xs">
        <span class="col ellipsis text-caption">Dateikommentare</span>
        <q-btn flat round dense icon="close" aria-label="Kommentare schließen" @click="close(true)" />
      </div>
      <q-list dense>
        <q-item v-for="{ comment, range } in rows" :key="comment.id" clickable @click="show(comment.id, true)">
          <q-item-section>
            <q-item-label lines="1">{{ comment.body }}</q-item-label>
            <q-item-label caption>{{ rangeLabel(range, comment.anchor) }}</q-item-label>
          </q-item-section>
        </q-item>
      </q-list>
    </div>
    <Teleport to="body">
      <div v-if="active && actionPosition && !open" class="chat-quote-selection fixed" :style="actionPosition">
        <q-btn dense unelevated size="sm" color="primary" icon="add_comment" type="button" class="chat-quote-selection__button" :style="{ width: `${actionSize}px`, height: `${actionSize}px` }"
          aria-label="Markierten Text kommentieren" @pointerdown.prevent="action.hold($event, currentSelection)" @pointercancel="action.clear" @click.stop="start(action.take())">
          <q-tooltip>Auswahl kommentieren</q-tooltip>
        </q-btn>
      </div>
      <div v-if="active && open" class="chat-quote-selection fixed" :style="dialog ? undefined : popoverPosition">
        <component :is="dialog ? QDialog : AppMenu" ref="surface" :model-value="true" v-bind="surfaceOptions"
          @update:model-value="!$event && close()">
          <q-card flat class="chat-quote-popover file-editor-comments__card" :style="dialog ? undefined : { width: `${popoverWidth}px` }"
            @keydown.esc.stop.prevent="close(true)">
            <q-resize-observer v-if="!dialog" :debounce="0" @resize="surfaceSize = $event" />
            <div v-if="selected && !pending" class="row items-center no-wrap q-px-sm q-pt-xs">
              <span class="col ellipsis text-caption">{{ rangeLabel(selected.range, selected.comment.anchor) }}</span>
              <q-btn flat round dense icon="add_comment" aria-label="Zum Chatentwurf hinzufügen" :disable="!canAttach" @click="attach(selected)">
                <q-tooltip>Zum Chatentwurf hinzufügen</q-tooltip>
              </q-btn>
              <q-btn flat round dense icon="edit" aria-label="Kommentar bearbeiten" @click="edit(selected.comment, selected.range)"><q-tooltip>Kommentar bearbeiten</q-tooltip></q-btn>
              <q-btn flat round dense icon="delete_outline" aria-label="Kommentar löschen" @click="remove(selected.comment)"><q-tooltip>Kommentar löschen</q-tooltip></q-btn>
              <q-btn flat round dense icon="close" aria-label="Kommentare schließen" @click="close(true)" />
            </div>
            <template v-if="pending">
              <div v-if="pending.anchor.originalCommit" class="text-caption app-muted q-px-sm q-pt-xs">{{ rangeLabel(null, pending.anchor) }}</div>
              <div v-if="dialog" class="text-subtitle1 q-px-sm q-pt-sm">{{ pending.id ? 'Kommentar bearbeiten' : 'Auswahl kommentieren' }}</div>
              <QuoteEditor class="q-pa-sm" :quote="{ text: pending.anchor.text, comment: pending.body }" comment-required :comment-max-length="4000"
                cancel-label="Abbrechen" :save-label="saveLabel" :save-icon="attachOnSave ? 'add_comment' : 'check'"
                :secondary-save-label="attachOnSave ? 'Nur im Editor speichern' : ''" @cancel="cancelEdit"
                @save="save($event.comment, attachOnSave)" @secondary-save="save($event.comment, false)" />
            </template>
            <template v-else-if="selected">
              <pre class="composer-quote__text file-editor-comments__quote overflow-auto q-mx-sm q-my-xs q-pl-sm">{{ selected.comment.anchor.text }}</pre>
              <div class="composer-quote__comment chat-quote-typography q-px-sm q-pb-sm">{{ selected.comment.body }}</div>
            </template>
          </q-card>
        </component>
      </div>
    </Teleport>
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { QDialog, useQuasar } from 'quasar'
import { Compartment, RangeSet, StateEffect, StateField } from '@codemirror/state'
import { Decoration, EditorView, GutterMarker, gutter, keymap } from '@codemirror/view'
import { unfoldEffect } from '@codemirror/language'
import { useConfirm } from 'src/composables/confirm'
import { useSelectionAction } from 'src/composables/selection-action'
import AppMenu from 'src/shared/ui/AppMenu.vue'
import QuoteEditor from 'src/features/chat/components/QuoteEditor.vue'
import { quotePosition, selectionActionPosition } from 'src/features/chat/quote-position'
import { captureFileAnchor, commentDocumentKey, deleteFileComment, fileCommentQuote, mapFileAnchor, readFileComment, readFileComments, resolveFileAnchor, updateFileCommentAnchor, writeFileComment } from '../file-comments'

const props = defineProps({
  scope: { type: Object, required: true },
  editor: { type: Object, default: null },
  canAttach: Boolean,
  savedContent: { type: String, default: null },
  readSelection: { type: Function, default: null },
  originalCommit: { type: String, default: null },
  active: Boolean,
  jump: { type: Object, default: null }
})
const emit = defineEmits(['count', 'attach', 'jumped'])
const $q = useQuasar()
const { confirm } = useConfirm()
const rows = shallowRef([])
const panel = ref(null)
const dialog = ref(false)
const pending = shallowRef(null)
const selected = computed(() => rows.value.find(row => row.comment.id === panel.value))
const open = computed(() => Boolean(pending.value || selected.value))
const attachOnSave = computed(() => !pending.value?.id && props.canAttach)
const saveLabel = computed(() => attachOnSave.value ? 'Speichern und zum Chatentwurf hinzufügen' : 'Kommentar speichern')
const surface = ref(null)
const surfaceSize = shallowRef({ height: 0 })
const placement = shallowRef(null)
const actionPosition = shallowRef(null)
const actionSize = computed(() => $q.platform.has.touch ? 40 : 28)
const popoverWidth = computed(() => placement.value ? Math.min(420, placement.value.bounds.right - placement.value.bounds.left - 16) : 420)
const popoverPosition = computed(() => placement.value && quotePosition(placement.value.bounds, placement.value.selection, {
  width: popoverWidth.value, height: surfaceSize.value.height || (pending.value ? 100 : 138)
}))
const surfaceOptions = computed(() => dialog.value ? { transitionDuration: 0, 'aria-label': 'Dateikommentar' } : {
  noParentEvent: true, noRefocus: true, anchor: 'top left', self: 'top left', offset: [0, 0],
  maxWidth: `${popoverWidth.value}px`, maxHeight: `min(45dvh, 360px, ${popoverPosition.value?.maxHeight || '360px'})`
})
const compartment = new Compartment()
let docWithRanges = null
let installedView = null
let disposed = false
let frame
const action = useSelectionAction({ target: () => props.active && props.editor?.contentDOM, open,
  hide: () => { actionPosition.value = null }, update: schedulePosition, reposition: schedulePosition, delay: 100 })
let opening = 0
const showMarks = StateEffect.define()
const display = StateField.define({
  create: () => ({ marks: Decoration.none, markers: RangeSet.empty }),
  update(value, transaction) {
    for (const effect of transaction.effects) if (effect.is(showMarks)) return effect.value
    return transaction.docChanged ? { marks: value.marks.map(transaction.changes), markers: value.markers.map(transaction.changes) } : value
  },
  provide: field => EditorView.decorations.from(field, value => value.marks)
})

class CommentMarker extends GutterMarker {
  constructor(ids, line) { super(); this.ids = ids; this.line = line }
  eq(other) { return this.line === other.line && this.ids.join() === other.ids.join() }
  toDOM() {
    const button = document.createElement('button')
    button.type = 'button'
    button.className = 'cm-file-comment-button'
    const label = `Kommentare in Zeile ${this.line} anzeigen`
    button.setAttribute('aria-label', label)
    button.title = label
    const icon = document.createElement('span')
    icon.className = 'material-icons'
    icon.setAttribute('aria-hidden', 'true')
    icon.textContent = 'chat_bubble_outline'
    button.append(icon)
    button.addEventListener('click', () => {
      if (this.ids.length === 1) show(this.ids[0])
      else { close(); panel.value = 'list' }
    })
    return button
  }
}

const extension = [
  display,
  gutter({ class: 'cm-file-comment-gutter', markers: view => view.state.field(display).markers }),
  keymap.of([{ key: 'Mod-Alt-m', run: () => start() }]),
  EditorView.domEventHandlers({ click(event) {
    const id = event.target.closest?.('[data-comment-id]')?.dataset.commentId
    if (id) show(id)
  } }),
  EditorView.updateListener.of(update => {
    if (update.selectionSet && !open.value) action.settle()
    else if (update.focusChanged || update.geometryChanged || update.viewportChanged || update.docChanged || update.selectionSet) schedulePosition()
    if (!update.docChanged) return
    const { doc } = update.state
    if (pending.value?.range && !pending.value.id) {
      pending.value = { ...pending.value, range: mapFileAnchor(pending.value.range, update.changes, doc, pending.value.anchor.text) }
    }
    if (!rows.value.length) return
    let text, key
    rows.value = rows.value.map(row => {
      if (row.range) return { ...row, range: mapFileAnchor(row.range, update.changes, doc, row.comment.anchor.text) }
      text ??= doc.toString()
      key ??= commentDocumentKey(text)
      return key === row.comment.anchor.documentKey ? { ...row, range: resolveFileAnchor(row.comment.anchor, text, key) } : row
    })
    docWithRanges = doc
    void nextTick(renderMarks)
  }),
  EditorView.theme({
    '.cm-file-comment-mark': { backgroundColor: 'color-mix(in srgb, var(--q-primary) 16%, transparent)', borderBottom: '1px dotted var(--q-primary)', cursor: 'pointer' },
    '.cm-file-comment-button': { background: 'transparent', border: '0', padding: '0 4px', color: 'var(--app-text)', cursor: 'pointer', lineHeight: 'inherit' },
    '.cm-file-comment-button .material-icons': { fontSize: '1em', verticalAlign: 'middle' }
  })
]

function renderMarks() {
  const view = props.editor
  if (disposed || !view?.state.field(display, false) || docWithRanges !== view.state.doc) return
  const doc = view.state.doc
  const lines = new Map()
  const marks = []
  for (const { comment, range } of rows.value) {
    if (!range) continue
    marks.push(Decoration.mark({ class: 'cm-file-comment-mark', attributes: { 'data-comment-id': comment.id } }).range(range.from, range.to))
    const line = doc.lineAt(range.from)
    const ids = lines.get(line.number) || []
    ids.push(comment.id)
    lines.set(line.number, ids)
  }
  const markers = RangeSet.of([...lines].map(([number, ids]) => new CommentMarker(ids, number).range(doc.line(number).from)), true)
  view.dispatch({ effects: showMarks.of({ marks: Decoration.set(marks, true), markers }) })
}

function reload(keepRanges = false) {
  const doc = props.editor?.state.doc
  if (!doc) return
  const old = keepRanges && doc === docWithRanges ? new Map(rows.value.map(row => [row.comment.id, row])) : new Map()
  try {
    const items = readFileComments(props.scope).filter(comment => props.originalCommit || !comment.anchor.originalCommit)
    const text = items.length ? doc.toString() : ''
    const key = commentDocumentKey(text)
    rows.value = items.map(comment => ({ comment, range: comment.anchor.originalCommit ? null : old.has(comment.id)
      ? old.get(comment.id).range : resolveFileAnchor(comment.anchor, text, key) }))
  } catch {
    rows.value = []
    $q.notify({ type: 'negative', message: 'Dateikommentare konnten nicht geladen werden.' })
  }
  docWithRanges = doc
  if (panel.value && panel.value !== 'list' && !selected.value) panel.value = rows.value.length ? 'list' : null
  emit('count', rows.value.length)
  renderMarks()
}

function reset() {
  const view = props.editor
  if (!view) return
  if (!compartment.get(view.state)) view.dispatch({ effects: StateEffect.appendConfig.of(compartment.of(extension)) })
  installedView = view
  if (pending.value && !pending.value.id && docWithRanges !== view.state.doc) {
    const range = resolveFileAnchor(pending.value.anchor, view.state.doc.toString())
    pending.value = { ...pending.value, range }
  }
  docWithRanges = view.state.doc
  reload()
}

function rangeLabel(range, anchor) {
  if (anchor?.originalCommit) {
    const { firstLine, lastLine, originalCommit } = anchor
    return `Alter Stand ${originalCommit.slice(0, 7)} · ${firstLine === lastLine ? `Zeile ${firstLine}` : `Zeilen ${firstLine}–${lastLine}`}`
  }
  if (!range) return 'Textstelle nicht mehr gefunden'
  const doc = props.editor.state.doc
  const first = doc.lineAt(range.from).number
  const last = doc.lineAt(range.to - 1).number
  return first === last ? `Zeile ${first}` : `Zeilen ${first}–${last}`
}

function visibleBounds(view) {
  const box = view.scrollDOM.getBoundingClientRect()
  const bounds = { top: Math.max(box.top, 0), bottom: Math.min(box.bottom, window.innerHeight),
    left: Math.max(box.left, 0), right: Math.min(box.right, window.innerWidth) }
  const clip = view.dom.closest('.q-scrollarea__container')?.getBoundingClientRect()
  if (clip) {
    bounds.top = Math.max(bounds.top, clip.top)
    bounds.bottom = Math.min(bounds.bottom, clip.bottom)
    bounds.left = Math.max(bounds.left, clip.left)
    bounds.right = Math.min(bounds.right, clip.right)
  }
  return bounds
}

function measure(range, rect = null) {
  const view = props.editor
  if (!props.active || !view || (!rect && (!range || range.to <= view.viewport.from || range.from >= view.viewport.to))) return null
  const bounds = visibleBounds(view)
  const from = rect || view.coordsAtPos(Math.max(range.from, view.viewport.from), 1)
  const to = rect || view.coordsAtPos(Math.min(range.to, view.viewport.to), -1)
  if (!from || !to || bounds.right <= bounds.left || bounds.bottom <= bounds.top || to.bottom <= bounds.top || from.top >= bounds.bottom) return null
  return { bounds, selection: { top: Math.max(from.top, bounds.top), bottom: Math.min(to.bottom, bounds.bottom),
    left: Math.min(from.left, to.left), right: Math.max(from.right, to.right), preferAbove: true } }
}

// Measure only selected text, not full-width line elements or deleted diff widgets.
function selectedTextRects(view, selection) {
  const rects = [], range = view.dom.ownerDocument.createRange()
  for (const visible of view.visibleRanges) {
    const to = Math.min(visible.to, selection.to)
    for (let from = Math.max(visible.from, selection.from); from < to;) {
      const end = Math.min(view.state.doc.lineAt(from).to, to)
      if (end > from) {
        const a = view.domAtPos(from), b = view.domAtPos(end)
        range.setStart(a.node, a.offset)
        range.setEnd(b.node, b.offset)
        rects.push(...range.getClientRects())
      }
      from = end + 1
    }
  }
  return rects
}

function schedulePosition() {
  if (frame !== undefined || !props.active) return
  frame = requestAnimationFrame(() => {
    frame = undefined
    const view = props.editor
    if (!props.active || !view) return
    if (open.value) {
      if (dialog.value) return
      const range = pending.value?.id ? selected.value?.range : pending.value?.range || selected.value?.range
      const next = measure(range, pending.value?.anchor.originalCommit && currentSelection()?.range?.getBoundingClientRect())
      if (next) placement.value = next
      else if (!pending.value && range) close()
      else if (!range) placeSurface(null)
      return
    }
    if (action.busy()) return
    const selection = currentSelection()
    if (!selection || (!props.readSelection && $q.screen.lt.sm)
      || (!selection.range && !view.hasFocus && !(props.readSelection && action.touch.value))) {
      actionPosition.value = null
      return
    }
    const rects = selection.range?.getClientRects() || selectedTextRects(view, selection)
    const bounds = visibleBounds(view)
    bounds.left = Math.max(bounds.left, view.contentDOM.getBoundingClientRect().left)
    actionPosition.value = selectionActionPosition(bounds, rects, actionSize.value, selection.head === selection.from, action.touch.value)
  })
}

function placeSurface(range, rect) {
  placement.value = measure(range, rect)
  surfaceSize.value = { height: 0 }
  dialog.value = $q.screen.lt.sm || !placement.value || popoverWidth.value < 180
    || parseFloat(popoverPosition.value.maxHeight) < 92
}

function show(id, jump = false) {
  const row = rows.value.find(row => row.comment.id === id)
  if (!row) return
  const version = ++opening
  pending.value = null
  if (jump && row.range) {
    const { from, to } = row.range
    props.editor.dispatch({ selection: { anchor: from, head: to }, effects: [unfoldEffect.of({ from, to }), EditorView.scrollIntoView(from, { y: 'center' })] })
  }
  const reveal = () => {
    if (version !== opening || disposed || !props.active) return
    placeSurface(row.range)
    panel.value = id
  }
  if (jump && row.range) requestAnimationFrame(reveal)
  else reveal()
}

function currentSelection() {
  const view = props.editor
  if (!view || !props.active) return null
  const selected = props.readSelection ? props.readSelection(view, action.touch.value) : view.state.selection.main
  if (!selected || selected.empty) return null
  const { from, to, head, range } = selected
  const source = selected.doc || view.state.doc
  return source.sliceString(from, to).trim() ? { from, to, head, range, source, doc: view.state.doc } : null
}

function start(selection = currentSelection()) {
  if (!selection || !props.active || selection.doc !== props.editor?.state.doc) return false
  const { doc, from, to, source, range } = selection
  if (to - from > 8000) {
    $q.notify({ type: 'info', message: 'Markiere höchstens 8.000 Zeichen pro Kommentar.' })
    return true
  }
  panel.value = null
  docWithRanges = doc
  const anchor = captureFileAnchor(source, from, to)
  if (range) anchor.originalCommit = props.originalCommit
  edit({ anchor, body: '' }, range ? null : { from, to }, range?.getBoundingClientRect())
  return true
}

function edit(comment, range, rect) {
  opening += 1
  placeSurface(range, rect)
  pending.value = { ...comment, range }
}

function cancelEdit() {
  if (!pending.value?.id) return close(true)
  pending.value = null
}

function attach(row) {
  if (!props.canAttach) return
  const anchor = row.range ? captureFileAnchor(props.editor.state.doc, row.range.from, row.range.to) : row.comment.anchor
  emit('attach', fileCommentQuote(row.comment, anchor))
}

function storageError() {
  $q.notify({ type: 'negative', message: 'Die Kommentaränderung konnte in diesem Browser nicht gespeichert werden.' })
}

function save(body, toChat) {
  if (!pending.value || !body.trim()) return
  try {
    const { id, anchor, range } = pending.value
    const current = id && readFileComment(props.scope.owner, id)
    if (id && current?.fileKey !== props.scope.key) {
      reload()
      close()
      $q.notify({ type: 'info', message: 'Der Kommentar ist in dieser Datei nicht mehr verfügbar.' })
      return
    }
    const currentAnchor = !id && range ? captureFileAnchor(props.editor.state.doc, range.from, range.to) : anchor
    const comment = writeFileComment(props.scope, { ...(id ? current : { anchor: currentAnchor }), body: body.trim() })
    reload(true)
    show(comment.id)
    if (toChat && selected.value) attach(selected.value)
  } catch {
    storageError()
  }
}

async function remove(comment) {
  const { key, owner } = props.scope
  if (!await confirm('Diesen Dateikommentar löschen?', 'Kommentar löschen?', { okLabel: 'Löschen' })) return
  if (disposed || props.scope.key !== key || props.scope.owner !== owner) return
  try {
    deleteFileComment(props.scope, comment.id)
    reload(true)
    close()
  } catch {
    storageError()
  }
}

function close(focus = false) {
  opening += 1
  pending.value = null
  panel.value = null
  if (focus) props.editor?.focus()
  schedulePosition()
}

function toggleList() {
  const wasList = panel.value === 'list'
  close()
  if (!wasList) panel.value = 'list'
}

watch([() => props.editor, () => props.scope.key, () => props.scope.owner], () => {
  close()
  reset()
}, { immediate: true })
watch(() => props.active, active => {
  if (active) schedulePosition()
  else { actionPosition.value = null; close() }
})
watch(popoverPosition, () => { void nextTick(() => surface.value?.updatePosition?.()) }, { flush: 'post' })
watch(() => props.savedContent, () => {
  const view = props.editor
  if (!view || docWithRanges !== view.state.doc || !rows.value.length || props.savedContent !== view.state.sliceDoc()) return
  const doc = view.state.doc
  const text = doc.toString()
  const key = commentDocumentKey(text)
  try {
    let refresh = false
    rows.value = rows.value.map(row => {
      if (!row.range || row.comment.anchor.documentKey === key) return row
      const anchor = captureFileAnchor(doc, row.range.from, row.range.to, text, key)
      const comment = updateFileCommentAnchor(props.scope, row.comment, anchor)
      if (comment) return { ...row, comment }
      refresh = true
      return row
    })
    if (refresh) reload()
  } catch {
    storageError()
  }
}, { flush: 'post' })
watch([() => props.jump, () => props.editor], ([jump, editor]) => {
  if (!jump || !editor) return
  show(jump.commentId, true)
  emit('jumped', jump)
}, { immediate: true, flush: 'post' })

onBeforeUnmount(() => {
  disposed = true
  if (frame !== undefined) cancelAnimationFrame(frame)
  if (installedView?.dom.isConnected && compartment.get(installedView.state)) installedView.dispatch({ effects: compartment.reconfigure([]) })
})
defineExpose({ start, toggleList, reset })
</script>

<style scoped>
.file-editor-comments { max-height: 40%; overflow: auto; }
.file-editor-comments__panel { border-top: 1px solid var(--app-surface-border); }
.file-editor-comments__card { max-width: 90vw; }
.file-editor-comments__quote { max-height: 4.5em; }
</style>
