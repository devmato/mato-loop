<template>
  <div class="chat-composer" :class="{ 'chat-messages--small': messageSize === 'small' }" @pointerdown.capture="updateQueueModifier">
    <q-resize-observer @resize="resizeComposer" />
    <AppMenu
      v-if="paletteOpen" ref="commandMenu" :model-value="paletteOpen" fit no-parent-event no-focus no-refocus
      anchor="top left" self="bottom left" max-height="min(360px, 45dvh)" :max-width="`${composerWidth}px`"
      @update:model-value="!$event && dismissCommands()"
    >
      <CommandList :id="paletteId" ref="commandList" :filter="slashQuery || ''" :disabled="inputDisabled" @selected="selectCommand" @resize="commandMenu?.updatePosition()" />
    </AppMenu>
    <q-dialog v-model="commandHelpOpen" :aria-labelledby="`${paletteId}-help-title`">
      <q-card class="full-width">
        <q-card-section class="row items-center justify-between">
          <div :id="`${paletteId}-help-title`" class="text-h6">MatoLoop-Befehle</div>
          <q-btn v-close-popup flat round dense icon="close" aria-label="Befehlshilfe schließen" />
        </q-card-section>
        <q-separator />
        <q-card-section class="scroll" style="max-height: 65dvh">
          <CommandList :id="`${paletteId}-help`" :disabled="inputDisabled" @selected="selectCommand" />
        </q-card-section>
      </q-card>
    </q-dialog>
    <q-card
      flat
      class="app-surface chat-composer__card"
      @pointerdown="focusInputFromBackground"
      @dragenter="handleDragEnter"
      @dragover="handleDragOver"
      @dragleave="handleDragLeave"
      @drop="handleDrop"
    >
      <div v-if="fileDragDepth > 0" class="chat-composer__dropzone column flex-center text-primary" role="status">
        <q-icon name="attach_file" size="28px" />
        <span class="text-weight-medium">Dateien hier ablegen</span>
      </div>
      <VoicePanel ref="voicePanel" :disabled="inputDisabled" @return-to-chat="focusInput()" />
      <q-form v-show="!voice.active" @submit.prevent="submit">
        <q-input
          :key="`${draftScopeKey || ''}:${messageSize}`"
          ref="input"
          :model-value="draftText"
          borderless dense autogrow type="textarea" rows="1"
          class="chat-composer__input"
          :class="{ 'chat-composer__input--small': messageSize === 'small' }"
          :placeholder="draftHasContent ? undefined : inputPlaceholder"
          :aria-label="inputPlaceholder"
          :disable="(draftDisabled && !lockedWithFocus) || editingQuote !== null"
          :readonly="lockedWithFocus"
          role="combobox" aria-autocomplete="list" :aria-expanded="paletteOpen"
          :aria-controls="paletteOpen ? paletteId : undefined" :aria-activedescendant="paletteOpen ? commandList?.activeId : undefined"
          @update:model-value="updateDraft($event || '')"
          @keydown="handleComposerKeydown"
          @keydown.enter.exact.prevent="submit"
          @blur="resetIpadProfileShortcut"
          @paste="handlePaste"
        />
        <ComposerAttachments
          :attachments="attachments"
          :disabled="inputDisabled"
          class="q-mb-sm"
          @remove="$emit('remove-attachment', $event)"
        >
          <template v-if="draftQuotes.length" #default>
            <ComposerQuote
              v-for="(quote, index) in draftQuotes" :key="`${draftScope}:${index}`"
              :quote="quote" :disabled="inputDisabled || (editingQuote !== null && editingQuote !== index)"
              :message-size="messageSize" class="composer-attachment"
              @open-file="$emit('open-file-comment', $event)"
              @update="updateQuote(index, $event)" @remove="removeQuote(index)" @editing="editingQuote = $event ? index : null"
            />
          </template>
        </ComposerAttachments>
        <q-banner
          v-if="currentDictation?.files?.length"
          dense
          rounded
          class="composer-dictation-failed app-surface-tonal q-mb-sm"
        >
          <template #avatar><q-icon name="record_voice_over" color="warning" /></template>
          <div class="text-weight-medium">Noch nicht angehängte Aufnahmen</div>
          <div class="text-caption app-muted">Die Aufnahmen bleiben bis zum Anhängen oder Verwerfen hier erhalten.</div>
          <div v-for="file in currentDictation.files" :key="file.name" class="q-mt-sm">
            <div class="text-caption ellipsis">{{ file.name }}</div>
            <div class="composer-dictation-actions row q-gutter-xs">
              <q-btn flat dense no-caps icon="attach_file" label="Anhängen" :disable="inputDisabled" @click="attachRecording(file, audioScope)" />
              <q-btn flat dense no-caps icon="download" label="Herunterladen" @click="downloadRecording(file)" />
              <q-btn flat dense no-caps color="negative" icon="delete_outline" label="Verwerfen" @click="discardRecording(file)" />
            </div>
          </div>
        </q-banner>
        <div v-if="effectiveSelection.modelSelectionError" class="text-caption app-muted q-mb-xs" role="status">
          {{ apiErrorMessage({ error: { code: effectiveSelection.modelSelectionError } }) }}
        </div>
        <div class="chat-composer__footer row items-center">
          <SessionSettingsFields
            v-if="!voice.active"
            class="chat-composer__fields"
            :session="session"
            :disabled="inputDisabled"
            :agent-profile-id="session ? chat.activeAgentProfileId : null"
            :fields="['agent', 'model', 'reasoning']"
            compact
            @update="$emit('update', $event)"
            @agent-popup-hide="focusInput()"
          />
          <q-space />
          <input
            :key="draftScopeKey"
            ref="attachmentInput"
            class="composer-file-input"
            type="file"
            multiple
            tabindex="-1"
            @change="selectAttachmentFiles"
          >
          <div class="chat-composer__actions row items-center">
            <q-btn
              flat
              round
              dense
              icon="attach_file"
              class="composer-action"
              type="button"
              aria-label="Dateien anhängen"
              :disable="attachmentsDisabled"
              @click="attachmentInput?.click()"
            >
              <q-tooltip>Dateien anhängen</q-tooltip>
            </q-btn>
            <div
              v-if="recording"
              class="composer-recording-status row items-center text-caption text-negative"
              aria-hidden="true"
            >
              <q-icon name="fiber_manual_record" size="12px" class="composer-recording__pulse" />
              <span>{{ recordingDuration }}</span>
            </div>
            <q-btn
              flat
              round
              dense
              :icon="recording ? 'stop' : 'mic'"
              class="composer-action"
              :color="recording ? 'negative' : undefined"
              type="button"
              :aria-label="recording ? 'Sprachnachricht beenden' : 'Sprachnachricht aufnehmen'"
              :data-microphone-start="recording ? null : ''"
              :loading="starting || finalizing"
              :disable="inputDisabled || starting || finalizing"
              @click="toggleVoiceRecording"
            >
              <q-tooltip>
                {{ recording
                  ? 'Aufnahme beenden und anhängen'
                  : transcriptionUnavailableReason || 'Sprachnachricht aufnehmen, Transkription beim Senden' }}
              </q-tooltip>
            </q-btn>
            <q-btn
              v-if="running"
              flat
              round
              dense
              class="composer-action"
              color="negative"
              icon="stop"
              aria-label="Agent-Anfrage stoppen"
              type="button"
              :loading="stopping"
              :disable="stopping || stopLocked"
              @click="$emit('stop')"
            />
            <q-btn
              v-if="canSendDuringRun"
              flat
              round
              dense
              class="composer-action"
              :color="queueSend && !webSessionCommand ? 'secondary' : 'primary'"
              :icon="queueSend && !webSessionCommand ? 'schedule_send' : 'arrow_upward'"
              :aria-label="webSessionCommand ? 'Befehl ausführen' : voiceActivity ? voiceSendLabel : deferSend || queueSend ? 'Nachricht vormerken' : 'Nachricht jetzt senden'"
              type="button"
              :loading="sendingRecording || starting || finalizing"
              :disable="stopping || (voiceActivity && !canFinishAndSend)"
              @click="submit($event, true)"
            />
            <q-btn
              v-if="canSendDuringRun && !webSessionCommand && (!voiceActivity || canFinishAndSend)"
              flat
              round
              dense
              icon="arrow_drop_down"
              class="composer-action"
              aria-label="Versandart auswählen"
              type="button"
              :disable="stopping"
            >
              <AppMenu anchor="top right" self="bottom right" auto-close @hide="focusInput()">
                <q-list>
                  <q-item clickable @click="sendMode = 'interrupt'">
                    <q-item-section>Jetzt senden</q-item-section>
                    <q-item-section side><q-icon v-if="sendMode === 'interrupt'" name="check" /></q-item-section>
                  </q-item>
                  <q-item clickable @click="sendMode = 'queue'">
                    <q-item-section>Nach dem Lauf senden</q-item-section>
                    <q-item-section side><q-icon v-if="sendMode === 'queue'" name="check" /></q-item-section>
                  </q-item>
                </q-list>
              </AppMenu>
            </q-btn>
            <q-btn
              v-if="showVoiceStart"
              flat round dense icon="headset_mic" class="composer-action" type="button" color="primary"
              aria-label="Sprachmodus starten" data-microphone-start
              :loading="voicePanel?.starting"
              :disable="voiceStartDisabled"
              @click="voicePanel.start()"
            />
            <q-btn
              v-if="!running && !showVoiceStart"
              flat
              round
              dense
              class="composer-action"
              :color="queueSend && !webSessionCommand ? 'secondary' : 'primary'"
              :icon="queueSend && !webSessionCommand ? 'schedule_send' : 'arrow_upward'"
              :aria-label="webSessionCommand ? 'Befehl ausführen' : voiceActivity ? voiceSendLabel : deferSend || queueSend ? 'Nachricht vormerken' : 'Nachricht senden'"
              type="button"
              :loading="sendingRecording || starting || finalizing"
              :disable="voiceActivity ? !canFinishAndSend : sendDisabled"
              @click="submit($event, true)"
            />
          </div>
        </div>
      </q-form>
      <slot name="status" />
    </q-card>
  </div>
