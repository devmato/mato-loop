<template>
  <article v-intersection="entry => { intersecting = entry.isIntersecting }" class="app-notice-card notice-preview"
    @mouseenter="hovered = true" @mouseleave="hovered = false"
    @focusin="focused = true" @focusout="focused = $event.currentTarget.contains($event.relatedTarget)">
    <div class="app-notice relative-position">
      <q-icon class="app-notice__icon" :name="approval ? 'approval' : request ? 'help_outline' : 'chat'" />
      <button type="button" class="notice-link app-notice__body text-left q-px-none q-py-xs" :disabled="sending || opening" @click="open">
        <span class="row items-center no-wrap" role="status">
          <strong v-if="session">{{ approval ? 'Freigabe' : 'Rückfrage' }}&nbsp;·&nbsp;</strong>
          <span class="col ellipsis" :class="session ? 'app-muted' : 'text-weight-bold'">{{ session || title }}</span>
          <strong v-if="count > 1" class="q-ml-xs">({{ count }})</strong>
          <q-icon name="north_east" class="app-muted q-ml-xs" />
        </span>
      </button>
      <q-btn v-if="!approval && (request || canReply)" flat dense no-caps
        :label="expanded ? 'Einklappen' : request ? 'Beantworten' : 'Antworten'"
        :aria-expanded="expanded" :disable="sending || opening" @click="expanded = !expanded" />
      <q-btn flat round dense class="app-notice__dismiss" icon="close" aria-label="Benachrichtigung ausblenden" :disable="sending" @click="emit('dismiss')" />
      <span v-if="!request || (!approval && !expanded)" class="notice-body app-muted ellipsis-2-lines">{{ question || notice.body }}</span>
    </div>
    <div v-if="request && approval" :class="contentClass">
      <ApprovalCard ref="requestForm" :approval="request" preview :show-draft-action="false" />
    </div>
    <div v-else-if="expanded || failed" :class="contentClass">
      <QuestionDock v-if="request" ref="requestForm" :request="request" preview />
      <q-form v-else-if="expanded && canReply" class="row items-center no-wrap" @submit.prevent="sendReply">
        <q-input v-model="reply" dense outlined autogrow autofocus class="col" type="textarea" rows="1" label="Antwort"
          :maxlength="20000" :disable="sending || opening" :readonly="failed" @keydown.enter.exact="onEnter" />
        <q-btn flat round color="primary" icon="send" type="submit" aria-label="Antwort senden"
          :loading="sending" :disable="opening || !reply.trim() || failed" />
      </q-form>
      <div v-if="failed" role="alert" class="text-negative text-caption q-mt-xs">
        Antwort nicht bestätigt. Öffne den Chat und prüfe den Stand vor dem erneuten Senden.
      </div>
    </div>
  </article>
</template>

<script setup>
import { computed, defineAsyncComponent, onBeforeUnmount, ref, watch } from 'vue'
import { Intersection, useQuasar } from 'quasar'
import { useQuestionStore } from 'stores/questions'
import { loadDrafts } from 'src/features/chat/state'
import { useChatStore } from 'src/features/chat/store'
import { useUserPreferencesStore } from 'src/features/settings/user-preferences-store'
import { useOpenNotification } from './useOpenNotification'
import { submitPreviewAction } from './desktop'

const ApprovalCard = defineAsyncComponent(() => import('src/features/approvals/ApprovalCard.vue'))
const QuestionDock = defineAsyncComponent(() => import('src/features/questions/QuestionDock.vue'))
const props = defineProps({ notice: { type: Object, required: true }, request: Object, count: Number, visible: Boolean })
const emit = defineEmits(['dismiss', 'editing'])
const $q = useQuasar()
const contentClass = computed(() => $q.screen.lt.sm ? 'q-px-sm q-pb-sm' : 'q-pl-xl q-pr-sm q-pb-sm')
const chat = useChatStore()
const owner = chat.draftOwnerUserId
const questions = useQuestionStore()
const preferences = useUserPreferencesStore()
const openTarget = useOpenNotification()
const approval = computed(() => Boolean(props.notice.target.approvalId))
const canReply = computed(() => props.notice.category === 'ML_MESSAGE' && Boolean(props.notice.ticket))
const title = computed(() => props.notice.category === 'ML_MESSAGE' ? props.notice.title?.replace(/^Neue Antwort:\s*/, '') : props.notice.title)
const question = computed(() => props.request?.questions?.[questions.drafts[props.request.id]?.index ?? 0]?.question)
const session = computed(() => props.request && (props.request.sourceSession?.title || chat.findCachedSession(props.notice.target.sessionId)?.title))
const vIntersection = typeof IntersectionObserver === 'function' ? Intersection : {}
const intersecting = ref(typeof IntersectionObserver !== 'function')
const requestForm = ref(null)
const expanded = ref(false)
const hovered = ref(false)
const focused = ref(false)
const opening = ref(false)
const reply = ref('')
const sending = ref(false)
const failed = ref(false)

