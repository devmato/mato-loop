<template>
  <q-page class="chat-page column no-wrap" style="min-height: 0">
    <q-splitter
      v-model="splitPosition"
      class="chat-workspace-splitter col relative-position"
      :class="{ 'chat-workspace-splitter--maximized': controlCenterMaximized }"
      :limits="splitLimits"
      :disable="!splitterHandleVisible"
      separator-class="bg-transparent"
      :separator-style="splitterHandleVisible
        ? { width: '12px', margin: '0 6px' }
        : { display: 'none' }"
    >
      <template #before>
        <div class="chat-page__pane relative-position full-height" :inert="controlCenterMaximized">
          <SubagentInspector
            v-if="routeSessionId && routeSubagentId"
            class="absolute-full"
            :parent-id="routeSessionId"
            :child-id="routeSubagentId"
          />
          <div class="chat-page__pane column no-wrap full-height" :class="{ invisible: routeSubagentId }" :inert="Boolean(routeSubagentId)">
    <q-banner v-if="!routeSubagentId && chat.current?.archived" class="app-surface-tonal" dense>
      Diese Session ist archiviert. Zum Weiterarbeiten bitte wiederherstellen.
      <template #action>
        <q-btn v-if="chat.running" flat no-caps label="Lauf stoppen" @click="chat.stop()" />
        <q-btn flat no-caps color="primary" label="Archiv öffnen" :to="{ name: 'archive' }" />
      </template>
    </q-banner>
    <div v-if="!routeSubagentId && chat.cachedTranscript && chat.current?.id === routeSessionId" class="text-body2 app-muted q-px-md" role="status">
      Gespeicherter Verlauf · noch nicht abgeglichen
      <q-btn flat dense no-caps color="primary" label="Verlauf abgleichen" :disable="chat.sessionVerifying" @click="loadRouteSession" />
    </div>
    <div v-if="!routeSubagentId && positionLoadFailed" class="text-body2 app-muted q-px-md" role="status">
      Die gewünschte Stelle im Verlauf konnte nicht geladen werden.
      <q-btn flat dense no-caps color="primary" label="Erneut versuchen" @click="retryPositionLoad" />
    </div>
    <ChatTranscript
      ref="transcriptView"
      :active="!routeSubagentId"
      :source="chat"
      :session-id="routeSessionId"
      :message-id="routeMessageId"
      :messages="displayMessages"
      :message-props="transcriptMessageProps"
      :message-actions="transcriptMessageActions"
      :show-messages="showTranscript"
      :load-error="Boolean(chat.loadError)"
      :history-paused="chat.transcriptUnverified"
      :git-agent-id="currentGitContext?.executionAgentId"
      :message-size="chat.activeContext.sessionProfile?.messageSize"
      :sending-message-id="sendingMessageId"
      :content-class="$q.screen.lt.md && showHome && !runPresentation.showActivity && !chat.loading && !chat.loadError
        ? 'chat-page__scroll-content chat-page__scroll-content--mobile-home' : 'chat-page__scroll-content'"
      @inline-git="inlineGitNeeded = $event"
    >
      <template #default="{ resizeStart, resized }">
        <div
          v-if="chat.loadError"
          class="chat-session-state text-center q-pa-lg"
          role="alert"
        >
          <q-icon name="error_outline" color="negative" size="40px" />
          <div class="text-h6 q-mt-sm">Session konnte nicht geladen werden</div>
          <p class="app-muted q-mt-sm">{{ sessionLoadErrorMessage }}</p>
          <q-btn
            unelevated
            no-caps
            color="primary"
            icon="refresh"
            label="Erneut versuchen"
            @click="loadRouteSession"
          />
        </div>

        <HomeContent
          v-else-if="showHome && !runPresentation.showActivity"
        />
        <div v-else-if="isNewConversation && !chat.activeQueuedMessages.length" class="chat-session-state text-center q-pa-lg">
          <template v-if="!runPresentation.showActivity">
            <h1 class="text-h5 text-weight-bold q-mb-sm">Neue Session</h1>
            <p class="text-body1 app-muted">Was möchtest du besprechen?</p>
          </template>
          <AgentActivityPanel
            v-if="runPresentation.showActivity"
            :history="liveWorkHistory"
            :activity="chat.activity"
            :presentation="runPresentation"
            :context-summary="chat.streamContextSummary"
            :warnings="chat.runWarnings"
            :trusted-image-origins="trustedImageOrigins"
            class="text-left"
            running
            @resize-start="resizeStart"
            @resized="resized()"
          />
        </div>
      </template>
      <template #after="{ historyWindow, rendered }">
        <q-btn v-if="subagents.childrenError && !subagents.children.length && !historyWindow" flat dense no-caps color="primary" label="Subagenten erneut laden" @click="subagents.loadChildren()" />
        <SubagentRows v-if="!historyWindow" :children="unmatchedChildren" />
        <RequestDock
          v-if="!historyWindow"
          :key="chat.current?.id"
          :approvals="sessionApprovals"
          :questions="sessionQuestions"
          class="q-mt-md"
          @open-approval-draft="openApprovalDraft"
          @rendered="rendered()"
        />
      </template>
    </ChatTranscript>

    <div
      v-if="!chat.loadError && (audioNavigationPending || (!composerReadOnly && (chat.loading || !routeSessionId || routeSession || chat.current)))"
      v-show="!composerReadOnly"
      class="chat-composer-region"
    >
      <q-banner
        v-if="chat.outboxLoadFailed"
        dense
        rounded
        class="app-surface-tonal q-mx-md q-mt-sm"
      >
        Der lokale Nachrichtenspeicher konnte nicht geladen werden.
        <template #action>
          <q-btn flat dense no-caps label="Erneut versuchen" @click="chat.loadQueuedMessages()" />
        </template>
      </q-banner>
      <div class="chat-input-dock q-pa-md">
        <h2 v-if="showHome" class="text-weight-medium q-mt-none q-mb-sm" :class="$q.screen.lt.sm ? 'text-subtitle2' : 'text-subtitle1'">Neue Session</h2>
        <ComputerChoiceStrip
          v-if="isNewConversation && !chat.activeQueuedMessages.length"
          :session="chat.activeContext"
          :disabled="draftProjectDisabled"
          class="q-mb-sm"
          @update="chat.updateActive"
        />
        <SessionSettingsFields
          v-if="isNewConversation && !chat.activeQueuedMessages.length"
          :session="chat.activeContext"
          :disabled="draftProjectDisabled"
          :fields="['memory']"
          compact
          equal-fields
          class="q-mb-sm"
          @update="chat.updateActive"
        >
          <template #before>
            <div class="chat-start-project row no-wrap items-center">
              <AppSelect
                id="draft-project-select"
                :model-value="routeProjectId"
                :options="draftProjectOptions"
                :disable="draftProjectDisabled"
                :loading="projects.loading || changingDraftProject"
                :clearable="Boolean(routeProjectId)"
                label="Projekt"
                borderless dense stack-label emit-value map-options options-dense hide-bottom-space
                behavior="menu"
                class="draft-project-select q-px-sm text-body2 col"
                aria-label="Projekt wählen oder wechseln"
                @popup-show="loadDraftProjects"
                @update:model-value="changeDraftProject"
              >
                <template #prepend><q-icon name="folder_open" size="18px" /></template>
                <template #selected><span class="ellipsis">{{ draftProjectLabel }}</span></template>
                <template #append>
                  <q-btn
                    flat round dense icon="add"
                    :disable="draftProjectDisabled"
                    aria-label="Neues Projekt erstellen"
                    @click.stop="openDraftProjectCreation"
                  />
                </template>
              </AppSelect>
            </div>
            <WorkspaceField :session="chat.activeContext" :project-id="routeProjectId" :disabled="draftProjectDisabled" @update="chat.updateActive" />
            <AppSelect :model-value="chat.activeContext.sessionTemplateId || templates.defaultTemplateId" :options="templates.templates.map((item) => ({ label: `${item.name}${item.scope === 'personal' ? ' (Persönlich)' : ''}`, value: item.id }))" :disable="draftProjectDisabled" :loading="templates.loading" label="Sessionvorlage" borderless dense stack-label emit-value map-options hide-bottom-space class="chat-start-select q-px-sm text-body2" aria-label="Sessionvorlage auswählen" @update:model-value="changeTemplate">
              <template #prepend><q-icon name="dashboard_customize" size="18px" /></template>
            </AppSelect>
          </template>
        </SessionSettingsFields>
        <SessionTodoStrip
          :todos="chat.current?.todos || emptyItems"
          :collapsed="chat.current?.todosCollapsed || false"
          :saving="savingTodos"
          @update:collapsed="setTodosCollapsed"
        />
        <div class="chat-composer-anchor relative-position">
          <q-btn
            v-if="showTranscript && transcriptView?.showScrollToBottom"
            class="chat-scroll-to-bottom"
            round
            unelevated
            size="sm"
            icon="keyboard_arrow_down"
            aria-label="Zu den neuesten Nachrichten"
            @click="enableFollowMode"
          />
          <ChatComposer
            ref="composer"
            :autofocus="!composerDraftDisabled && !showHome && !routeMessageId"
            :session="routeSessionId ? routeSession : composerMatchesActive && !chat.loading ? chat.activeContext : null"
            :draft-scope-key="composerScopeKey"
            :read-draft="readComposerDraft"
            :draft-disabled="composerDraftDisabled"
            :disabled="composerActionsDisabled"
            :running="composerMatchesActive && !chat.loading && chat.running"
            :stopping="chat.stopping"
            :queue-mode="chat.messageQueueActive"
            :attachments="!composerMatchesActive || chat.loading || pendingDraft ? emptyItems : chat.activeAttachmentDraft"
            @add-attachments="addAttachmentFiles"
            @open-file-comment="openFileComment"
            @remove-attachment="!composerActionsDisabled && chat.removeAttachmentFile($event)"
            @send="send"
            @session-command="runSessionCommand"
            @stop="chat.stop"
            @update="!composerActionsDisabled && chat.updateActive($event)"
            @update:draft="updateComposerDraft"
          />
        </div>
      </div>
    </div>
    <span v-show="!routeSubagentId" class="app-sr-only" role="status" aria-live="polite" aria-atomic="true">
      {{ announcedRunStatus }}
    </span>
          </div>
        </div>
      </template>

      <template #separator>
        <div
          v-if="splitterHandleVisible"
          class="chat-workspace-splitter__handle flex flex-center"
          role="separator"
          aria-label="Breite des Chat-Bereichs ändern"
          aria-orientation="vertical"
          :aria-valuemin="MIN_CONTROL_CENTER_SPLIT_RATIO"
          :aria-valuemax="MAX_CONTROL_CENTER_SPLIT_RATIO"
          :aria-valuenow="controlCenter.splitRatio"
          :aria-valuetext="`${controlCenter.splitRatio} Prozent Chat, ${100 - controlCenter.splitRatio} Prozent Control Center`"
          tabindex="0"
          @keydown="resizeWorkspacePane"
        >
          <q-icon name="drag_indicator" size="18px" />
        </div>
      </template>

      <template #after>
        <aside
          v-if="desktopControlCenterOpen"
          class="chat-workspace-pane full-height"
          aria-label="Control Center"
        >
          <ControlCenterPanel
            maximizable
            :maximized="controlCenterMaximized"
            @toggle-maximized="controlCenterMaximized = !controlCenterMaximized"
          >
            <template v-if="showControlCenterNavigation" #navigation>
              <q-btn
                id="app-navigation-toggle"
                flat
                round
                icon="menu"
                aria-label="Navigation öffnen"
                aria-controls="app-navigation-drawer"
                aria-expanded="false"
                @click="openNavigation"
              />
            </template>
          </ControlCenterPanel>
        </aside>
      </template>
    </q-splitter>
    <SessionTabs v-if="sessionTabsEnabled" enabled :tabs="sessionTabs" :active-key="activeSessionTabKey" :position="sessionTabsPosition" />
    <SkillDraftPreview ref="skillDraftPreview" />
    <ProjectDialog v-if="draftProjectDialogOpen" v-model="draftProjectDialogOpen" @created="selectCreatedDraftProject" />
  </q-page>