</template>

<script setup>
import AppMenu from 'src/shared/ui/AppMenu.vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, useId, watch, watchPostEffect } from 'vue'
import { useQuasar } from 'quasar'
import ComposerAttachments from 'src/features/chat/components/ComposerAttachments.vue'
import ComposerQuote from './ComposerQuote.vue'
import { composerDraftContent, editComposerDraft, readComposerDraft } from '../quote-drafts'
import SessionSettingsFields from 'src/features/chat/components/SessionSettingsFields.vue'
import { useAgentProfileStore } from 'stores/agent-profiles'
import { useAgentIdentityStore } from 'stores/agent-identity'
import { useChatStore } from 'src/features/chat/store'
import { useUserPreferencesStore } from 'src/features/settings/user-preferences-store'
import { useProviderStore } from 'stores/providers'
import { useToolSettingsStore } from 'stores/tool-settings'
import { useConfirm } from 'src/composables/confirm'
import { recorderErrorMessage, useAudioRecorder } from 'src/features/chat/audio-recorder'
import { apiErrorMessage } from 'src/utils/api-errors'
import { clipboardAttachmentFiles } from 'src/features/chat/attachment-drafts'
import { formatAttachmentDuration } from 'src/features/files/attachments'
import { modelSwitchPolicy, sessionModel } from '../session-model'
import CommandList from 'src/features/commands/CommandList.vue'
import { parseWebSessionCommand } from 'src/features/commands/web-session'
import VoicePanel from 'src/features/voice/VoicePanel.vue'
import { useVoiceStore } from 'src/features/voice/store'
import { voiceShortcut } from 'src/mobile/client'

