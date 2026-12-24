<template>
  <q-dialog v-if="active" :model-value="true" :persistent="sending" :aria-label="active.title" @hide="close">
    <q-card class="user-dialog app-surface">
      <q-card-section class="row items-center no-wrap q-pb-none">
        <div class="col text-subtitle1 text-weight-bold ellipsis-2-lines">{{ active.title }}</div>
        <q-btn flat round dense icon="close" aria-label="Schließen" :disable="sending" @click="close" />
      </q-card-section>
      <template v-if="active.category === 'ML_MESSAGE'">
        <q-card-section>
          <div class="text-body2 q-mb-md">{{ active.body }}</div>
          <q-input v-model="reply" outlined autofocus autogrow type="textarea" label="Deine Antwort"
            :maxlength="20000" :disable="sending" />
        </q-card-section>
        <q-card-actions align="right">
          <q-btn flat no-caps label="Abbrechen" :disable="sending" @click="close" />
          <q-btn unelevated no-caps color="primary" label="Senden" :loading="sending" :disable="!reply.trim()" @click="send" />
        </q-card-actions>
      </template>
      <RequestDock v-else-if="request" :approvals="active.target.approvalId ? [request] : []"
        :questions="active.target.questionId ? [request] : []" @open-approval-draft="open(active)" />
    </q-card>
  </q-dialog>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useQuasar } from 'quasar'
import { useApprovalStore } from 'stores/approvals'
import { useQuestionStore } from 'stores/questions'
import { useInAppNotificationStore } from 'stores/in-app-notifications'
import { useChatStore } from 'src/features/chat/store'
import RequestDock from 'src/features/chat/components/RequestDock.vue'
import { waitForRefresh } from 'src/utils/queued-refresh'
import { submitPreviewAction } from './desktop'
import { useOpenNotification } from './useOpenNotification'

const $q = useQuasar()
const chat = useChatStore()
const approvals = useApprovalStore()
const questions = useQuestionStore()
const notifications = useInAppNotificationStore()
const openTarget = useOpenNotification()
const active = ref(null)
const reply = ref('')
const sending = ref(false)
const visible = new Map()
let disposed = false

function pending(notice) {
  const { approvalId, questionId, sessionId } = notice.target
  const store = approvalId ? approvals : questions
  return store.pending.find(item => item.id === (approvalId || questionId) && item.sessionId === sessionId)
}

const request = computed(() => active.value && active.value.category !== 'ML_MESSAGE' && pending(active.value))
watch(request, (current, previous) => {
  if (previous && !current) close()
})

function close() {
  active.value = null
  reply.value = ''
}

function open(notice) {
  close()
  return openTarget(notice.target, notice.notificationId ? { id: notice.notificationId } : null)
}

async function send() {
  if (sending.value || !reply.value.trim()) return
  sending.value = true
  try {
    await submitPreviewAction(active.value, 'reply', reply.value.trim())
    close()
  } catch {
    // A timeout may follow acceptance. Never replay a message automatically.
    if (!disposed) $q.notify({ type: 'warning', message: 'Antwort nicht bestätigt. Prüfe den aktuellen Stand im Chat.' })
  } finally {
    sending.value = false
  }
}

async function show(notice) {
  const { target, category, ticket, ref: id } = notice
  if (target?.type !== 'session' || !target.sessionId || !id || visible.has(id) || active.value?.ref === id) return
  const message = category === 'ML_MESSAGE' && Boolean(ticket)
  const approval = target.approvalId === id
  if (!message && !approval && target.questionId !== id) return
  // The live event can arrive before the corresponding pending-list refresh.
  if (!message && !pending(notice)) {
    const store = approval ? approvals : questions
    try {
      if (store.loading) await waitForRefresh(store)
      if (!pending(notice)) {
        await store.fetchPending({ suppressErrorToast: true })
        // A newer change event may have superseded our own request.
        await waitForRefresh(store)
      }
    } catch {
      return
    }
    if (disposed || document.visibilityState !== 'visible' || !document.hasFocus() || visible.has(id)) return
  }
  const item = !message && pending(notice)
  if (!message && (!item || item.requestType === 'memory_change')) return
  const sessionTitle = item?.sourceSession?.title || chat.findCachedSession(target.sessionId)?.title
  const title = !message && sessionTitle ? `${approval ? 'Freigabe' : 'Rückfrage'} · ${sessionTitle}` : notice.title
  const body = item?.questions?.[0]?.question || item?.title || notice.body || ''
  const label = message ? 'Antworten' : approval ? 'Prüfen' : 'Beantworten'
  function act(action) {
    if (disposed || !visible.has(id)) return
    if (active.value) {
      $q.notify({ message: 'Schließe zuerst den offenen Dialog.' })
      return
    }
    visible.get(id)()
    return action()
  }
  visible.set(id, $q.notify({
    message: title, caption: body.length > 160 ? `${body.slice(0, 159)}…` : body,
    icon: message ? 'chat_bubble_outline' : approval ? 'approval' : 'help_outline',
    group: false, timeout: 10000,
    actions: [
      { label, noCaps: true, color: 'primary', noDismiss: true, handler: () => act(() => {
        if (!message && !pending(notice)) {
          $q.notify({ message: 'Diese Anfrage ist nicht mehr offen.' })
          return
        }
        active.value = { ...notice, title }
        if (!message && notice.notificationId) void notifications.markRead(notice.notificationId).catch(() => {})
      }) },
      { label: 'Öffnen', noCaps: true, noDismiss: true, handler: () => act(() => open(notice)) }
    ],
    onDismiss: () => visible.delete(id)
  }))
}

onBeforeUnmount(() => {
  disposed = true
  for (const dismiss of visible.values()) dismiss()
})

defineExpose({ show })
</script>
