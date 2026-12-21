<template>
  <div class="chat-page__pane col relative-position">
    <q-scroll-area
      :id="scrollId"
      ref="scrollArea"
      class="chat-page__content fit"
      :class="{ 'chat-page__content--live': showMessages && !readOnly && !historyWindow && displayMessages.length }"
      :aria-busy="loading ? 'true' : 'false'"
      @keydown="handleScrollKey"
      @mousedown="handleScrollAreaMouseDown"
    >
      <div
        ref="scrollContent"
        class="chat-transcript-content"
        :class="[contentClass, { 'chat-messages--small': messageSize === 'small' }]"
        :style="{
          '--chat-transcript-bottom-padding': overlayHeight > 0
            ? `calc(max(0px, ${overlayHeight}px - var(--chat-activity-overlay-overhang)) + 8px)`
            : undefined
        }"
      >
        <div
          v-if="showMessages"
          ref="transcript"
          class="chat-transcript q-pa-md relative-position"
          :class="{ invisible: transcriptPreparing }"
          :inert="transcriptPreparing"
          tabindex="0"
          role="region"
          :aria-label="label"
        >
          <q-infinite-scroll
            v-if="scrollTarget"
            ref="olderHistoryLoader"
            reverse
            :scroll-target="scrollTarget"
            :offset="historyOffset"
            :disable="olderHistoryDisabled"
            @load="loadOlderHistory"
          />
          <q-btn v-if="olderHistoryFailed && !positionLoadFailed" flat dense no-caps color="primary" label="Ältere Nachrichten erneut laden" :disable="historyPaused" @click="retryOlderHistory" />
          <div v-else-if="showHistoryProgress" class="chat-transcript__history-progress" role="status">
            <q-spinner size="16px" aria-hidden="true" />
            <span class="app-sr-only">Ältere Nachrichten werden geladen</span>
          </div>
          <slot name="before" />
          <div class="chat-transcript__messages">
            <div
              v-for="(message, index) in displayMessages"
              :key="message.renderId || message.id"
              class="chat-transcript__item"
              :class="{
                'chat-transcript__item--sending': message.reserveResponseSpace
                  || (message.deliveryStatus === 'sending' && message.outboxId === sendingMessageId),
                'chat-transcript__item--flush-end': overlayHeight > 0 && index === displayMessages.length - 1
              }"
            >
              <ChatMessage
                v-bind="messageProps?.(message)"
                :message="message"
                :message-size="messageSize"
                :show-events="preferences.chatEventsEnabled"
                :read-only="readOnly"
                :read-only-run="readOnly ? source : null"
                :history-only="Boolean(historyWindow)"
                :work-history-expanded="expandedWorkHistoryIds.has(message.workHistory?.id || message.id)"
                :highlighted="highlightedMessageId === message.id"
                v-on="messageActions"
                @history-expanded="setWorkHistoryExpanded"
                @rendered="scheduleTranscriptLayout()"
                @resize-start="beginActivityResize"
                @resized="scheduleTranscriptLayout()"
              />
            </div>
          </div>
          <q-btn v-if="newerHistoryFailed" flat dense no-caps color="primary" label="Neuere Nachrichten erneut laden" :disable="historyPaused" @click="loadNewerHistory" />
          <slot name="after" :history-window="historyWindow" />
        </div>
        <slot v-else :resize-start="beginActivityResize" :resized="scheduleTranscriptLayout" />
      </div>
    </q-scroll-area>
    <div v-if="$slots.overlay" class="chat-transcript-overlay">
      <slot name="overlay" />
      <q-resize-observer :debounce="0" @resize="measuredHeight = $event.height" />
    </div>
    <div v-if="loading" class="chat-transcript chat-history-loading chat-page__session-loading q-pa-md" role="status" aria-label="Session wird geladen">
      <div v-for="width in ['42%', '86%', '64%']" :key="width" class="chat-session-skeleton" aria-hidden="true">
        <q-skeleton type="text" width="88px" />
        <q-skeleton type="text" :width="width" height="24px" />
        <q-skeleton type="text" width="72%" />
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, ref, shallowRef, toRef, watch } from 'vue'
import ChatMessage from './ChatMessage.vue'
import { buildChatTranscript } from '../transcript'
import { parseQuotedMessage } from '../quote-drafts'
import { useChatViewport } from '../useChatViewport'
import { useSessionTabsStore } from '../session-tabs-store'
import { useUserPreferencesStore } from 'src/features/settings/user-preferences-store'