defineOptions({ name: 'ChatComposer' })

const props = defineProps({
  session: { type: Object, default: null },
  draft: { type: String, default: '' },
  readDraft: { type: Function, default: null },
  draftScopeKey: { type: String, default: null },
  draftDisabled: { type: Boolean, default: undefined },
  disabled: Boolean,
  deferSend: Boolean,
  running: Boolean,
  stopping: Boolean,
  queueMode: Boolean,
  attachments: { type: Array, default: () => [] }
})
const emit = defineEmits(['add-attachments', 'remove-attachment', 'open-file-comment', 'send', 'session-command', 'stop', 'update', 'update:draft'])
const stopLocked = ref(false)
let stopLockTimer
const $q = useQuasar()
const canAutofocus = () => !$q.platform?.has?.touch && !$q.platform?.is?.mobile
const identity = useAgentIdentityStore()
const agentProfiles = useAgentProfileStore()
const chat = useChatStore()
const preferences = useUserPreferencesStore()
const messageSize = computed(() => preferences.messageSize)
watch(() => chat.loading, (loading) => {
  if (!loading) return
  clearTimeout(stopLockTimer)
  stopLocked.value = false
})
const voice = useVoiceStore()
const voicePanel = ref(null)
const providers = useProviderStore()
const toolSettings = useToolSettingsStore()
const input = ref(null)
const editingQuote = ref(null)
const attachmentInput = ref(null)
const fileDragDepth = ref(0)
const sendMode = ref('interrupt')
const queueModifier = ref(false)
let ipadProfileShortcutTarget = null
const queueSend = computed(() => queueModifier.value || (props.running ? sendMode.value === 'queue' : props.queueMode))
const commandList = ref(null)
const commandMenu = ref(null)
const commandHelpOpen = ref(false)
const composerWidth = ref(0)
const paletteId = useId()
const draft = computed(() => props.readDraft ? props.readDraft() : props.draft)
const draftScope = computed(() => props.draftScopeKey ?? [chat.draftOwnerUserId, props.session?.id, chat.sessionsProjectId].join(':'))
const composerDraft = shallowRef(readComposerDraft(draft.value))
let lastDraftEdit
watch([draftScope, draft], ([scope, content]) => {
  const edit = lastDraftEdit
  lastDraftEdit = null
  // Only reuse our own scoped update; send/undo, restore and navigation can replace it.
  composerDraft.value = edit?.scope === scope && edit.content === content ? edit : readComposerDraft(content)
}, { flush: 'sync' })
const draftText = computed(() => composerDraft.value.text)
const draftQuotes = computed(() => composerDraft.value.quotes)
watch(draftScope, () => { editingQuote.value = null })
const slashDismissed = ref(false)
const slashQuery = computed(() => /^\/[a-z0-9_-]*$/iu.test(draftText.value) ? draftText.value : null)
const webSessionCommand = computed(() => parseWebSessionCommand(draftText.value))
const paletteOpen = computed(() => !inputDisabled.value && !voiceActivity.value
  && !slashDismissed.value && slashQuery.value !== null)
