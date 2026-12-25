<script setup>
import { onBeforeUnmount } from 'vue'
import { useQuasar } from 'quasar'
import { useApprovalStore } from 'stores/approvals'
import { useQuestionStore } from 'stores/questions'
import { useChatStore } from 'src/features/chat/store'
import { waitForRefresh } from 'src/utils/queued-refresh'
import { useOpenNotification } from './useOpenNotification'

const $q = useQuasar()
const chat = useChatStore()
const approvals = useApprovalStore()
const questions = useQuestionStore()
const openTarget = useOpenNotification()
const visible = new Map()
let disposed = false

async function show(notice) {
  const { target, category, ref: id, notificationId } = notice
  if (disposed || target?.type !== 'session' || !target.sessionId || !id || visible.has(id)) return
  const message = category === 'ML_MESSAGE'
  const approval = target.approvalId === id
  if (!message && !approval && target.questionId !== id) return
  const store = approval ? approvals : questions
  const pending = () => store.pending.find(item => item.id === id && item.sessionId === target.sessionId)
  // The live event can arrive before the corresponding pending-list refresh.
  if (!message && !pending()) {
    try {
      if (store.loading) await waitForRefresh(store)
      if (!pending()) {
        await store.fetchPending({ suppressErrorToast: true })
        await waitForRefresh(store)
      }
    } catch {
      return
    }
    if (disposed || document.visibilityState !== 'visible' || !document.hasFocus() || visible.has(id)) return
  }
  const item = !message && pending()
  if (!message && (!item || item.requestType === 'memory_change')) return
  const sessionTitle = item?.sourceSession?.title || chat.findCachedSession(target.sessionId)?.title
  const title = !message && sessionTitle ? `${approval ? 'Freigabe' : 'Rückfrage'} · ${sessionTitle}` : notice.title
  const body = item?.questions?.[0]?.question || item?.title || notice.body || ''
  visible.set(id, $q.notify({
    message: title, caption: body.length > 160 ? `${body.slice(0, 159)}…` : body,
    icon: 'notifications', group: false, timeout: 10000,
    actions: [{ label: 'Öffnen', noCaps: true, handler: () => {
      if (!disposed) return openTarget(target, notificationId ? { id: notificationId } : null)
    } }],
    onDismiss: () => visible.delete(id)
  }))
}

onBeforeUnmount(() => {
  disposed = true
  for (const dismiss of visible.values()) dismiss()
})

defineExpose({ show })
</script>