</template>

<script setup>
import AppSelect from 'src/shared/ui/AppSelect.vue'
import { computed, inject, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useQuasar } from 'quasar'
import { useRoute, useRouter } from 'vue-router'
import RequestDock from 'src/features/chat/components/RequestDock.vue'
import SkillDraftPreview from 'src/features/approvals/SkillDraftPreview.vue'
import AgentActivityPanel from 'src/features/chat/components/AgentActivityPanel.vue'
import ChatTranscript from 'src/features/chat/components/ChatTranscript.vue'
import HomeContent from 'src/features/home/HomeContent.vue'
import ComputerChoiceStrip from 'src/features/chat/components/ComputerChoiceStrip.vue'
import ProjectDialog from 'src/features/projects/ProjectDialog.vue'
import ChatComposer from 'src/features/chat/components/ChatComposer.vue'
import { runWebSessionCommand } from 'src/features/commands/web-session'
import { newSessionQueueKey, queueKeyForEntry, sessionScopeKey } from './state'
import { readComposerDraft as parseComposerDraft } from './quote-drafts'
import { useChatNavigation } from './useChatNavigation'
import { useSessionTabs } from './useSessionTabs'
import SessionTabs from './components/SessionTabs.vue'
import SessionTodoStrip from 'src/features/chat/components/SessionTodoStrip.vue'
import SessionSettingsFields from 'src/features/chat/components/SessionSettingsFields.vue'
import WorkspaceField from 'src/features/coding/WorkspaceField.vue'
import ControlCenterPanel from 'src/app/control-center/ControlCenterPanel.vue'
import SubagentInspector from 'src/features/subagents/SubagentInspector.vue'
import SubagentRows from 'src/features/subagents/SubagentRows.vue'
import { isActiveSubagent, useSubagentStore } from 'stores/subagents'
import { useAgentProfileStore } from 'stores/agent-profiles'
import { useApprovalStore } from 'stores/approvals'
import { useChatStore } from 'src/features/chat/store'
import {
  MAX_CONTROL_CENTER_SPLIT_RATIO,
  MIN_CONTROL_CENTER_SPLIT_RATIO,
  useControlCenterStore
} from 'stores/control-center'
import { useExecutionAgentStore } from 'stores/execution-agents'
import { useIntegrationStore } from 'stores/integrations'
import { useProviderStore } from 'stores/providers'
import { useProjectStore } from 'stores/projects'
import { useSessionTemplateStore } from 'src/features/settings/session-templates-store'
import { useQuestionStore } from 'stores/questions'
import { useSearchStore } from 'stores/search'
import { useToolSettingsStore } from 'stores/tool-settings'
import { useInstanceLimitsStore } from 'stores/instance-limits'
import { useWorkspaceStore } from 'stores/workspace'
import { gitContext, gitContextKey, useGitChangesStore } from 'src/features/files/git-store'
import { fileCommentComposerKey, readFileComment } from 'src/features/files/file-comments'
import { useConfirm } from 'src/composables/confirm'
import { agentRunPresentation } from 'src/features/chat/agent-activity'
import {
  buildChatTranscript,
  withQueuedTranscriptMessages
} from 'src/features/chat/transcript'
import { apiErrorMessage } from 'src/utils/api-errors'
import { reuseList } from 'src/utils/api-snapshot'
import { notifyError } from 'src/utils/notifications'