watch(draft, () => { slashDismissed.value = false })
watch([() => props.session?.id, () => chat.sessionsProjectId], dismissCommands)
const sendingRecording = ref(false)
const { confirm } = useConfirm()
let recordingScope = null
let finishingRequest = null
let unmounted = false
const {
  starting,
  recording,
  finalizing,
  limitReached,
  durationMs: recordingDurationMs,
  startRecording,
  stopRecording,
  cancelRecording
} = useAudioRecorder({
  onAutoStopError: recordingFailed,
  onAutoStopped(file) {
    retainRecording(file, recordingScope)
    if (!unmounted) {
      const message = limitReached.value
        ? 'Die maximale Aufnahmedauer ist erreicht. Die Aufnahme wurde vorbereitet.'
        : 'Die Aufnahme wurde unterbrochen. Der bisherige Teil wurde vorbereitet.'
      $q.notify({ type: 'info', message })
    }
  }
})
const audioScope = computed(() => ({
  sessionId: props.session?.id || null,
  projectId: chat.sessionsProjectId,
  ownerUserId: chat.draftOwnerUserId
}))
const currentDictation = computed(() => props.session && chat.getAudioDictation(audioScope.value.sessionId, audioScope.value.projectId))
const recordingDuration = computed(() => formatAttachmentDuration(recordingDurationMs.value) || '0:00')
const effectiveSelection = computed(() => sessionModel(props.session, providers, chat.activeAgentProfileId))
const modelAvailable = computed(() => providers.selectionOptions(true)
  .some((option) => option.value === effectiveSelection.value.modelId && !option.disable))
