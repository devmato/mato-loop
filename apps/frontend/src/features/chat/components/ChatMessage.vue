<template>
  <div
    :class="[
      'chat-message',
      `chat-message--${message.role}`,
      {
        'chat-message--compact-history': compactHistory,
        'chat-message--turn-continues': message.continuesAssistantTurn,
        'chat-message--search-target': highlighted
      }
    ]"
    :data-message-id="message.id"
    :data-render-id="message.renderId || message.id"
    tabindex="-1"
  >
    <template v-if="showEvents">
      <template v-for="event in message.timelineEvents" :key="event.key">
        <details v-if="event.summary" class="chat-compaction q-mb-md" @toggle="emit('resized')">
          <summary class="chat-event text-caption app-muted text-center cursor-pointer" @click="emit('resize-start')">
            <span>Kontext verdichtet{{ event.summary.warning ? ' · Ersatzfassung' : '' }} <q-icon class="chat-compaction__arrow" name="expand_more" /></span>
          </summary>
          <div class="work-history__reasoning-detail">
            <time v-if="event.createdAt" class="text-caption" :datetime="event.createdAt">{{ formatAbsoluteDateTime(event.createdAt) }}</time>
            <p class="work-history__reasoning-block">{{ event.summary.text }}</p>
          </div>
        </details>
        <div v-else class="chat-event text-caption app-muted text-center q-mb-md">
          <span>{{ selectionLabel(event) }}</span>
        </div>
      </template>
    </template>
    <div v-if="readOnly && message.role === 'user'" class="chat-message__label row items-center wrap q-gutter-x-sm">Auftrag</div>
    <span v-else-if="message.role === 'user'" class="app-sr-only">Benutzernachricht</span>
    <span v-else-if="message.showAgentLabel" class="app-sr-only">Assistentenantwort</span>
    <q-banner v-if="readOnly && message.kind === 'runtime_error' && message.error" rounded class="app-surface-tonal" role="alert">
      {{ apiErrorMessage(message.error) }}
    </q-banner>
    <AgentActivityPanel
      v-else-if="content || message.workHistory || message.generationStatus === 'interrupted'"
      :hide-provided-files="!readOnly"
      :read-only="readOnly"
      :compact-history="compactHistory"
      :history="message.workHistory"
      :subagents="subagents"
      :activity="message.currentTurn ? live.activity : null"
      :presentation="message.currentTurn ? runPresentation : null"
      :reasoning="message.currentTurn ? live.streamReasoning : null"
      :context-summary="message.currentTurn ? live.streamContextSummary : null"
      :warnings="message.currentTurn ? (readOnly ? live.warnings : live.runWarnings) : emptyItems"
      :trusted-image-origins="trustedImageOrigins"
      :running="live.running && message.currentTurn"
      :expanded="workHistoryExpanded"
      @open-file="emit('open-file', $event)"
      @history-expanded="emit('history-expanded', message.workHistory?.id || message.id, $event)"
      @rendered="emit('rendered')"
      @resize-start="emit('resize-start')"
      @resized="emit('resized')"
      @trust-image-origin="emit('trust-image-origin', $event)"
    >
      <MessageContent
        v-if="!readOnly && message.preparedReply"
        :content="message.preparedReply.markdown"
        :prepared-replies="historyOnly || chat.loading ? [] : message.preparedReply.options"
        class="q-mb-sm"
        @prepared-reply="emit('prepared-reply', $event)"
      />
      <MessageContent
        v-if="content && message.role === 'assistant'"
        class="chat-message__content"
        :content="content"
        :role="message.error ? 'alert' : undefined"
        :file-actions="readOnly ? emptyItems : message.fileActions"
        :research-sources="message.research?.linkedSources || emptyItems"
        :streaming="message.streaming"
        :quotable="!readOnly && canQuote"
        :message-size="messageSize"
        :trusted-image-origins="trustedImageOrigins"
        @open-file="emit('open-file', $event)"
        @rendered="emit('rendered')"
        @trust-image-origin="emit('trust-image-origin', $event)"
        @quote="emit('quote', $event)"
      />
      <div v-else-if="message.quotedContent" class="chat-message__content">
        <template v-for="(block, index) in message.quotedContent" :key="index">
          <ComposerQuote
            v-if="block.type === 'quote'"
            :quote="block"
            :editable="false"
            :file-link="!readOnly"
            :message-size="messageSize"
            class="q-my-sm"
            @open-file="emit('open-file-comment', $event)"
          />
          <div v-else-if="block.text">{{ block.text }}</div>
        </template>
      </div>
      <div v-else-if="message.content" class="chat-message__content">{{ message.commandPrompt || message.content }}</div>
      <router-link
        v-if="message.sourceType === 'sessionHandoff' && message.handoffSourceSessionId"
        :to="{ name: 'chat', query: { session: message.handoffSourceSessionId } }"
        class="text-primary"
      >Ursprungs-Session</router-link>
    </AgentActivityPanel>
    <details
      v-if="!readOnly && message.role === 'user' && message.voice && message.voiceContext?.length"
      class="q-mt-xs"
      @toggle="emit('resized')"
    >
      <summary class="text-caption app-muted cursor-pointer q-py-xs" @click="emit('resize-start')">Gesprächskontext</summary>
      <div class="work-history__reasoning-detail">
        <template v-for="(exchange, index) in message.voiceContext" :key="index">
          <p v-if="exchange.user" class="work-history__reasoning-block"><strong>Du:</strong> {{ exchange.user }}</p>
          <p v-if="exchange.assistant" class="work-history__reasoning-block"><strong>Assistent:</strong> {{ exchange.assistant }}</p>
        </template>
      </div>
    </details>
    <ChatFiles
      v-if="message.attachments?.length"
      class="q-mt-sm"
      :attachments="message.attachments"
      :read-only="readOnly"
    />
    <FileChanges
      :actions="message.fileChanges"
      :git="git"
      :read-only="readOnly"
      @open-file="emit('open-file', $event)"
      @open-diff="emit('open-diff', $event)"
      @resize-start="emit('resize-start')"
      @resized="emit('resized')"
    />
    <ChatFiles
      v-if="!readOnly"
      :actions="message.providedFiles"
      :auto-open-interactive="!historyOnly && !chat.current?.archived"
      :warn-interactive="auth.warnChatInteractivePreview"
      class="q-my-sm"
      @open-file="emit('open-file', $event)"
      @resized="emit('resized')"
    />
    <div
      v-if="message.generationStatus === 'interrupted' && !message.redirected"
      class="app-muted text-caption row items-center q-gutter-x-xs q-mt-sm"
      role="status"
    >
      <q-icon name="cancel" size="14px" aria-hidden="true" />
      <span>{{ message.voice ? 'Sprachbeitrag unterbrochen; der Text kann ungehörte Teile enthalten' : 'Anfrage gestoppt' }}</span>
    </div>
    <div v-if="metadata.visible || message.voice" class="chat-message__meta items-center wrap">
      <q-btn
        v-if="metadata.canUndo"
        flat
        round
        dense
        size="sm"
        icon="undo"
        class="chat-message__meta-action"
        :class="{ 'chat-message__meta-action--hover': !message.deliveryStatus }"
        :disable="metadata.undoDisabled"
        aria-label="Nachricht rückgängig machen"
        @click.stop="message.outboxId ? emit('undo-queued', message.outboxId) : emit('undo', message)"
      >
        <q-tooltip>Nachricht rückgängig machen</q-tooltip>
      </q-btn>
      <template v-for="(label, index) in metadata.labels" :key="label.kind">
        <span :class="`chat-message__meta-${label.kind}`" :title="label.title">{{ label.text }}</span>
        <span v-if="index < metadata.labels.length - 1 || message.voice || message.createdAt" aria-hidden="true">·</span>
      </template>
      <template v-if="message.voice">
        <span><q-icon name="record_voice_over" size="14px" aria-hidden="true" /> Sprachchat</span>
        <span v-if="message.createdAt" aria-hidden="true">·</span>
      </template>
      <time
        v-if="message.createdAt && (readOnly || !message.deliveryStatus)"
        :datetime="message.createdAt"
        :title="metadata.absoluteTime"
        :aria-label="`Gesendet am ${metadata.absoluteTime}`"
      >
        {{ readOnly ? metadata.absoluteTime : metadata.relativeTime }}
      </time>
      <span
        v-if="!readOnly && message.deliveryStatus"
        class="row inline items-center q-gutter-x-xs"
        :class="{ 'text-negative': message.deliveryStatus === 'failed' }"
        role="status"
      >
        <q-icon :name="metadata.deliveryIcon" size="1em" aria-hidden="true" />
        <span>{{ metadata.deliveryLabel }}</span>
        <span v-if="message.deliveryError">· {{ message.deliveryError }}</span>
      </span>
      <span v-if="!readOnly && message.queueRecoveryId" class="text-negative" role="status">Lokaler Versand pausiert</span>
      <q-btn
        v-if="metadata.canRecover"
        flat
        round
        dense
        size="sm"
        icon="refresh"
        color="negative"
        class="chat-message__meta-action"
        :aria-label="message.serverQueued ? 'Verarbeitung fortsetzen' : message.queueRecoveryId ? 'Versand fortsetzen' : 'Nachricht erneut senden'"
        @click.stop="emit('recover')"
      />
      <q-btn
        v-if="metadata.canRetry"
        flat
        round
        dense
        size="sm"
        icon="refresh"
        color="negative"
        class="chat-message__meta-action chat-message__meta-action--retry"
        :loading="metadata.actionLoading"
        :disable="metadata.actionDisabled"
        aria-label="Anfrage erneut starten"
        @click.stop="emit('retry', message)"
      >
        <q-tooltip>Erneut versuchen</q-tooltip>
      </q-btn>
      <q-btn
        v-if="!readOnly && message.role === 'assistant' && content"
        flat round dense size="xs" :icon="copied ? 'check' : 'content_copy'"
        class="chat-message__meta-action chat-message__meta-action--hover q-ml-auto"
        :aria-label="copied ? 'Antwort kopiert' : 'Antwort kopieren'"
        @click.stop="copyAnswer"
      />
    </div>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, ref } from 'vue'