defineOptions({ name: 'ChatPage' })

const emptyItems = Object.freeze([])
const route = useRoute()
const router = useRouter()
const $q = useQuasar()
const { confirm } = useConfirm()
const chat = useChatStore()
const search = useSearchStore()
const { enabled: sessionTabsEnabled, tabs: sessionTabs, position: sessionTabsPosition, activeKey: activeSessionTabKey } = useSessionTabs({ chat, route })
const subagents = useSubagentStore()
const agentProfiles = useAgentProfileStore()
const approvals = useApprovalStore()
const questions = useQuestionStore()
const executionAgents = useExecutionAgentStore()
const instanceLimits = useInstanceLimitsStore()
const integrations = useIntegrationStore()
const providers = useProviderStore()
const projects = useProjectStore()
const templates = useSessionTemplateStore()
async function changeTemplate(id) {
  try { await chat.updateActive({ session_template_id: id }) } catch { /* Central API toast. */ }
}
const toolSettings = useToolSettingsStore()
const controlCenter = useControlCenterStore()
const workspace = useWorkspaceStore()
const git = useGitChangesStore()
const currentGitContext = computed(() => {
  const tab = controlCenter.activeTab
  return gitContext(chat.current, tab?.fileTarget, git.current, controlCenter.fileDiffModes[tab?.tabId])
})
const gitAvailable = computed(() => {
  if (!currentGitContext.value) return false
  const agent = executionAgents.byId(currentGitContext.value.executionAgentId)
  return Boolean(agent?.connected && agent.operations?.includes('git.changes'))
})
const currentGit = computed(() => {
  const state = git.current
  return gitAvailable.value && state?.repository && !state.error
    ? state
    : null
})
const inlineGitNeeded = ref(false)
const needsGit = computed(() => controlCenter.open || inlineGitNeeded.value || Boolean(chat.current?.projectId && !controlCenter.gitAutoAdded))
watch([currentGit, () => controlCenter.gitAutoAdded, () => chat.loading], ([state]) => {
  if (chat.loading || !chat.current?.projectId || state?.currentDirectory !== chat.current.currentDirectory) return
  void controlCenter.autoAddGit(state?.repository).catch(() => {})
})
watch([
  () => gitContextKey(currentGitContext.value), gitAvailable, () => chat.running, needsGit,
  () => !chat.loading && !chat.sessionVerifying && !chat.cachedTranscript
], ([key, available, running, needed, transcriptReady], [oldKey, oldAvailable, oldRunning, oldNeeded, oldReady] = []) => {
  git.setContext(available ? currentGitContext.value : null)
  if (available && needed && transcriptReady && (key !== oldKey || !oldAvailable || !oldNeeded || !oldReady || (!running && oldRunning))) {
    void git.refresh(git.current, { suppressErrorToast: !controlCenter.open })
  }
}, { immediate: true })