const transcriptionModelAvailable = computed(() => (
  Boolean(providers.modelDefaults.audioTranscriptionModelId)
  && providers.capabilityOptions('audio_transcription')
    .some((option) => option.value === providers.modelDefaults.audioTranscriptionModelId)
))
const transcriptionUnavailableReason = computed(() => {
  if (toolSettings.loading || !toolSettings.loaded && !toolSettings.loadFailed) {
    return 'Sprachnachricht aufnehmen; Transkriptionseinstellungen werden geladen.'
  }
  if (toolSettings.loadFailed) return 'Sprachnachricht aufnehmen; automatische Transkription derzeit nicht verfügbar.'
  if (!toolSettings.transcribeAudioAvailable) {
    return 'Sprachnachricht aufnehmen; automatische Transkription ist deaktiviert.'
  }
  if (!transcriptionModelAvailable.value) {
    return 'Sprachnachricht aufnehmen; kein Transkriptionsmodell verfügbar.'
  }
  return ''
})
const inputDisabled = computed(() => !props.session || props.disabled)
const draftDisabled = computed(() => props.draftDisabled ?? inputDisabled.value)
const hasInputFocus = () => input.value?.$el.contains(document.activeElement)
const lockedWithFocus = ref(false)
watch([draftDisabled, draftScope], ([disabled, scope], [, previousScope]) => {
  // A native disabled textarea drops focus. Keep a focused draft read-only during the outbox write.
  lockedWithFocus.value = disabled && scope === previousScope && hasInputFocus()
})
const attachmentsDisabled = computed(() => inputDisabled.value || starting.value || recording.value || finalizing.value)
watch([attachmentsDisabled, () => props.session?.id, () => chat.sessionsProjectId, () => chat.draftOwnerUserId], () => {
  fileDragDepth.value = 0
})
const draftHasContent = computed(() => Boolean(draftText.value.trim() || draftQuotes.value.length || props.attachments.length))
const inputPlaceholder = computed(() => `Eine Nachricht an ${identity.displayName} senden`)
const voiceActivity = computed(() => starting.value || recording.value || finalizing.value || sendingRecording.value)
const voiceAvailable = computed(() => !providers.loading && providers.lastLoadComplete
  && providers.capabilityOptions('realtime_audio').some((option) => (
    !providers.modelDefaults.realtimeModelId || option.value === providers.modelDefaults.realtimeModelId
  )))
const showVoiceStart = computed(() => voiceAvailable.value && !draftHasContent.value && !voiceActivity.value)
// Locally submitted runs can be streaming before the first session snapshot arrives.
const canJoinRun = computed(() => chat.runId && props.session?.id === chat.runSessionId
  && (!props.session.activeRun || props.session.activeRun.id === chat.runId))
const voiceReady = computed(() => showVoiceStart.value && !inputDisabled.value
  && !props.stopping && !chat.cancelRequested && !chat.sessionSettingsPending
  && (!props.running || canJoinRun.value) && !chat.activeQueuedMessages.length)
const voiceStartDisabled = computed(() => !voiceReady.value || voicePanel.value?.starting)
// A sent message remembers its profile locally. Follow voice changes unless the user chose a different draft profile.
watch([() => voice.active && voice.sessionId === chat.current?.id ? chat.current.agentProfileId : null,
  () => voice.sessionId], ([profile, id], [previous, previousId]) => {
  if (id !== previousId || !profile || !previous || draftHasContent.value || chat.drafts.sessionAgentProfiles[id] !== previous) return
  delete chat.drafts.sessionAgentProfiles[voice.sessionId]
  chat.persistDrafts()
})
watchPostEffect(() => {
  const request = voiceShortcut.value
  if (!request) return
  if (document.hidden || request.expires <= Date.now() || (chat.draftOwnerUserId && request.owner !== chat.draftOwnerUserId)) {
    voiceShortcut.value = null
    return
  }
  if (!voicePanel.value || request.owner !== chat.draftOwnerUserId || request.session !== props.session?.id
    || request.session !== chat.current?.id || chat.loading || chat.transcriptUnverified || !chat.outboxLoaded
    || providers.loading || !providers.lastLoadComplete) return
  voiceShortcut.value = null
  if (voice.active) return
  if (!voiceAvailable.value) {
    $q.notify({ type: 'warning', message: 'Kein Echtzeitmodell verfügbar. Du kannst deine Nachricht über die Tastatur diktieren.' })
  } else if (voiceStartDisabled.value) {
    $q.notify({ type: 'warning', message: 'Der Chat ist gerade nicht bereit. Prüfe deinen Entwurf und vorgemerkte Nachrichten.' })
  } else {
    void voicePanel.value.start()
  }
})
const voiceSendLabel = computed(() => queueSend.value ? 'Aufnahme beenden und vormerken' : 'Aufnahme beenden und senden')
const canFinishAndSend = computed(() => (
  recording.value && !webSessionCommand.value && !inputDisabled.value && !starting.value && !finalizing.value && !sendingRecording.value
  && editingQuote.value === null && modelAvailable.value && (!props.running || props.queueMode)
))
const sendDisabled = computed(() => (
  (inputDisabled.value && !props.deferSend)
  || editingQuote.value !== null
  || (props.deferSend && (webSessionCommand.value || slashQuery.value !== null))
  || (!props.deferSend && props.running && !props.queueMode && !webSessionCommand.value)
  || starting.value
  || recording.value
  || finalizing.value
  || sendingRecording.value
  || (!webSessionCommand.value && (Boolean(effectiveSelection.value.modelSelectionError) || (!modelAvailable.value && !props.deferSend)))
  || !draftHasContent.value
))
const canSendDuringRun = computed(() => props.running && (voiceActivity.value || (
  (props.queueMode || webSessionCommand.value) && draftHasContent.value && !sendDisabled.value
)))

