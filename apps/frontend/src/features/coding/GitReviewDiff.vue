<template>
  <div v-if="!diff" :key="`loading-${epoch}`" v-intersection.once="entry => { if (entry.isIntersecting && !preview) emit('load') }" class="q-pa-sm text-caption app-muted">
    <template v-if="preview?.error">
      Diff konnte nicht geladen werden.
      <q-btn flat dense no-caps label="Erneut versuchen" @click="emit('load')" />
    </template>
    <span v-else>Diff wird geladen …</span>
  </div>
  <div v-else-if="notice" class="q-pa-sm text-caption app-muted">{{ notice }}</div>
  <div v-else ref="root" />
  <div v-if="commentScope && editor" class="q-px-sm">
    <q-btn v-if="commentCount" flat dense no-caps icon="forum" label="Dateikommentare" @click="comments?.toggleList()" />
    <FileEditorComments ref="comments" :scope="commentScope" :editor="editor" :active="active"
      :can-attach="canAttach" :read-selection="reviewSelection"
      :original-commit="diff.baseCommit" @count="commentCount = $event" @attach="attach" />
  </div>
</template>

<script setup>
import { computed, inject, ref, shallowRef, watch } from 'vue'
import { Intersection as vIntersection, useQuasar } from 'quasar'
import { EditorState } from '@codemirror/state'
import { EditorView, lineNumbers } from '@codemirror/view'
import { unifiedDiff } from 'src/features/files/editor-diff'
import FileEditorComments from 'src/features/files/components/FileEditorComments.vue'
import { fileCommentComposerKey, fileCommentScope } from 'src/features/files/file-comments'
import { reviewSelection } from './review-comment-selection'

const props = defineProps({ preview: Object, epoch: Number, context: Object, active: Boolean })
const emit = defineEmits(['load'])
const diff = computed(() => props.preview?.data)
const reasons = { binary: 'Binärdatei – kein Text-Diff', tooLarge: 'Datei zu groß für die Vorschau', unsupported: 'Kein Text-Diff verfügbar' }
const notice = computed(() => reasons[diff.value.reason] || (diff.value.before === diff.value.after ? 'Keine Textänderungen.' : ''))
const root = ref(null)
const $q = useQuasar()
const editor = shallowRef(null), comments = ref(null), commentCount = ref(0)
const composer = inject(fileCommentComposerKey, null)
const commentScope = computed(() => props.context && diff.value?.baseCommit && fileCommentScope(props.context.commentOwner, {
  scope: 'filesystem', path: `${diff.value.repository.replace(/\/$/u, '')}/${diff.value.file.path}`,
  name: diff.value.file.path.split('/').at(-1), executionAgentId: props.context.executionAgentId,
  currentDirectory: diff.value.repository
}))
const canAttach = computed(() => Boolean(composer?.value?.available.value))
async function attach(quote) {
  if (!await composer?.value?.attach(quote, props.context.sessionId, commentScope.value?.owner)) {
    $q.notify({ type: 'info', message: 'Der Chatentwurf ist gerade nicht verfügbar. Der Kommentar bleibt im Review.' })
  }
}
const diffStyles = {
  '&': { backgroundColor: 'var(--app-shell-bg)', color: 'var(--app-text)' },
  '.cm-gutters': { backgroundColor: 'var(--app-surface-tonal)', color: 'var(--app-muted)', borderColor: 'var(--app-surface-border)' },
  '&.cm-editor .cm-collapsedLines': { background: 'var(--app-surface-tonal)', color: 'var(--app-muted)', fontFamily: 'var(--q-font-family, Roboto, sans-serif)' },
  '.cm-changedLine, .cm-inlineChangedLine': { backgroundColor: 'color-mix(in srgb, var(--q-positive) 10%, transparent)' },
  '.cm-deletedChunk': { backgroundColor: 'color-mix(in srgb, var(--q-negative) 10%, transparent)' },
  '&.cm-merge-b .cm-changedText': { background: 'color-mix(in srgb, var(--q-positive) 18%, transparent)' },
  '&.cm-merge-b .cm-deletedText, &.cm-editor .cm-deletedChunk .cm-deletedText': { background: 'color-mix(in srgb, var(--q-negative) 18%, transparent)' },
  '&.cm-merge-b .cm-changedLineGutter, .cm-inlineChangedLineGutter': { background: 'var(--q-positive)' },
  '&.cm-editor .cm-deletedLineGutter': { background: 'var(--q-negative)' }
}
watch([root, diff, () => $q.dark.isActive], ([parent, diff, dark], _, cleanup) => {
  if (!parent || !diff) return
  const view = new EditorView({ parent, doc: diff.after, extensions: [
    EditorState.readOnly.of(true), EditorView.editable.of(false), lineNumbers(), EditorView.lineWrapping,
    EditorView.contentAttributes.of({ 'aria-label': `Diff: ${diff.file.path}`, tabindex: '0' }),
    EditorState.phrases.of({ '$ unchanged lines': '$ unveränderte Zeilen' }),
    EditorView.theme(diffStyles, { dark }),
    unifiedDiff(diff.before),
  ] })
  editor.value = view
  cleanup(() => { editor.value = null; view.destroy() })
}, { flush: 'post' })
</script>
