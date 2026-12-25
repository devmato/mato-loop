<template>
  <section
    class="subagent-inspector chat-page__pane column no-wrap full-height"
    aria-labelledby="subagent-inspector-title"
  >
    <header class="row items-start no-wrap q-gutter-sm q-pa-md">
      <div class="col overflow-hidden">
        <q-breadcrumbs aria-label="Session-Navigation" class="q-mb-sm">
          <q-breadcrumbs-el label="Hauptsession" icon="arrow_back" :to="parentRoute" />
          <q-breadcrumbs-el label="Subagent" aria-current="page" />
        </q-breadcrumbs>
        <h1 id="subagent-inspector-title" class="text-h6 q-my-none ellipsis" :title="inspector.current?.title || child?.title">
          {{ inspector.current?.title || child?.title || 'Subagent' }}
        </h1>
        <div class="text-caption app-muted" role="status">
          Nur Lesezugriff · {{ inspector.reconnecting ? 'Verbindung wird wiederhergestellt' : subagentStatus(inspector.run || child?.run) }}
        </div>
      </div>
    </header>
    <q-separator />
    <ChatTranscript
      :source="inspector"
      :session-id="childId"
      :messages="messages"
      :message-props="messageProps"
      :message-actions="messageActions"
      :show-messages="inspector.current?.id === childId"
      :load-error="Boolean(inspector.error)"
      :history-paused="inspector.reconnecting"
      scroll-id="subagent-scroll-area"
      label="Subagentenverlauf"
      read-only
    >
      <q-banner v-if="inspector.error" rounded class="app-surface-tonal q-ma-md" role="alert">
        {{ apiErrorMessage(inspector.error) }}
      </q-banner>
      <template #before>
        <q-banner v-if="inspector.error" rounded class="app-surface-tonal q-mb-md" role="alert">
          {{ apiErrorMessage(inspector.error) }}
        </q-banner>
        <q-banner v-if="pendingApprovals.length || pendingQuestions.length || waiting" rounded class="app-surface-tonal q-mb-md" role="status">
          {{ pendingApprovals.length || pendingQuestions.length
            ? 'Dieser Subagent wartet auf deine Entscheidung in der Hauptsession.'
            : 'Dieser Subagent wartet auf eine neue Anweisung des Hauptagenten.' }}
          <div v-for="approval in pendingApprovals" :key="approval.id" class="text-body2 q-mt-xs">{{ approval.title }}</div>
          <div v-for="question in pendingQuestions" :key="question.id" class="text-body2 q-mt-xs">{{ question.questions?.[0]?.question }}</div>
        </q-banner>
        <div v-if="!messages.length" class="app-muted q-py-lg">Noch keine Nachrichten vorhanden.</div>
      </template>
    </ChatTranscript>
  </section>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import ChatTranscript from 'src/features/chat/components/ChatTranscript.vue'
import { useSubagentStore, subagentStatus } from 'stores/subagents'
import { useApprovalStore } from 'stores/approvals'
import { useQuestionStore } from 'stores/questions'
import { buildChatTranscript } from 'src/features/chat/transcript'
import { agentRunPresentation } from 'src/features/chat/agent-activity'
import { useStreamActivity } from 'src/features/chat/useStreamActivity'
import { apiErrorMessage } from 'src/utils/api-errors'
import { reuseList } from 'src/utils/api-snapshot'

const props = defineProps({ parentId: { type: String, required: true }, childId: { type: String, required: true } })
const route = useRoute()
const inspector = useSubagentStore()
const approvals = useApprovalStore()
const questions = useQuestionStore()
const returnFocus = document.activeElement?.closest('[tabindex]:not([tabindex^="-"])') || document.activeElement
const returnHistoryToggle = returnFocus?.closest('.work-history')?.querySelector('.work-history__toggle')
const returnActivityDock = returnFocus?.closest('.session-activity')?.parentElement
const trustedImageOrigins = ref([])
const parentRoute = computed(() => {
  const query = { ...route.query, session: props.parentId }
  delete query.subagent
  return { name: 'chat', query }
})
const child = computed(() => inspector.children.find((item) => item.id === props.childId))
const pendingApprovals = computed(previous => reuseList(previous, approvals.forSession(props.parentId)
  .filter(item => item.payload?.subagentSessionId === props.childId)))
const pendingQuestions = computed(previous => reuseList(previous, questions.forSession(props.parentId)
  .filter(item => item.payload?.subagentSessionId === props.childId)))
const waiting = computed(() => ['waiting_approval', 'waiting_input'].includes(inspector.run?.status))
const hasStreamText = computed(() => Boolean(inspector.streamContent))
const textPaused = useStreamActivity(inspector, () => inspector.run?.id)
const readStreamText = () => inspector.streamContent
const readProcessOutput = toolCallId => inspector.processOutputs[toolCallId]
const transcript = computed(() => buildChatTranscript(inspector.current?.messages, pendingApprovals.value, {
  running: inspector.running,
  runId: inspector.run?.id,
  toolExecutionActive: inspector.activity.phase === 'processing_tool',
  activeToolCallId: inspector.activity.toolCallId,
  completedToolCallId: inspector.completedToolCallId,
  readProcessOutput,
  questions: pendingQuestions.value,
  contextSummaries: inspector.current?.contextSummaries,
  liveMessage: inspector.running ? {
    id: `live-${props.childId}`, role: 'assistant', liveText: hasStreamText.value ? readStreamText : null,
    userMessageId: inspector.streamUserMessageId,
    research: { linkedSources: inspector.streamResearchSources },
    agentProfileId: inspector.run?.agentProfileId || null,
    streaming: hasStreamText.value, workHistory: { entries: [] }
  } : null
}))
const presentation = computed(() => agentRunPresentation({
  runId: inspector.run?.id,
  running: inspector.running, activity: inspector.activity, textPaused: textPaused.value,
  streamReasoning: inspector.streamReasoning, streamContextSummary: inspector.streamContextSummary,
  transcript: transcript.value
}))
const messages = computed(() => transcript.value.messages)

function trustImageOrigin(origin) {
  if (!trustedImageOrigins.value.includes(origin)) trustedImageOrigins.value.push(origin)
}
const messageProps = message => ({
  runPresentation: message.currentTurn ? presentation.value : null,
  trustedImageOrigins: trustedImageOrigins.value
})
const messageActions = { 'trust-image-origin': trustImageOrigin }
watch([() => props.parentId, () => props.childId], ([parent, id]) => {
  trustedImageOrigins.value = []
  void inspector.open(parent, id)
}, { immediate: true })
onBeforeUnmount(() => {
  inspector.close()
  void nextTick(() => {
    if (!route.query.subagent && route.query.session === props.parentId) {
      const target = returnFocus?.isConnected ? returnFocus : returnHistoryToggle
        || returnActivityDock?.querySelector('.session-activity__chip, .chat-composer__input')
      if (target?.isConnected) target.focus({ preventScroll: true })
    }
  })
})
</script>