function dismissCommands() {
  slashDismissed.value = true
}

function resizeComposer({ width }) {
  composerWidth.value = width
  void nextTick(() => commandMenu.value?.updatePosition())
}

function selectCommand(command) {
  const argumentsText = draftText.value.replace(/^\/[a-z0-9_-]*(?:\s+|$)/iu, '')
  commandHelpOpen.value = false
  dismissCommands()
  updateDraft(`/${command.name} ${argumentsText}`)
  void nextTick(() => focusInput())
}

function updateDraft(text, quotes) {
  if (draftDisabled.value) return
  const edit = editComposerDraft(composerDraft.value, text, quotes)
  if (edit.content === draft.value) return
  lastDraftEdit = { ...edit, scope: draftScope.value }
  emit('update:draft', edit.content, props.draftScopeKey)
}

function updateQuote(index, quote) {
  updateDraft(draftText.value, draftQuotes.value.map((item, position) => position === index ? { ...item, ...quote } : item))
}

function removeQuote(index) {
  updateDraft(draftText.value, draftQuotes.value.filter((_, position) => position !== index))
}

function focusInput({ automatic = false } = {}) {
  if (!draftDisabled.value && (!automatic || canAutofocus())) input.value?.focus()
}

function focusInputFromBackground(event) {
  if (event.pointerType !== 'mouse' || event.button !== 0 || voice.active) return
  if (event.target !== event.currentTarget
    && (!input.value?.$el.contains(event.target) || event.target.tagName === 'TEXTAREA')) return
  event.preventDefault()
  focusInput()
}

async function insertQuote(quote, { focus = true } = {}) {
  if (inputDisabled.value || draftDisabled.value || editingQuote.value !== null) return false
  if (quote.file && draftQuotes.value.some(item => item.file?.commentId === quote.file.commentId)) return true
  updateDraft(draftText.value, [...draftQuotes.value, { ...quote, type: 'quote' }])
  if (focus) {
    await nextTick()
    focusInput()
  }
  return true
}

function lockStopAfterSend() {
  if (props.running) return
  clearTimeout(stopLockTimer)
  stopLocked.value = true
  stopLockTimer = setTimeout(() => { stopLocked.value = false }, 500)
}

function outgoingContent() {
  const { text, quoteMarkdown } = composerDraft.value
  return composerDraftContent(text, quoteMarkdown).trim()
}

function submit(event, fromSendButton = false) {
  if (draftDisabled.value || event?.isComposing || event?.repeat) return
  if (!webSessionCommand.value && paletteOpen.value && (commandList.value?.pending || commandList.value?.selectSuggestion())) return
  if (recording.value) {
    void finishAndSendRecording(fromSendButton)
    return
  }
  if (sendDisabled.value) return
  if (webSessionCommand.value) {
    dismissCommands()
    emit('session-command', webSessionCommand.value)
    return
  }
  if (fromSendButton) {
    lockStopAfterSend()
    focusInput()
  }
  emit('send', outgoingContent(), { interrupt: !props.deferSend && props.running && !queueSend.value }, props.draftScopeKey)
}

function updateQueueModifier(event) {
  queueModifier.value = event.ctrlKey || event.metaKey
  if (event.type === 'keyup' && event.key === 'Meta') resetIpadProfileShortcut()
}

function resetKeyboardModifiers() {
  queueModifier.value = false
  resetIpadProfileShortcut()
}

function resetIpadProfileShortcut() {
  ipadProfileShortcutTarget = null
}