import { copyToClipboard, useQuasar } from 'quasar'
import { useAgentProfileStore } from 'stores/agent-profiles'
import { useAuthStore } from 'stores/auth'
import { useChatStore } from 'src/features/chat/store'
import { chatMessageText, retryAvailableForMessage } from 'src/features/chat/transcript'
import { formatAbsoluteDateTime, formatRelativeDateTime } from 'src/utils/date-time'
import { apiErrorMessage } from 'src/utils/api-errors'
import AgentActivityPanel from './AgentActivityPanel.vue'
import ChatFiles from './ChatFiles.vue'
import ComposerQuote from './ComposerQuote.vue'
import FileChanges from './FileChanges.vue'
import MessageContent from './MessageContent.vue'

const props = defineProps({
  message: { type: Object, required: true },
  messageSize: { type: String, default: 'standard' },
  showEvents: Boolean,
  subagents: { type: Array, default: () => [] },
  runPresentation: { type: Object, default: null },
  trustedImageOrigins: { type: Array, default: () => [] },
  workHistoryExpanded: { type: Boolean, default: null },
  highlighted: Boolean,
  historyOnly: Boolean,
  readOnly: Boolean,
  readOnlyRun: { type: Object, default: null },
  canQuote: Boolean,
  git: { type: Object, default: null },
  messageActionId: { type: String, default: null },
  timestampNow: { type: Number, default: undefined }
})
const emit = defineEmits([
  'undo', 'undo-queued', 'retry', 'recover', 'open-file', 'open-diff', 'open-file-comment',
  'quote', 'prepared-reply', 'history-expanded', 'rendered',
  'resize-start', 'resized', 'trust-image-origin'
])
const emptyItems = Object.freeze([])
const emptyRun = Object.freeze({ running: false, warnings: emptyItems })
const chat = useChatStore()
const auth = useAuthStore()
const agentProfiles = useAgentProfileStore()

