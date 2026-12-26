<template>
  <q-card class="app-surface shadow-4 q-mb-sm" @mouseenter="hovered = true" @mouseleave="hovered = false"
    @focusin="focused = true" @focusout="focused = $event.currentTarget.contains($event.relatedTarget)">
    <div class="row no-wrap items-start q-pa-sm">
      <button type="button" class="notice-link col text-left q-pa-xs" :disabled="sending || opening" @click="open">
        <span class="row items-center no-wrap text-weight-medium" role="status">
          <q-icon class="q-mr-sm" color="primary" size="20px" :name="approval ? 'approval' : request ? 'help_outline' : 'chat'" />
          <span class="col ellipsis">{{ title }}</span>
          <q-icon name="arrow_forward" class="app-muted q-ml-xs" />
        </span>
        <span v-if="!expanded || !request" class="notice-body text-body2 q-mt-xs" :class="expanded ? 'block' : 'ellipsis-2-lines'">{{ body }}</span>
      </button>
      <q-btn flat round dense icon="close" aria-label="Benachrichtigung ausblenden" :disable="sending" @click="emit('dismiss')" />
    </div>
    <div v-if="request || canReply" class="row justify-end q-px-sm q-pb-sm">
      <q-btn flat dense no-caps color="primary" :aria-expanded="expanded" :icon="expanded ? 'expand_less' : approval ? 'expand_more' : 'reply'"
        :label="expanded ? 'Einklappen' : approval ? 'Freigabe prüfen' : 'Antworten'" @click="expanded = !expanded" />
    </div>
    <div v-if="visited" v-show="expanded">
      <ApprovalCard v-if="approval && request" :approval="request" :show-draft-action="false" />
      <QuestionDock v-else-if="request" :request="request" />
      <q-form v-else-if="canReply" class="q-px-sm q-pb-sm" @submit.prevent="sendReply">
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
    </div>
  </q-card>
</template>

<script setup>
import { computed, defineAsyncComponent, ref, watch } from 'vue'
import { useChatStore } from 'src/features/chat/store'
import { useUserPreferencesStore } from 'src/features/settings/user-preferences-store'
import { useOpenNotification } from './useOpenNotification'
import { submitPreviewAction } from './desktop'

const ApprovalCard = defineAsyncComponent(() => import('src/features/approvals/ApprovalCard.vue'))
const QuestionDock = defineAsyncComponent(() => import('src/features/questions/QuestionDock.vue'))
const props = defineProps({ notice: { type: Object, required: true }, request: Object, visible: Boolean })
const emit = defineEmits(['dismiss'])
const chat = useChatStore()
const preferences = useUserPreferencesStore()
const openTarget = useOpenNotification()
const approval = computed(() => Boolean(props.notice.target.approvalId))
const canReply = computed(() => props.notice.category === 'ML_MESSAGE' && Boolean(props.notice.ticket))
const title = computed(() => {
  if (!props.request) return props.notice.title
  const session = props.request.sourceSession?.title || chat.findCachedSession(props.notice.target.sessionId)?.title
  return session ? `${approval.value ? 'Freigabe' : 'Rückfrage'} · ${session}` : props.notice.title
})
const body = computed(() => props.request?.questions?.[0]?.question || props.request?.title || props.notice.body)
const expanded = ref(false)
const visited = ref(false)
const hovered = ref(false)
const focused = ref(false)
const opening = ref(false)
const reply = ref('')
const sending = ref(false)
const failed = ref(false)

// Keep edited arguments and answers mounted while collapsed or behind other cards.
watch(expanded, () => { visited.value = true })
const duration = computed(() => props.request && preferences.inAppRequestsPersistent ? 0 : preferences.inAppNotificationSeconds * 1000)
const paused = computed(() => !props.visible || hovered.value || focused.value || expanded.value || opening.value || Boolean(reply.value))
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
  min-width: 0;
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