async function openGitDiff(path) {
  const state = git.current
  if (!state?.repository) return
  try {
    if (path) return await git.openFile(path)
    await git.openChanges()
  } catch { /* Central API toast. */ }
}
const transcriptView = ref(null)
const composer = ref(null)
const savingTodos = ref(false)
async function setTodosCollapsed(collapsed) {
  if (!chat.current || savingTodos.value) return
  savingTodos.value = true
  try {
    await chat.setTodosCollapsed(chat.current.id, collapsed)
  } catch {
    // The API interceptor reports failures; keep the confirmed state.
  } finally {
    savingTodos.value = false
  }
}
const trustedImageOriginsBySession = ref(new Map())
const sendingMessageId = computed(() => chat.queueSendingEntryId || (
  chat.activity.phase === 'submitting' || chat.activePendingMessage?.continuationRunId
    ? chat.activePendingMessage?.id : null
))
const messageTimestampNow = ref(Date.now())
let messageTimestampTimer, runAnnouncementTimer
const messageActionId = ref(null)
const skillDraftPreview = ref(null)
const announcedRunStatus = ref('')
const liveWorkHistory = computed(() => ({
  entries: [],
  observedDurationMs: null,
  activeDurationMs: chat.activity.activeDurationMs,
  activeDurationUpdatedAt: chat.activity.activeDurationUpdatedAt
}))
const { routeSessionId, routeProjectId, routeMessageId, routeSubagentId, routeSession,
  destination, personalRequested, newSessionRequested, audioNavigationPending, loadRouteSession } = useChatNavigation({
  chat, route, router, composer, controlCenter, subagents, projects
})
const isNewConversation = computed(() => !routeSessionId.value && !chat.current && !chat.loading && !chat.loadError)
const showHome = computed(() => isNewConversation.value && !newSessionRequested.value && !chat.activeQueuedMessages.length)
const draftProjectLabel = computed(() => routeProjectId.value
  ? projects.items.find(project => project.id === routeProjectId.value)?.name || 'Projekt'
  : 'Ohne Projekt')
const changingDraftProject = ref(false)
const submittingDraftScopeKey = ref(null)
const composerScopeKey = computed(() => JSON.stringify([
  chat.draftOwnerUserId, routeSessionId.value, routeSessionId.value ? null : routeProjectId.value
]))
const composerReadOnly = computed(() => Boolean(
  routeSession.value?.readOnly || routeSession.value?.archived || routeSession.value?.archivedAt
))
const composerMatchesActive = computed(() => routeSessionId.value
  ? chat.current?.id === routeSessionId.value
  : !personalRequested.value && !chat.current && chat.selectedSessionId === null
    && chat.sessionsProjectId === routeProjectId.value)
const composerHasDraftScope = computed(() => Boolean(chat.draftOwnerUserId) && !chat.loadError && (
  routeSessionId.value ? Boolean(routeSession.value) && !composerReadOnly.value : composerMatchesActive.value && !chat.loading
))
const pendingDraft = computed(() => {
  const pending = chat.pendingOutboxEntry
  return Boolean(pending && !pending.preserveDraft && queueKeyForEntry(pending) === (
    routeSessionId.value || newSessionQueueKey(routeProjectId.value)
  ))
})
const composerActionsDisabled = computed(() => !composerHasDraftScope.value || !composerMatchesActive.value
  || chat.loading || chat.sessionVerifying || chat.cachedTranscript || changingDraftProject.value || !chat.outboxLoaded || chat.outboxSaving
  || chat.historyActionPending || Boolean(chat.queueUndoId) || pendingDraft.value
  || (!routeSessionId.value && chat.activeQueuedMessages.length > 0))
