<template>
  <aside v-if="entries.length" class="notice-stack fixed q-pa-sm scroll" aria-label="Neue Benachrichtigungen">
    <q-btn v-if="entries.length > limit" class="app-surface full-width q-mb-sm" no-caps
      icon-right="navigate_next" :label="`+ ${entries.length - limit} weitere`" @click="rotate" />
    <NotificationPreview v-for="(entry, index) in entries" :key="entry.notice.ref"
      v-show="index < limit" :visible="index < limit" :notice="entry.notice" :request="entry.request"
      @dismiss="dismiss(entry.notice.ref)" />
  </aside>
</template>

<script setup>
import { onBeforeUnmount, ref, watchEffect } from 'vue'
import { useApprovalStore } from 'stores/approvals'
import { useQuestionStore } from 'stores/questions'
import { useChatStore } from 'src/features/chat/store'
import { waitForRefresh } from 'src/utils/queued-refresh'
import NotificationPreview from './NotificationPreview.vue'

const chat = useChatStore()
const approvals = useApprovalStore()
const questions = useQuestionStore()
const entries = ref([])
const limit = 3
let disposed = false

function dismiss(id) {
  entries.value = entries.value.filter(entry => entry.notice.ref !== id)
}

function rotate() {
  entries.value = [...entries.value.slice(limit), ...entries.value.slice(0, limit)]
}

watchEffect(() => {
  for (const { notice, request } of entries.value) {
    if (request === null || (request && chat.liveTranscriptSessionId === notice.target.sessionId)) dismiss(notice.ref)
  }
})

async function show(notice) {
  const { target, category, ref: id } = notice
  const duplicate = () => entries.value.some(entry => entry.notice.ref === id)
  if (disposed || target?.type !== 'session' || !target.sessionId || !id || duplicate()) return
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
    if (disposed || document.visibilityState !== 'visible' || !document.hasFocus() || duplicate()) return
  }
  entries.value.push({ notice, get request() { return message ? undefined : pending() ?? null } })
}

onBeforeUnmount(() => { disposed = true })

defineExpose({ show })
</script>

<style scoped>
.notice-stack {
  top: env(safe-area-inset-top);
  right: env(safe-area-inset-right);
  width: min(26rem, 100vw - env(safe-area-inset-left) - env(safe-area-inset-right));
  max-height: calc(85dvh - env(safe-area-inset-top));
  z-index: 2100;
  overscroll-behavior: contain;
}
</style>