function handleComposerKeydown(event) {
  const ignoreShortcut = inputDisabled.value || event.defaultPrevented || event.repeat || event.isComposing || event.altKey
  const ipadChord = $q.platform.is.ipad && !ignoreShortcut && !event.ctrlKey && !event.shiftKey
    && event.target === document.activeElement
  // iPadOS can report every period as unmodified Escape while Command stays held.
  if (ipadChord && event.key === 'Meta' && event.metaKey) ipadProfileShortcutTarget = event.target
  const ipadProfileShortcut = ipadChord && ipadProfileShortcutTarget === event.target
    && event.key === 'Escape' && event.code === 'Escape' && !event.metaKey
  if (paletteOpen.value && !event.isComposing && ['ArrowDown', 'ArrowUp', 'Escape', 'Tab'].includes(event.key)) {
    if (event.key === 'Escape') dismissCommands()
    else if (event.key === 'Tab') { if (!commandList.value?.select()) return }
    else commandList.value?.move(event.key === 'ArrowDown' ? 1 : -1)
    event.preventDefault()
    event.stopPropagation()
    return
  }
  if (!event.defaultPrevented && !event.isComposing && !event.altKey && !event.shiftKey
    && (event.ctrlKey || event.metaKey) && event.key === 'Enter') {
    event.preventDefault()
    if (!event.repeat) submit(event)
    return
  }
  if (ignoreShortcut || (!ipadProfileShortcut && (event.ctrlKey === event.metaKey || event.code !== 'Period'))) return
  if (event.shiftKey) {
    if (!props.running || props.stopping) return
    sendMode.value = sendMode.value === 'queue' ? 'interrupt' : 'queue'
  } else {
    if (agentProfiles.loading) return
    const { agentIds, keyboardAgentIds } = props.session?.sessionProfile ?? {}
    const switchIds = keyboardAgentIds ?? agentIds
    const current = chat.activeAgentProfileId || agentProfiles.defaultAgentProfileId
    const policy = modelSwitchPolicy(props.session, providers, current)
    const agents = agentProfiles.agents.filter(agent => (!switchIds || switchIds.includes(agent.id))
      && !policy.blocked(props.session, agent.id))
    if (agents.length < 2) return
    const index = agents.findIndex((agent) => agent.id === current)
    if (keyboardAgentIds && index === -1) return
    void chat.updateActive({ agent_profile_id: agents[(index + 1) % agents.length].id }, { draftOnly: true })
  }
  event.preventDefault()
  event.stopPropagation()
}

async function finishAndSendRecording(fromSendButton) {
  if (!canFinishAndSend.value || !recordingScope) return
  const scope = recordingScope
  const draftScopeKey = props.draftScopeKey
  const content = outgoingContent()
  const interrupt = props.running && !queueSend.value
  sendingRecording.value = true
  try {
    const recordedFile = await finishVoiceRecording()
    if (
      !recordedFile || unmounted || inputDisabled.value || scope.ownerUserId !== chat.draftOwnerUserId
      || scope.sessionId !== (chat.current?.id || null)
      || scope.sessionId !== audioScope.value.sessionId
      || scope.projectId !== chat.sessionsProjectId
      || !chat.activeAttachmentDraft.some((attachment) => attachment.file === recordedFile && attachment.voiceMessage)
    ) return
    if (fromSendButton) lockStopAfterSend()
    emit('send', content, { interrupt }, draftScopeKey)
  } finally {
    sendingRecording.value = false
  }
}

function selectAttachmentFiles(event) {
  const files = Array.from(event.target.files || [])
  if (!attachmentsDisabled.value && files.length) emit('add-attachments', files)
  event.target.value = ''
}

function handleDragEnter(event) {
  if (!Array.from(event.dataTransfer?.types || []).includes('Files')) return
  event.preventDefault()
  event.stopPropagation()
  if (!attachmentsDisabled.value) fileDragDepth.value += 1
}

function handleDragOver(event) {
  if (!Array.from(event.dataTransfer?.types || []).includes('Files')) return
  event.preventDefault()
  event.stopPropagation()
  event.dataTransfer.dropEffect = attachmentsDisabled.value ? 'none' : 'copy'
}

function handleDragLeave(event) {
  if (!fileDragDepth.value) return
  event.stopPropagation()
  fileDragDepth.value -= 1
}

function handleDrop(event) {
  fileDragDepth.value = 0
  const files = Array.from(event.dataTransfer?.files || [])
  if (!files.length) return
  event.preventDefault()
  event.stopPropagation()
  if (attachmentsDisabled.value) return
  emit('add-attachments', files)
  focusInput()
}

function handlePaste(event) {
  const files = clipboardAttachmentFiles(event)
  if (!files.length) return
  event.preventDefault()
  if (!attachmentsDisabled.value) emit('add-attachments', files)
}

async function startVoiceRecording() {
  if (inputDisabled.value || starting.value || recording.value || finalizing.value) return
  recordingScope = { ...audioScope.value }
  try {
    await startRecording()
  } catch (error) {
    $q.notify({ type: 'negative', message: recorderErrorMessage(error) })
  }
}

function toggleVoiceRecording() {
  return recording.value ? finishVoiceRecording() : startVoiceRecording()
}