const composerDraftDisabled = computed(() => !composerHasDraftScope.value || pendingDraft.value
  || chat.historyActionPending || Boolean(chat.queueUndoId)
  || (routeSessionId.value ? submittingDraftScopeKey.value === composerScopeKey.value : composerActionsDisabled.value))
const readComposerDraft = () => {
  if (!composerHasDraftScope.value || pendingDraft.value) return ''
  const id = routeSessionId.value
  return id ? chat.drafts.sessionMessages[id] || '' : chat.drafts.newSessions[sessionScopeKey(routeProjectId.value)]?.message || ''
}
function updateComposerDraft(message, scopeKey) {
  if (composerDraftDisabled.value || scopeKey !== composerScopeKey.value) return
  chat.setDraft(message, { defer: true, sessionId: routeSessionId.value, projectId: routeProjectId.value })
}
const canQuote = computed(() => Boolean(composer.value) && !composer.value?.quoteEditing && !composerActionsDisabled.value)
const fileCommentComposer = inject(fileCommentComposerKey, null)
const canAttachFileComment = computed(() => canQuote.value && !composerDraftDisabled.value)
const fileCommentBridge = {
  available: canAttachFileComment,
  async attach(quote, sessionId, owner) {
    if (!canAttachFileComment.value || owner !== chat.draftOwnerUserId
      || (sessionId && sessionId !== chat.current?.id)) return false
    const scope = composerScopeKey.value
    const added = await composer.value?.insertQuote(quote, { focus: false })
    if (scope !== composerScopeKey.value) return added
    if (added && !$q.screen.gt.sm && controlCenter.open) {
      try { await controlCenter.setOpen(false) } catch { /* The API handler reports the error. */ }
    }
    if (added) controlCenterMaximized.value = false
    return added
  }
}
if (fileCommentComposer) fileCommentComposer.value = fileCommentBridge
onBeforeUnmount(() => {
  if (fileCommentComposer?.value === fileCommentBridge) fileCommentComposer.value = null
})
const draftProjectDialogOpen = ref(false)
let draftProjectCreationContext = null
const draftProjectOptions = computed(() => [
  { label: 'Ohne Projekt', value: null },
  ...projects.items.map(project => ({ label: project.name, value: project.id }))
])
const draftProjectDisabled = computed(() => changingDraftProject.value || !isNewConversation.value
  || routeProjectId.value !== chat.sessionsProjectId || !chat.outboxLoaded
  || chat.running || chat.outboxSaving
  || chat.activeQueuedMessages.length > 0 || Boolean(chat.emptySessionPromise || chat.queueDrainPromise))
const sessionApprovals = computed(previous => !chat.loading && chat.current?.id === routeSessionId.value
  ? reuseList(previous, approvals.forSession(chat.current.id)) : emptyItems)
const sessionQuestions = computed(previous => !chat.loading && chat.current?.id === routeSessionId.value
  ? reuseList(previous, questions.forSession(chat.current.id)) : emptyItems)
const activeQuestion = computed(() => sessionQuestions.value[0] || null)
const hasStreamText = computed(() => Boolean(chat.streamContent))
const readStreamText = () => chat.streamContent
const readProcessOutput = toolCallId => chat.processOutputs[toolCallId]
const transcript = computed(() => buildChatTranscript(
  chat.current?.messages,
  sessionApprovals.value,
  {
    running: chat.running && chat.activity.phase !== 'submitting',
    runId: chat.runId || chat.current?.activeRun?.id,
    toolExecutionActive: chat.activity.phase === 'processing_tool',
    activeToolCallId: chat.activity.toolCallId,
    completedToolCallId: chat.completedToolCallId,
    readProcessOutput,
    questions: sessionQuestions.value,
    contextSummaries: chat.current?.contextSummaries,
    liveMessage: chat.running && chat.activity.phase !== 'submitting' ? {
      id: `live-${chat.runId}`,
      role: 'assistant',
      userMessageId: chat.streamUserMessageId,
      liveText: hasStreamText.value ? readStreamText : null,
      modelName: chat.streamModelName,
      research: { linkedSources: chat.streamResearchSources },
      agentProfileId: chat.runAgentProfileId || chat.current?.activeRun?.agentProfileId || null,
      streaming: hasStreamText.value,
      workHistory: liveWorkHistory.value
    } : null
  }
))
const latestAssistantMessageId = computed(() => (
  transcript.value.messages.findLast((message) => message.role === 'assistant')?.id
))
const childrenByMessage = computed(() => {
  const result = new Map()
  for (const message of transcript.value.messages) {
    const children = subagents.children.filter((child) => (
      (message.id === latestAssistantMessageId.value && isActiveSubagent(child))
      || (message.workHistory?.entries || []).some((entry) => (
        entry.tool?.id === child.spawnedByToolCallId && entry.runId === child.spawnedByRunId
      ))
    ))
    if (children.length) result.set(message.id, children)
  }
  return result
})
const unmatchedChildren = computed(() => {
  const matched = new Set([...childrenByMessage.value.values()].flat().map((child) => child.id))
  return subagents.children.filter((child) => isActiveSubagent(child) && !matched.has(child.id))
})
const displayMessages = computed(() => withQueuedTranscriptMessages(
  transcript.value.messages,
  chat.activeQueuedMessages.filter(({ id, afterRunId }) => !chat.removingQueuedId
    || (id !== chat.removingQueuedId && afterRunId !== chat.removingQueuedId)),
  chat.queueSendingEntryId, chat.activePendingMessage?.id
))
const runPresentation = computed(() => agentRunPresentation({
  runId: chat.runId || chat.current?.activeRun?.id,
  running: chat.running,
  stopping: chat.stopping,
  activity: chat.activity,
  streamReasoning: chat.streamReasoning,
  streamContextSummary: chat.streamContextSummary,
  streamContent: hasStreamText.value,
  transcript: transcript.value
}))
const trustedImageOrigins = computed(() => (
  trustedImageOriginsBySession.value.get(chat.current?.id) || emptyItems
))
const showTranscript = computed(() => !chat.loadError && Boolean(routeSessionId.value
  ? chat.current?.id === routeSessionId.value : chat.current || chat.activeQueuedMessages.length))
