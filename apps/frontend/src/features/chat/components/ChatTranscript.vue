<template>
  <div class="chat-page__pane col relative-position">
    <q-scroll-area
      :id="scrollId"
      ref="scrollArea"
      class="chat-page__content fit"
      :aria-busy="loading ? 'true' : 'false'"
      @keydown="handleScrollKey"
      @mousedown="handleScrollAreaMouseDown"
    >
      <div
        ref="scrollContent"
        :class="[contentClass, { 'chat-messages--small': messageSize === 'small' }]"
        :style="{ paddingBottom: historyBottomSpace ? `${historyBottomSpace}px` : undefined }"
      >
        <q-virtual-scroll
          v-if="showMessages"
          ref="virtualScroll"
          class="chat-transcript q-pa-md relative-position"
          :class="{ invisible: transcriptPreparing }"
          :inert="transcriptPreparing"
          tabindex="0"
          role="region"
          :aria-label="label"
          :items="displayMessages"
          :scroll-target="`#${scrollId} > .scroll`"
          :virtual-scroll-item-size="96"
          @virtual-scroll="handleVirtualScroll"
        >
          <template #before>
            <q-banner v-if="olderHistoryFailed && !positionLoadFailed" dense rounded class="app-surface-tonal q-mb-md" role="alert">
              Ältere Nachrichten konnten nicht geladen werden.
              <template #action>
                <q-btn flat dense no-caps color="primary" label="Erneut versuchen" :disable="historyPaused" @click="loadHistory()" />
              </template>
            </q-banner>
            <div v-else-if="showHistoryProgress" class="chat-transcript__history-progress" role="status">
              <q-spinner size="16px" aria-hidden="true" />
              <span class="app-sr-only">Ältere Nachrichten werden geladen</span>
            </div>
            <slot name="before" />
          </template>
          <template #default="{ item: message }">
            <div
              :key="message.renderId || message.id"
              class="chat-transcript__item"
              :class="{ 'chat-transcript__item--sending': message.reserveResponseSpace
                || (message.deliveryStatus === 'sending' && message.outboxId === sendingMessageId) }"
            >
              <ChatMessage
                v-bind="messageProps?.(message)"
                :message="message"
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
          </template>
          <template #after>
            <q-banner v-if="newerHistoryFailed" dense rounded class="app-surface-tonal q-mt-md" role="alert">
              Neuere Nachrichten konnten nicht geladen werden.
              <template #action>
                <q-btn flat dense no-caps color="primary" label="Erneut versuchen" :disable="historyPaused" @click="loadHistory(true)" />
              </template>
            </q-banner>
            <slot name="after" :history-window="historyWindow" :rendered="scheduleTranscriptLayout" />
          </template>
        </q-virtual-scroll>
        <slot v-else :resize-start="beginActivityResize" :resized="scheduleTranscriptLayout" />
      </div>
    </q-scroll-area>
    <div v-if="showLoading" class="chat-transcript chat-history-loading chat-page__session-loading q-pa-md" role="status" aria-label="Session wird geladen">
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

const props = defineProps({
  source: { type: Object, required: true },
  sessionId: { type: String, default: null },
  messageId: { type: String, default: null },
  messages: { type: Array, required: true },
  messageProps: { type: Function, default: null },
  messageActions: { type: Object, default: () => ({}) },
  showMessages: Boolean,
  loadError: Boolean,
  historyPaused: Boolean,
  active: { type: Boolean, default: true },
  readOnly: Boolean,
  scrollId: { type: String, default: 'chat-scroll-area' },
  label: { type: String, default: 'Chatverlauf' },
  contentClass: { type: String, default: '' },
  messageSize: { type: String, default: 'standard' },
  sendingMessageId: { type: String, default: null }
})

const scrollArea = ref(null)
const scrollContent = ref(null)
const virtualScroll = ref(null)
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
const {
  followingBottom, transcriptPreparing, highlightedMessageId, positionLoadFailed, retryPositionLoad,
  scheduleTranscriptLayout, loadHistory, olderHistoryFailed, newerHistoryFailed,
  showHistoryProgress, historyBottomSpace, showScrollToBottom, enableFollowMode,
  beginActivityResize, handleVirtualScroll, handleScrollKey, handleScrollAreaMouseDown, scrollToTop
} = useChatViewport({
  chat: props.source, tabs: props.readOnly ? null : useSessionTabsStore(),
  routeSessionId: toRef(props, 'sessionId'), routeMessageId: toRef(props, 'messageId'),
  active: toRef(props, 'active'), messageSize: toRef(props, 'messageSize'), historyPaused: toRef(props, 'historyPaused'),
  scrollArea, scrollContent, virtualScroll, displayMessages, historyWindow, setWorkHistoryExpanded
})
const loading = computed(() => !props.loadError && !positionLoadFailed.value
  && (props.showMessages ? transcriptPreparing.value : props.source.loading && !props.source.current))
const showLoading = ref(false)
watch([loading, () => props.sessionId], ([pending], _, onCleanup) => {
  showLoading.value = pending && props.readOnly
  if (!pending || props.readOnly) return
  const timer = setTimeout(() => { showLoading.value = true }, 150)
  onCleanup(() => clearTimeout(timer))
}, { immediate: true })

defineExpose({
  followingBottom, transcriptPreparing, historyWindow, positionLoadFailed, retryPositionLoad,
  showScrollToBottom, enableFollowMode, scheduleTranscriptLayout, scrollToTop
})
</script>