function selectionLabel({ profileId, modelName, adaptive }) {
  const parts = []
  if (profileId) {
    const name = agentProfiles.byId(profileId)?.name
    parts.push(name ? `Profil: ${name}` : 'Profil gewechselt')
  }
  if (modelName) parts.push(adaptive ? `Adaptive · ${modelName}` : `Modell: ${modelName}`)
  return parts.join(' · ')
}

const $q = useQuasar()
const live = computed(() => props.readOnly ? props.readOnlyRun || emptyRun : chat)
const content = computed(() => chatMessageText(props.message))
const compactHistory = computed(() => Boolean(props.message.workHistory?.silentEnd && !content.value && !props.message.preparedReply))
const copied = ref(false)
let copyTimer
let disposed = false
onBeforeUnmount(() => {
  disposed = true
  clearTimeout(copyTimer)
})
const metadata = computed(() => {
  const message = props.message
  const labels = []
  if (props.readOnly) return { labels, visible: Boolean(message.createdAt), absoluteTime: formatAbsoluteDateTime(message.createdAt) }
  if (message.role === 'assistant' && !message.continuesAssistantTurn && message.origin !== 'host'
    && !(chat.running && message.currentTurn)) {
    labels.push({ kind: 'agent', text: agentProfiles.byId(message.agentProfileId)?.name || 'Allgemein' })
  }
  if (message.origin === 'host' || (message.role === 'assistant'
    && Boolean(message.hasAssistantContent || content.value) && Boolean(message.modelName))) {
    const text = message.origin === 'host' ? 'Host' : message.modelName
    labels.push({ kind: 'model', text, title: text })
  }
  if (message.role === 'user') {
    const source = message.sourceType === 'automationRun'
      ? `Automation${message.automationName ? ` · ${message.automationName}` : ''}`
      : message.sourceType === 'sessionHandoff' ? 'Session-Übergabe'
        : message.source?.type === 'endpoint' && message.source.provider === 'telegram' ? 'Telegram' : ''
    if (source) labels.push({ kind: 'source', text: source })
  }
  const firstQueuedId = chat.activeQueuedMessages[0]?.id
  return {
    labels,
    visible: Boolean(message.deliveryStatus || message.queueRecoveryId || message.createdAt || labels.length),
    absoluteTime: formatAbsoluteDateTime(message.createdAt),
    relativeTime: formatRelativeDateTime(message.createdAt, props.timestampNow),
    deliveryIcon: message.deliveryStatus === 'sending' ? 'send'
      : message.deliveryStatus === 'failed' ? 'error_outline' : 'schedule',
    deliveryLabel: message.deliveryStatus === 'sending' ? 'Wird gesendet …'
      : message.deliveryStatus === 'queued' ? 'Geplant'
      : message.serverQueued ? 'Verarbeitung pausiert'
      : message.deliveryUnconfirmed ? 'Versand nicht bestätigt' : 'Nicht gesendet',
    canUndo: !props.historyOnly && message.role === 'user' && !chat.current?.archived && !String(message.id).startsWith('local-'),
    canRetry: !props.historyOnly && !chat.current?.archived && retryAvailableForMessage(message, chat.current?.messages, chat.running),
    canRecover: (message.deliveryStatus === 'failed' && message.outboxId === firstQueuedId)
      || Boolean(message.queueRecoveryId && message.queueRecoveryId === firstQueuedId),
    actionLoading: props.messageActionId === message.id,
    undoDisabled: chat.transcriptUnverified || chat.historyActionPending || chat.queueUndoId !== null || props.messageActionId !== null,
    actionDisabled: chat.loading || chat.transcriptUnverified || chat.queueUndoId !== null
      || (props.messageActionId !== null && props.messageActionId !== message.id)
  }
})

async function copyAnswer() {
  try {
    await copyToClipboard(content.value)
    if (disposed) return
    copied.value = true
    clearTimeout(copyTimer)
    copyTimer = setTimeout(() => { copied.value = false }, 1800)
  } catch {
    if (!disposed) $q.notify({ type: 'negative', message: 'Die Antwort konnte nicht kopiert werden.' })
  }
}
</script>