const followingBottom = computed(() => transcriptView.value?.followingBottom ?? true)
const positionLoadFailed = computed(() => transcriptView.value?.positionLoadFailed)
const retryPositionLoad = () => transcriptView.value?.retryPositionLoad()
const enableFollowMode = () => transcriptView.value?.enableFollowMode()
const transcriptMessageProps = message => ({
  subagents: childrenByMessage.value.get(message.id) || emptyItems,
  showActiveSubagents: message.id === latestAssistantMessageId.value,
  runPresentation: message.currentTurn ? runPresentation.value : null,
  trustedImageOrigins: trustedImageOrigins.value,
  canQuote: canQuote.value,
  git: currentGit.value,
  messageActionId: messageActionId.value,
  timestampNow: messageTimestampNow.value
})
const transcriptMessageActions = {
  undo: undoMessage, 'undo-queued': undoQueuedMessage, retry: retryMessage,
  recover: () => chat.resumeQueuedSend(), 'open-file': openToolFile, 'open-diff': openGitDiff,
  quote: addQuote, 'open-file-comment': openFileComment,
  'prepared-reply': sendPreparedAnswer, 'trust-image-origin': trustImageOrigin
}
watch(() => transcriptView.value && !transcriptView.value.transcriptPreparing && !transcriptView.value.historyWindow && followingBottom.value
  && !chat.loadError && !chat.cachedTranscript && !chat.sessionVerifying && chat.current?.id === routeSessionId.value ? routeSessionId.value : null,
id => { chat.liveTranscriptSessionId = id }, { immediate: true, flush: 'post' })
const sessionLoadErrorMessage = computed(() => (
  apiErrorMessage(chat.loadError, 'Die Session konnte nicht geladen werden.')
))
const desktopControlCenterOpen = computed(() => controlCenter.open && $q.screen.gt.sm)
const { maximized: controlCenterMaximized, showNavigation: showControlCenterNavigation, openNavigation } = inject(
  'controlCenterLayout',
  () => ({ maximized: ref(false) }),
  true
)
const splitterHandleVisible = computed(() => desktopControlCenterOpen.value && !controlCenterMaximized.value)
watch(desktopControlCenterOpen, (open) => {
  if (!open) controlCenterMaximized.value = false
})
const splitLimits = computed(() => (
  desktopControlCenterOpen.value
    ? [MIN_CONTROL_CENTER_SPLIT_RATIO, MAX_CONTROL_CENTER_SPLIT_RATIO]
    : [100, 100]
))
const splitPosition = computed({
  get: () => desktopControlCenterOpen.value ? controlCenter.splitRatio : 100,
  set: (value) => {
    if (splitterHandleVisible.value) controlCenter.setSplitRatio(value)
  }
})

function resizeWorkspacePane(event) {
  let ratio = controlCenter.splitRatio
  if (event.key === 'ArrowLeft') ratio -= 2
  else if (event.key === 'ArrowRight') ratio += 2
  else if (event.key === 'Home') ratio = MIN_CONTROL_CENTER_SPLIT_RATIO
  else if (event.key === 'End') ratio = MAX_CONTROL_CENTER_SPLIT_RATIO
  else return
  event.preventDefault()
  controlCenter.setSplitRatio(Math.min(
    MAX_CONTROL_CENTER_SPLIT_RATIO,
    Math.max(MIN_CONTROL_CENTER_SPLIT_RATIO, ratio)
  ))
}

async function openToolFile(action) {
  const sessionId = action?.sessionId
  if (!sessionId || chat.current?.id !== sessionId) return
  const target = await workspace.resolveFileTarget(action)
  if (target && chat.current?.id === sessionId) await controlCenter.openFile(target)
}

function openApprovalDraft(approval) {
  return skillDraftPreview.value?.open(approval)
}

function trustImageOrigin(origin) {
  const sessionId = chat.current?.id
  if (!sessionId || trustedImageOrigins.value.includes(origin)) return
  const next = new Map(trustedImageOriginsBySession.value)
  next.set(sessionId, [...trustedImageOrigins.value, origin])
  trustedImageOriginsBySession.value = next
}

async function openFileComment(file) {
  if (composerReadOnly.value || !composerMatchesActive.value) return
  const owner = chat.draftOwnerUserId
  const scope = composerScopeKey.value
  const comment = readFileComment(owner, file.commentId)
  if (!comment?.target) {
    $q.notify({ type: 'info', message: 'Der Editor-Kommentar ist in diesem Browser nicht verfügbar.' })
    return
  }
  try {
    const tabId = await controlCenter.openFile(comment.target)
    if (tabId && scope === composerScopeKey.value) {
      workspace.fileCommentJump = { tabId, owner, fileKey: comment.fileKey, commentId: comment.id }
    } else if (!tabId) {
      $q.notify({ type: 'info', message: 'Die Datei konnte nicht geöffnet werden.' })
    }
  } catch (error) {
    notifyError(error)
  }
}