const props = defineProps({
  source: { type: Object, required: true },
  sessionId: { type: String, default: null },
  messageId: { type: String, default: null },
  messages: { type: Array, required: true },
  messageProps: { type: Function, default: null },
  messageActions: { type: Object, default: () => ({}) },
  showMessages: Boolean,
  reserveOverlay: Boolean,
  loadError: Boolean,
  gitAgentId: { type: String, default: null },
  historyPaused: Boolean,
  active: { type: Boolean, default: true },
  readOnly: Boolean,
  scrollId: { type: String, default: 'chat-scroll-area' },
  label: { type: String, default: 'Chatverlauf' },
  contentClass: { type: String, default: '' },
  sendingMessageId: { type: String, default: null }
})
const emit = defineEmits(['inline-git'])
const preferences = useUserPreferencesStore()
const messageSize = computed(() => preferences.messageSize)

const scrollArea = ref(null)
const scrollContent = ref(null)
const transcript = ref(null)
const olderHistoryLoader = ref(null)
// The jump button floats over the transcript; it must not move the scroll boundary.
const measuredHeight = ref(0)
const overlayHeight = computed(() => props.reserveOverlay ? measuredHeight.value : 0)
const historyWindow = shallowRef(null)
const expandedWorkHistoryIds = shallowRef(new Set())
function setWorkHistoryExpanded(id, expanded) {
  const next = new Set(expandedWorkHistoryIds.value)
  if (expanded) next.add(id)
  else next.delete(id)
  expandedWorkHistoryIds.value = next
}
const displayMessages = computed(() => {
  const window = historyWindow.value
  const messages = window ? buildChatTranscript(window.items, [], { contextSummaries: window.contextSummaries }).messages : props.messages
  return props.readOnly ? messages : messages.map(message => {
    if (message.role !== 'user') return message
    const blocks = parseQuotedMessage(message.commandPrompt || message.content || '')
    return blocks.some(block => block.type === 'quote') ? { ...message, quotedContent: blocks } : message
  })
})
watch(() => Boolean(props.gitAgentId && props.active && props.showMessages && !props.readOnly
  && displayMessages.value.some(message => message.fileChanges?.some(change => (
    change.root === 'workspace' && change.executionAgentId === props.gitAgentId
  )))), needed => emit('inline-git', needed), { immediate: true })
const {
  followingBottom, transcriptPreparing, highlightedMessageId, positionLoadFailed, retryPositionLoad,
  scheduleTranscriptLayout, loadOlderHistory, retryOlderHistory, loadNewerHistory,
  scrollTarget, historyOffset, olderHistoryDisabled, olderHistoryFailed, newerHistoryFailed,
  showHistoryProgress, showScrollToBottom, enableFollowMode,
  beginActivityResize, handleScrollKey, handleScrollAreaMouseDown, scrollToTop
} = useChatViewport({
  chat: props.source, tabs: props.readOnly ? null : useSessionTabsStore(),
  routeSessionId: toRef(props, 'sessionId'), routeMessageId: toRef(props, 'messageId'),
  active: toRef(props, 'active'), historyPaused: toRef(props, 'historyPaused'),
  scrollArea, scrollContent, transcript, olderHistoryLoader, displayMessages, historyWindow, setWorkHistoryExpanded
})
const loading = computed(() => !props.loadError && !positionLoadFailed.value
  && (props.showMessages ? transcriptPreparing.value : props.source.loading && !props.source.current))

defineExpose({
  followingBottom, transcriptPreparing, historyWindow, positionLoadFailed, retryPositionLoad,
  showScrollToBottom, enableFollowMode, scheduleTranscriptLayout, scrollToTop
})
</script>
