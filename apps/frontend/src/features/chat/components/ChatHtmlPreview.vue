<template>
  <div ref="preview" class="relative-position" :class="html !== null && !fullscreen && 'chat-html-preview rounded-borders overflow-hidden'">
    <div v-if="html === null" class="html-preview-state app-surface-tonal rounded-borders column no-wrap q-pa-md">
      <AppStateMessage v-if="error" class="col" role="alert" icon="error_outline"
        title="Vorschau nicht verfügbar" :description="error" />
      <AppStateMessage v-else-if="!open" class="col" icon="web" title="Interaktive Vorschau"
        description="JavaScript wird beim Start ausgeführt.">
        <template #actions>
          <q-btn no-caps color="primary" label="Starten" @click="startPreview" />
        </template>
      </AppStateMessage>
      <div v-else class="col flex flex-center app-muted" role="status" aria-label="Vorschau wird geladen">
        <q-spinner aria-hidden="true" />
      </div>
    </div>
    <template v-else-if="!fullscreen">
      <HtmlFilePreview inline :filename="attachment.filename" :html="html" @resize="emit('resized')" />
      <q-btn unelevated round dense size="sm" icon="fullscreen" class="chat-html-preview__fullscreen absolute-top-right q-ma-xs app-surface"
        aria-label="Vorschau im Vollbild öffnen" @click="emit('fullscreen', html)" />
    </template>
  </div>
</template>

<script setup>
import { onBeforeUnmount, ref, watch } from 'vue'
import HtmlFilePreview from 'src/features/files/components/HtmlFilePreview.vue'
import { useHtmlPreviewPermission } from 'src/features/files/html-preview-permission'
import { fetchFileRevisionPreview } from 'src/features/files/store'
import AppStateMessage from 'src/shared/ui/AppStateMessage.vue'

const props = defineProps({ attachment: { type: Object, required: true }, autoOpen: Boolean, warn: Boolean, fullscreen: Boolean })
const emit = defineEmits(['resized', 'fullscreen'])
const preview = ref(null)
const open = ref(false)
const html = ref(null)
const error = ref(null)
const interacted = ref(false)
const allowHtmlPreview = useHtmlPreviewPermission()
let request
let disposed = false

async function openPreview() {
  if (open.value) return
  const { fileRevision, fileId, path, sessionId, rootIdentity } = props.attachment.fileAction
  const controller = new AbortController()
  request = controller
  open.value = true
  try {
    const result = await fetchFileRevisionPreview(fileRevision, {
      scope: 'session', session_id: sessionId, root_identity: rootIdentity, path, file_id: fileId
    }, { signal: controller.signal, suppressErrorToast: true })
    if (controller.signal.aborted) return
    if (result?.kind === 'text' && typeof result.content === 'string') html.value = result.content
    else error.value = result?.reason === 'tooLarge'
      ? 'Diese Dateiversion ist für eine Vorschau zu groß.' : 'Diese Dateiversion kann nicht als HTML angezeigt werden.'
  } catch (failure) {
    if (!controller.signal.aborted) error.value = failure?.response?.status === 404
      ? 'Die bereitgestellte Dateiversion ist nicht mehr verfügbar.'
      : 'Die bereitgestellte Dateiversion konnte nicht geladen werden.'
  }
}

async function startPreview() {
  interacted.value = true
  if (await allowHtmlPreview(props.attachment.htmlPreviewKey, !props.warn) && !disposed) void openPreview()
}

watch([() => props.autoOpen, preview, open, interacted], ([enabled, target, opened, used], _old, onCleanup) => {
  if (!enabled || !target || opened || used || typeof IntersectionObserver !== 'function') return
  let visible = false
  function maybeOpen() {
    if (visible && !interacted.value && props.autoOpen && target.isConnected
      && !target.closest('[inert]') && document.visibilityState === 'visible') void openPreview()
  }
  const observer = new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting && entry.intersectionRatio > 0
    maybeOpen()
  })
  document.addEventListener('visibilitychange', maybeOpen)
  observer.observe(target)
  onCleanup(() => {
    visible = false
    observer.disconnect()
    document.removeEventListener('visibilitychange', maybeOpen)
  })
}, { flush: 'post' })

watch([open, html, error, () => props.fullscreen], () => emit('resized'), { flush: 'post' })
onBeforeUnmount(() => {
  disposed = true
  request?.abort()
})
</script>

<style scoped>
.chat-html-preview {
  border: 1px solid var(--app-surface-border);
}

@media (hover: hover) and (pointer: fine) {
  .chat-html-preview:not(:hover):not(:focus-within) .chat-html-preview__fullscreen {
    opacity: 0;
  }
}

.html-preview-state {
  aspect-ratio: 16 / 9;
  min-height: 12rem;
  max-height: 24rem;
}
</style>
