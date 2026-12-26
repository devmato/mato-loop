<template>
  <article class="app-notice-card notice-preview" @mouseenter="hovered = true" @mouseleave="hovered = false"
    @focusin="focused = true" @focusout="focused = $event.currentTarget.contains($event.relatedTarget)">
    <div class="app-notice">
      <q-icon class="app-notice__icon" :name="approval ? 'approval' : request ? 'help_outline' : 'chat'" />
      <button type="button" class="notice-link app-notice__body text-left q-px-none q-py-xs" :disabled="sending || opening" @click="open">
        <span class="row items-center no-wrap" role="status">
          <strong v-if="session">{{ approval ? 'Freigabe' : 'Rückfrage' }}&nbsp;·&nbsp;</strong>
          <span class="col ellipsis" :class="session ? 'app-muted' : 'text-weight-bold'">{{ session || notice.title }}</span>
          <q-icon name="north_east" class="app-muted q-ml-xs" />
        </span>
        <span v-if="!request" class="notice-body app-muted q-mt-xs ellipsis-2-lines">{{ notice.body }}</span>
      </button>
      <q-btn flat round dense class="app-notice__dismiss" icon="close" aria-label="Benachrichtigung ausblenden" :disable="sending" @click="emit('dismiss')" />
    </div>
    <div v-if="request" :class="contentClass">
      <ApprovalCard v-if="approval" ref="requestForm" :approval="request" preview :show-draft-action="false" />
      <QuestionDock v-else ref="requestForm" :request="request" preview />
    </div>
    <q-form v-else-if="canReply" :class="contentClass" @submit.prevent="sendReply">
      <div class="row items-center no-wrap">
        <q-input v-model="reply" dense outlined autogrow class="col" type="textarea" rows="1" label="Antwort"
          :maxlength="20000" :disable="sending" @keydown.enter.exact="onEnter" />
        <q-btn flat round color="primary" icon="send" type="submit" aria-label="Antwort senden"
          :loading="sending" :disable="!reply.trim() || failed" />
      </div>
      <div v-if="failed" role="alert" class="text-negative text-caption q-mt-xs">
        Antwort nicht bestätigt. Öffne den Chat und prüfe den Stand vor dem erneuten Senden.
      </div>
    </q-form>
  </article>
</template>

<script setup>
import { computed, defineAsyncComponent, ref, watch } from 'vue'
import { useQuasar } from 'quasar'
import { useChatStore } from 'src/features/chat/store'
import { useUserPreferencesStore } from 'src/features/settings/user-preferences-store'
import { useOpenNotification } from './useOpenNotification'
import { submitPreviewAction } from './desktop'

const ApprovalCard = defineAsyncComponent(() => import('src/features/approvals/ApprovalCard.vue'))
const QuestionDock = defineAsyncComponent(() => import('src/features/questions/QuestionDock.vue'))
const props = defineProps({ notice: { type: Object, required: true }, request: Object, visible: Boolean })
const emit = defineEmits(['dismiss'])
const $q = useQuasar()
const contentClass = computed(() => $q.screen.lt.sm ? 'q-px-sm q-pb-sm' : 'q-pl-xl q-pr-sm q-pb-sm')
const chat = useChatStore()
const preferences = useUserPreferencesStore()
const openTarget = useOpenNotification()
const approval = computed(() => Boolean(props.notice.target.approvalId))
const canReply = computed(() => props.notice.category === 'ML_MESSAGE' && Boolean(props.notice.ticket))
const session = computed(() => props.request && (props.request.sourceSession?.title || chat.findCachedSession(props.notice.target.sessionId)?.title))
const requestForm = ref(null)
const hovered = ref(false)
const focused = ref(false)
const opening = ref(false)
const reply = ref('')
const sending = ref(false)
const failed = ref(false)

const duration = computed(() => props.request && preferences.inAppRequestsPersistent ? 0 : preferences.inAppNotificationSeconds * 1000)
const paused = computed(() => !props.visible || hovered.value || focused.value || requestForm.value?.keepOpen || opening.value || Boolean(reply.value))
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

async function open() {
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
  if (!canReply.value || sending.value || failed.value || !reply.value.trim()) return
  sending.value = true
  try {
    await submitPreviewAction(props.notice, 'reply', reply.value.trim())
    emit('dismiss')
  } catch {
    // The request may already have reached the server. Keep the text, never replay it.
    failed.value = true
  } finally {
    sending.value = false
  }
}
</script>

<style scoped>
.notice-link {
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  cursor: pointer;
}
.notice-body {
  white-space: pre-line;
  overflow-wrap: anywhere;
}
</style>