async function addQuote(quote) {
  if (!canQuote.value) return
  await composer.value?.insertQuote(quote)
}

function confirmHistoryUndo(running) {
  const runningHint = running ? ' Die laufende Anfrage wird dabei abgebrochen.' : ''
  return confirm(
    `Diese Nachricht und alle späteren Chatnachrichten werden entfernt.${runningHint} `
      + 'Der aktuelle Entwurf, seine Anhänge und ein vorhandenes Diktat werden ersetzt. '
      + 'Bereits ausgeführte Tool-, Datei-, Berechtigungs- und Memory-Aktionen bleiben bestehen.',
    'Nachricht rückgängig machen?',
    { okLabel: 'Rückgängig machen' }
  )
}

function undoBlockedByAudio() {
  if (!composer.value?.hasAudioActivity?.()) return false
  $q.notify({
    type: 'info',
    message: 'Beende oder brich zuerst die laufende Aufnahme beziehungsweise Transkription ab.'
  })
  return true
}

async function undoMessage(message) {
  if (chat.transcriptUnverified || undoBlockedByAudio()) return
  const session = chat.current
  const version = chat.sessionLoadVersion
  messageActionId.value = message.id
  try {
    if (!await confirmHistoryUndo(chat.running) || chat.current?.id !== session?.id || chat.sessionLoadVersion !== version) return
    await chat.undoUserMessage(message)
    await nextTick()
    composer.value?.focus()
  } finally {
    messageActionId.value = null
  }
}

async function undoQueuedMessage(id) {
  if (chat.transcriptUnverified || messageActionId.value !== null || undoBlockedByAudio()) return
  const key = chat.activeQueueKey
  const pending = chat.activePendingMessage
  const hasDraft = (pending?.id !== id || pending.preserveDraft) && Boolean(
    chat.activeDraft.trim()
    || chat.activeAttachmentDraft.length
    || chat.getAudioDictation(chat.current?.id || null)
  )
  const restored = await chat.restoreQueuedMessage(id, key, {
    confirmDraftUndo: hasDraft ? () => confirm(
      'Der aktuelle Entwurf, seine Anhänge und ein vorhandenes Diktat werden ersetzt.',
      'Nachricht zurück in den Entwurf holen?',
      { okLabel: 'Rückgängig machen' }
    ) : null,
    confirmSentUndo: (session) => confirmHistoryUndo(Boolean(session.activeRun || (chat.current?.id === session.id && chat.running)))
  })
  if (!restored) return
  await nextTick()
  composer.value?.focus()
}

async function retryMessage(message) {
  if (chat.transcriptUnverified) return
  const sessionId = chat.current?.id
  const version = chat.sessionLoadVersion
  const accepted = await confirm(
    'Die Anfrage wird erneut gestartet. Bereits ausgeführte Aktionen werden nicht rückgängig gemacht '
      + 'und können erneut ausgeführt werden.',
    'Antwort erneut versuchen?',
    { okLabel: 'Erneut versuchen', okColor: 'primary' }
  )
  if (!accepted || chat.current?.id !== sessionId || chat.sessionLoadVersion !== version || chat.transcriptUnverified) return
  enableFollowMode()
  messageActionId.value = message.id
  try {
    const result = await chat.retryFailedMessage(message)
    if (!result || chat.current?.id !== sessionId) return
    await nextTick()
    transcriptView.value?.scheduleTranscriptLayout()
  } finally {
    messageActionId.value = null
  }
}

async function loadDraftProjects() {
  if (projects.loading || projects.loaded && !projects.loadFailed) return
  try {
    await projects.fetchAll()
  } catch {
    // The central API interceptor displays the error; reopening retries the list.
  }
}

function openDraftProjectCreation() {
  if (draftProjectDisabled.value) return
  draftProjectCreationContext = { path: route.fullPath, ownerUserId: chat.draftOwnerUserId }
  draftProjectDialogOpen.value = true
}

async function selectCreatedDraftProject(project) {
  const context = draftProjectCreationContext
  draftProjectCreationContext = null
  if (!context || context.path !== route.fullPath || context.ownerUserId !== chat.draftOwnerUserId) return
  await changeDraftProject(project.id)
}

async function changeDraftProject(projectId) {
  if (draftProjectDisabled.value || projectId === chat.sessionsProjectId) return
  const sourceProjectId = chat.sessionsProjectId
  const ownerUserId = chat.draftOwnerUserId
  changingDraftProject.value = true
  chat.sessionSettingsPending += 1
  try {
    await composer.value?.prepareAudioNavigation?.()
    if (!isNewConversation.value || chat.sessionsProjectId !== sourceProjectId || chat.draftOwnerUserId !== ownerUserId) return
    let carryDraft = chat.hasNewSessionDraft(sourceProjectId)
    if (carryDraft && chat.hasNewSessionDraft(projectId)) {
      if (!await confirm(
        'Im Ziel gibt es bereits einen Entwurf oder vorgemerkte Nachrichten. Dein aktueller Entwurf bleibt im bisherigen Bereich erhalten. Möchtest du den vorhandenen Stand öffnen?',
        'Vorhandener Entwurf', { okLabel: 'Vorhandenen öffnen', okColor: 'primary' }
      )) return
      carryDraft = false
    }
    if (!isNewConversation.value || chat.sessionsProjectId !== sourceProjectId || chat.draftOwnerUserId !== ownerUserId) return
    const query = { ...route.query }
    if (projectId) query.project = projectId
    else delete query.project
    if (await router.replace({ name: 'chat', query })) return
    if (!isNewConversation.value || routeProjectId.value !== projectId || chat.draftOwnerUserId !== ownerUserId) return
    await chat.setSessionScope(projectId).catch(() => {})
    if (!isNewConversation.value || routeProjectId.value !== projectId || chat.draftOwnerUserId !== ownerUserId) return
    if (carryDraft && !chat.moveNewSessionDraft(sourceProjectId, projectId)) {
      $q.notify({ type: 'info', message: 'Der vorhandene Entwurf wurde geöffnet. Dein bisheriger Entwurf bleibt erhalten.' })
    }
  } catch (error) {
    notifyError(error)
  } finally {
    changingDraftProject.value = false
    chat.sessionSettingsPending = Math.max(0, chat.sessionSettingsPending - 1)
  }
}

