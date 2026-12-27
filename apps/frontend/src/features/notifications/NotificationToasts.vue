<template>
  <q-btn v-if="cards.length > limit" class="app-notice-card notice-more" flat dense no-caps
    :aria-expanded="expanded" :icon-right="expanded ? 'expand_less' : 'expand_more'"
    :label="expanded ? 'Weniger anzeigen' : `+ ${cards.length - limit} weitere`" @click="expanded = !expanded" />
  <NotificationPreview v-for="({ entry, group }, index) in cards" :key="entry.notice.ref"
    v-show="index < shown" :visible="pageVisible && index < shown" :notice="entry.notice"
    :request="entry.request" :count="group.length" @editing="entry.editing = $event" @dismiss="dismiss(group)" />
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch, watchEffect } from 'vue'
import { useRoute } from 'vue-router'
import { useInAppNotificationStore } from 'stores/in-app-notifications'
import { useApprovalStore } from 'stores/approvals'
import { useQuestionStore } from 'stores/questions'
import { waitForRefresh } from 'src/utils/queued-refresh'
import NotificationPreview from './NotificationPreview.vue'

const route = useRoute()
const notifications = useInAppNotificationStore()
// Suppress cards for the open chat even when reading history, without advancing its read receipt.
const openSession = computed(() => route.name === 'chat' ? route.query.session : null)
const approvals = useApprovalStore()
const questions = useQuestionStore()
const entries = ref([])
const expanded = ref(false)
const limit = 3
const shown = computed(() => expanded.value ? cards.value.length : limit)
const pageVisible = ref(!document.hidden)
const updateVisibility = () => { pageVisible.value = !document.hidden }
onMounted(() => document.addEventListener('visibilitychange', updateVisibility))
let disposed = false

const cards = computed(() => {
  const result = []
  const replies = new Map()
  for (const entry of entries.value) {
    const { category, target } = entry.notice
    const previous = category === 'ML_MESSAGE' && replies.get(target.sessionId)
    // Never swap the ticket under an in-progress reply.
    if (previous && !previous.entry.editing) {
      previous.group.push(entry)
      previous.entry = entry
    } else {
      const card = { entry, group: [entry] }
      result.push(card)
      if (category === 'ML_MESSAGE') replies.set(target.sessionId, card)
    }
  }
  return result
})
watch(() => cards.value.length, count => { if (count <= limit) expanded.value = false })

function dismiss(group) {
  for (const { notice } of group) {
    if (notice.notificationId) notifications.previewIds.delete(notice.notificationId)
  }
  entries.value = entries.value.filter(entry => !group.includes(entry))
}

watchEffect(() => {
  const stale = entries.value.filter(({ notice, request }) => request === null
    || openSession.value === notice.target.sessionId
    || (notice.notificationId && !notifications.previewIds.has(notice.notificationId)))
  if (stale.length) dismiss(stale)
})

async function show(notice) {
  const { target, category, ref: id } = notice
  const skip = () => disposed || openSession.value === target.sessionId || entries.value.some(entry => entry.notice.ref === id)
  if (target?.type !== 'session' || !target.sessionId || !id || skip()) return
  const message = category === 'ML_MESSAGE' || category === 'ML_READ'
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
    if (skip() || !pageVisible.value || !document.hasFocus() || !pending()) return
  }
  if (notice.notificationId) notifications.previewIds.add(notice.notificationId)
  entries.value.push({ notice, get request() { return message ? undefined : pending() ?? null } })
}

onBeforeUnmount(() => {
  disposed = true
  document.removeEventListener('visibilitychange', updateVisibility)
  notifications.previewIds.clear()
})

defineExpose({ show })
</script>