function recordingFailed() {
  if (!unmounted) $q.notify({ type: 'negative', message: 'Die Aufnahme konnte nicht verarbeitet werden.' })
}

function finishVoiceRecording() {
  if (finishingRequest) return finishingRequest
  if (!recording.value) return finalizing.value ? stopRecording().catch(() => {}) : Promise.resolve()
  const scope = recordingScope
  finishingRequest = (async () => {
    try {
      const file = await stopRecording()
      if (file) retainRecording(file, scope)
      return file
    } catch {
      recordingFailed()
    } finally {
      finishingRequest = null
      if (!inputDisabled.value) focusInput()
    }
  })()
  return finishingRequest
}

function retainRecording(file, scope) {
  if (!scope || scope.discarded || scope.ownerUserId !== chat.draftOwnerUserId) return
  const files = chat.getAudioDictation(scope.sessionId, scope.projectId)?.files || []
  if (files.includes(file)) return
  chat.setAudioDictation({ files: [...files, file] }, scope.sessionId, scope.projectId)
  if (!unmounted) attachRecording(file, scope)
}

function removeRecoveryFile(file, scope) {
  const files = (chat.getAudioDictation(scope.sessionId, scope.projectId)?.files || []).filter((item) => item !== file)
  chat.setAudioDictation(files.length ? { files } : null, scope.sessionId, scope.projectId)
}

function attachRecording(file, scope) {
  emit('add-attachments', [file], (result) => {
    if (result?.added === 1 && scope.ownerUserId === chat.draftOwnerUserId) removeRecoveryFile(file, scope)
  }, { ...scope, voiceMessage: true })
}

function downloadRecording(file) {
  if (!file || typeof URL?.createObjectURL !== 'function') return
  const url = URL.createObjectURL(file)
  const link = document.createElement('a')
  link.href = url
  link.download = file.name || 'sprachnachricht.wav'
  link.click()
  URL.revokeObjectURL(url)
}

async function discardRecording(file) {
  const scope = { ...audioScope.value }
  if (!await confirm('Die Aufnahme wird unwiderruflich entfernt.', 'Aufnahme verwerfen?')) return
  if (scope.ownerUserId !== chat.draftOwnerUserId) return
  removeRecoveryFile(file, scope)
  focusInput()
}

async function cancelAudioActivity() {
  if (recordingScope) recordingScope.discarded = true
  await cancelRecording()
}

async function prepareAudioNavigation() {
  if (starting.value) await cancelAudioActivity()
  else await finishVoiceRecording()
}

chat.$onAction(({ name, args, after }) => {
  if (name === 'clearAllAttachmentDrafts') void cancelAudioActivity()
  if (name === 'deleteSession' && args[0] === recordingScope?.sessionId) {
    const scope = recordingScope
    after(() => {
      scope.discarded = true
      if (scope === recordingScope) void cancelAudioActivity()
    })
  }
  if (name === 'removeProjectScope' && args[0] === recordingScope?.projectId) {
    void cancelAudioActivity()
  }
})

watch([() => props.session?.id, () => chat.sessionsProjectId, () => chat.draftOwnerUserId], () => {
  if (recordingScope?.ownerUserId !== chat.draftOwnerUserId) void cancelAudioActivity()
  else void prepareAudioNavigation()
}, { flush: 'sync' })

onMounted(() => {
  window.addEventListener('keydown', updateQueueModifier, true)
  window.addEventListener('keyup', updateQueueModifier, true)
  window.addEventListener('blur', resetKeyboardModifiers)
  if ($q.platform.is.ipad) document.addEventListener('visibilitychange', resetIpadProfileShortcut)
})

onBeforeUnmount(() => {
  unmounted = true
  clearTimeout(stopLockTimer)
  window.removeEventListener('keydown', updateQueueModifier, true)
  window.removeEventListener('keyup', updateQueueModifier, true)
  window.removeEventListener('blur', resetKeyboardModifiers)
  document.removeEventListener('visibilitychange', resetIpadProfileShortcut)
})

defineExpose({
  focus: focusInput,
  hasInputFocus,
  showCommandHelp: () => { commandHelpOpen.value = true },
  insertQuote,
  modelAvailable,
  voiceReady,
  quoteEditing: computed(() => editingQuote.value !== null),
  cancelAudioActivity,
  prepareAudioNavigation,
  hasAudioActivity: () => voiceActivity.value
})
</script>