async function loadBackgroundData() {
  const [providerResult, , integrationResult, , , defaultsResult] = await Promise.allSettled([
    providers.fetchEffective(),
    templates.load(),
    integrations.fetchEffectiveSearch(),
    approvals.ensurePending(),
    questions.ensurePending(),
    chat.fetchDefaults(),
    toolSettings.fetchAvailability(),
    instanceLimits.fetchSettings(),
    agentProfiles.fetchAgents()
  ])
  if (
    providerResult.status === 'fulfilled'
    && providers.lastLoadComplete
    && integrationResult.status === 'fulfilled'
    && defaultsResult.status === 'fulfilled'
  ) {
    await chat.reconcileNewSession(
      providers.selectionOptions(null, true)
        .filter((option) => !option.disable)
        .map((option) => option.value)
    ).catch(() => {})
  }
}

async function send(content, options) {
  if (composerActionsDisabled.value) return
  const scopeKey = composerScopeKey.value
  submittingDraftScopeKey.value = scopeKey
  try {
    enableFollowMode()
    await chat.send(content, options)
  } finally {
    if (!chat.outboxSaving && submittingDraftScopeKey.value === scopeKey) submittingDraftScopeKey.value = null
    await nextTick()
    if (scopeKey === composerScopeKey.value) composer.value?.focus()
  }
}

async function sendPreparedAnswer(content) {
  enableFollowMode()
  await chat.send(content, { preserveDraft: true })
}

async function runSessionCommand(command) {
  if (composerActionsDisabled.value) return
  const sessionId = routeSessionId.value, projectId = routeProjectId.value, owner = chat.draftOwnerUserId
  const draftAtSource = () => sessionId ? chat.drafts.sessionMessages[sessionId] || ''
    : chat.drafts.newSessions[sessionScopeKey(projectId)]?.message || ''
  const initialDraft = draftAtSource()
  try {
    const handled = await runWebSessionCommand(command, {
      chat, router, projectId, search, showHelp: () => composer.value?.showCommandHelp(),
      notify: (message, type = 'info') => $q.notify({ type, message })
    })
    if (handled && chat.draftOwnerUserId === owner && draftAtSource() === initialDraft) {
      chat.setDraft(parseComposerDraft(initialDraft).quoteMarkdown, { sessionId, projectId })
    }
  } catch (error) {
    notifyError(error)
  }
}

function addAttachmentFiles(files, done, options) {
  // A recording finishing during navigation still belongs to its original scope.
  if (options ? options.ownerUserId !== chat.draftOwnerUserId : composerActionsDisabled.value) return
  const result = chat.addAttachmentFiles(files, options)
  if (result.error) $q.notify({ type: 'negative', message: result.error })
  done?.(result)
}

watch(() => chat.outboxSaving, saving => {
  // The send may wait for settings before exposing its pending outbox entry.
  if (!saving) submittingDraftScopeKey.value = null
}, { flush: 'sync' })
let focusedDestination = null
watch([destination, composerDraftDisabled, routeMessageId, composer], ([target, disabled, message, input], [previous]) => {
  if (target !== previous) focusedDestination = null
  if (!input || disabled || message || focusedDestination === target || (!routeSessionId.value && !newSessionRequested.value)) return
  focusedDestination = target
  input.focus({ automatic: true })
}, { flush: 'post', immediate: true })
watch(showHome, async (shown) => {
  if (!shown) return
  await nextTick()
  transcriptView.value?.scrollToTop()
})
watch(
  () => runPresentation.value.announcement,
  (value) => {
    clearTimeout(runAnnouncementTimer)
    if (!value) {
      announcedRunStatus.value = ''
      return
    }
    runAnnouncementTimer = window.setTimeout(() => {
      announcedRunStatus.value = value
    }, 250)
  },
  { immediate: true }
)
watch(
  [activeQuestion, () => chat.running, composerScopeKey],
  async ([question, running, scope], [previousQuestion, wasRunning, previousScope]) => {
    if (scope !== previousScope || question || running || (!previousQuestion && !wasRunning)) return
    await nextTick()
    if (scope === composerScopeKey.value && !routeMessageId.value) composer.value?.focus({ automatic: true })
  }
)
watch(
  () => chat.queuedSendReady,
  (ready) => {
    if (ready) void chat.drainOutbox()
  },
  { immediate: true }
)
onMounted(() => {
  messageTimestampTimer = window.setInterval(() => {
    messageTimestampNow.value = Date.now()
  }, 60_000)
  void loadBackgroundData()
  if (!executionAgents.loaded) void executionAgents.fetchAll().catch(() => {})
})
onBeforeUnmount(() => {
  chat.liveTranscriptSessionId = null
  controlCenterMaximized.value = false
  draftProjectCreationContext = null
  window.clearInterval(messageTimestampTimer)
  clearTimeout(runAnnouncementTimer)
})
</script>