const editing = computed(() => expanded.value || sending.value || Boolean(reply.value))
watch(editing, value => emit('editing', value), { flush: 'sync' })

let disposed = false
onBeforeUnmount(() => {
  disposed = true
  if (!sending.value) preserveReply()
})

const duration = computed(() => props.request && preferences.inAppRequestsPersistent ? 0 : preferences.inAppNotificationSeconds * 1000)
const paused = computed(() => !props.visible || !intersecting.value || hovered.value
  || focused.value || requestForm.value?.keepOpen || opening.value || editing.value)
let remaining
watch([duration, paused], ([ms, pause], [previous], onCleanup) => {
  if (ms !== previous) remaining = ms
  if (!ms || pause) return
  const start = Date.now()
  const timer = setTimeout(() => emit('dismiss'), remaining)
  onCleanup(() => {
    clearTimeout(timer)
    remaining -= Date.now() - start
  })
}, { immediate: true })

// The parent can remove this preview as soon as the chat becomes active, before openTarget returns.
function preserveReply() {
  const { sessionId } = props.notice.target
  if (!reply.value.trim() || !sessionId || owner !== chat.draftOwnerUserId) return
  const occupied = chat.drafts.sessionMessages[sessionId] || chat.attachmentDrafts.sessionMessages[sessionId]?.length
    || chat.audioDictations.sessionMessages[sessionId] || loadDrafts(owner).sessionMessages[sessionId]
  if (!failed.value && !occupied) {
    chat.setDraft(reply.value, { sessionId })
    return
  }
  // Never mix drafts or put a possibly delivered message back into a sendable field.
  $q.dialog({
    title: failed.value ? 'Antwort nicht bestätigt' : 'Im Chat gibt es bereits einen Entwurf',
    message: failed.value ? 'Prüfe vor dem erneuten Senden den Chat. Hier kannst du deine Antwort kopieren.'
      : 'Dein Entwurf bleibt unverändert. Kopiere diese Antwort, bevor du den Dialog schließt.',
    prompt: { type: 'textarea', model: reply.value, readonly: true },
    noBackdropDismiss: true,
    noEscDismiss: true,
    ok: 'Schließen'
  })
}

async function open() {
  if (sending.value || opening.value) return
  const { target, notificationId } = props.notice
  opening.value = true
  try {
    if (await openTarget(target, notificationId ? { id: notificationId } : null)) emit('dismiss')
  } finally {
    opening.value = false
  }
}

function onEnter(event) {
  if (event.isComposing) return
  event.preventDefault()
  if (!event.repeat) void sendReply()
}

async function sendReply() {
  if (disposed || !expanded.value || !canReply.value || opening.value || sending.value || failed.value || !reply.value.trim()) return
  sending.value = true
  try {
    await submitPreviewAction(props.notice, 'reply', reply.value.trim())
    reply.value = ''
    emit('dismiss')
  } catch {
    // The request may already have reached the server. Keep the text, never replay it.
    failed.value = true
    if (disposed) preserveReply()
  } finally {
    sending.value = false
  }
}
</script>

<style scoped>
.notice-preview .app-notice {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto auto;
  gap: 0 6px;
}
.app-notice__dismiss { grid-column: 4; }
.notice-link {
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  cursor: pointer;
}
.notice-link::after {
  content: '';
  position: absolute;
  inset: 0;
}
.notice-body {
  grid-column: 2 / -1;
  pointer-events: none;
  white-space: pre-line;
  overflow-wrap: anywhere;
}
</style>
