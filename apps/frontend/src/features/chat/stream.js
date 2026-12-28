import { markRaw } from 'vue'
import { api } from 'src/boot/axios'
import { useAgentIdentityStore } from 'src/stores/agent-identity'
import { useApprovalStore } from 'src/stores/approvals'
import { useControlCenterStore } from 'src/stores/control-center'
import { useOneDriveStore } from 'src/stores/onedrive'
import { useQuestionStore } from 'src/stores/questions'
import { useSubagentStore } from 'src/stores/subagents'
import { useWorkspaceStore } from 'src/stores/workspace'
import { withReasoningLabel } from 'src/features/chat/agent-activity'
import { mergeResearchSources } from 'src/features/chat/research-sources'
import { managedSessionFileTarget, toolFileActions, toolOutputAttachments } from 'src/features/files/attachments'
import { notifyError } from 'src/utils/notifications'
import { ACTIVE_TITLE_GENERATION_STATUSES, FILESYSTEM_MUTATION_TOOLS, controlCenterFileTarget, mergeMessages, resolvedFileTarget } from 'src/features/chat/model'

const STREAM_UPDATE_INTERVAL_MS = 50
const quiet = { suppressErrorToast: true }

export const streamActions = {
    async controlWakeup(wakeupId, action) {
      const { runSessionId: sessionId, runId } = this
      if (!this.running || !sessionId || !runId || this.current?.id !== sessionId || this.current.readOnly
        || this.selectedSessionId !== sessionId || this.activity.wakeup?.id !== wakeupId) return
      await api.post(`/sessions/${sessionId}/runs/${runId}/wakeup/${wakeupId}/${action}`)
      if (this.runId === runId && this.activity.wakeup?.id === wakeupId) this.activity.wakeup = null
    },
    watchRun(sessionId, runId, run = {}) {
      this.activity.wakeup = null
      this.streamUserMessageId = null
      this.streamModelSelection = null
      if (this.current?.id === sessionId && this.current.latestRunId !== runId) {
        if (this.current.todos?.every((todo) => ['completed', 'cancelled'].includes(todo.status))) {
          this.current.todos = []
        }
        this.current.latestRunId = runId
      }
      clearTimeout(this.reconnectTimer)
      this.reconnectTimer = null
      if (!run.reconnecting) this.reconnectAttempts = 0
      this.eventSource?.close()
      const source = new EventSource(`/api/sessions/${sessionId}/runs/${runId}/events`)
      let pendingText = ''
      let textTimer = null
      const resetStreamText = () => {
        clearTimeout(textTimer)
        textTimer = null
        pendingText = ''
        this.streamContent = ''
      }
      const flushText = () => {
        textTimer = null
        if (this.eventSource !== source || !pendingText) return
        this.streamContent += pendingText
        pendingText = ''
        textTimer = setTimeout(flushText, STREAM_UPDATE_INTERVAL_MS)
      }
      const showStreamText = (delta) => {
        if (!delta) return
        if (this.activity.phase !== 'streaming') this.setActivity('streaming')
        if (textTimer !== null) pendingText += delta
        else {
          // Show the first chunk immediately, then coalesce updates for the transcript.
          this.streamContent += delta
          textTimer = setTimeout(flushText, STREAM_UPDATE_INTERVAL_MS)
        }
      }
      const workspace = useWorkspaceStore()
      const controlCenter = useControlCenterStore()
      const reconcileFileTabs = async (tool, target, destination) => {
        if (!target || (controlCenter.sessionId && controlCenter.sessionId !== sessionId)) return
        if (tool === 'move_path') {
          if (!destination) return
          const rebound = await controlCenter.rebindFileTargets(target, destination)
          if (workspace.sessionId === sessionId) workspace.rebindFileTabPaths(rebound, target.path, destination.path)
          return
        }
        const affected = controlCenter.fileTabsForTarget(target)
        if (tool === 'delete_path') {
          const dirty = [], clean = []
          for (const { tabId } of affected) {
            if (workspace.fileTabDirty(tabId)) dirty.push(tabId)
            else clean.push(tabId)
          }
          workspace.noteFileTabMutations(dirty)
          const removed = await controlCenter.rebindFileTargets(target, null, clean)
          if (workspace.sessionId === sessionId) removed.forEach((tabId) => workspace.discardFileTab(tabId))
        } else {
          workspace.noteFileTabMutations(affected.filter(tab => tab.fileTarget.revision == null).map(tab => tab.tabId))
        }
      }
      const refreshChangedFiles = async (session) => {
        if (!session || session.activeRun || this.current?.id !== sessionId || this.selectedSessionId !== sessionId) return
        const actions = new Map()
        for (const message of session.messages || []) {
          if (message.role !== 'tool' || message.runId !== runId) continue
          const tool = session.messages.flatMap((item) => item.toolCalls || []).find((item) => item.id === message.toolCallId)
          for (const action of [
            ...toolFileActions(message).filter((action) => action.operation !== 'provide'),
            ...toolOutputAttachments(tool, message.attachments).map((attachment) => managedSessionFileTarget(attachment, sessionId)).filter(Boolean)
          ]) {
            const target = workspace.fileTargetFromAction(action)
            if (target) {
              const key = JSON.stringify([target.scope, target.rootIdentity || target.executionAgentId, target.path])
              actions.delete(key)
              actions.set(key, target)
            }
          }
        }
        for (const target of actions.values()) {
          if (this.current?.id !== sessionId || this.selectedSessionId !== sessionId || this.running) return
          const sameOpenFile = workspace.viewedEntry?.path === target.path
            && workspace.viewedEntry?.revision == null
            && workspace.scope === target.scope
            && (target.scope === 'session' ? workspace.rootIdentity === target.rootIdentity
              : workspace.workspaceContext?.executionAgentId === target.executionAgentId)
          workspace.noteFileTabMutations(controlCenter.fileTabsForTarget(target)
            .filter((tab) => tab.fileTarget.revision == null && (!sameOpenFile || tab.tabId !== workspace.activeFileTabId)).map((tab) => tab.tabId))
          if (sameOpenFile) workspace.noteFileMutation(target.path)
        }
        if (actions.size) void workspace.refreshStorageUsage(sessionId)
      }
      let finished = false
      // Capture before replayed completion events can promote a newer message.
      let recoveryAnchor = this.current?.messages?.findLast((message) => message.role !== 'tool')
      this.eventSource = markRaw(source)
      this.runSessionId = sessionId
      this.runId = runId
      this.runAgentProfileId = run.agentProfileId || null
      this.running = !this.cancelRequested
      if (!run.reconnecting) this.runWarnings = []
      if (run.status) this.setSessionRunStatus(sessionId, run.status)
      this.streamModelName = run.modelName || this.streamModelName
      const resumedPhase = ['waiting_approval', 'waiting_input', 'queued'].includes(run.status)
        ? run.status : 'preparing_context'
      source.onopen = () => {
        if (this.eventSource !== source) return
        // The initial snapshot or terminal event refreshes the child list.
        this.reconnectAttempts = 0
        if (this.activity.phase === 'reconnecting') {
          this.setActivity(resumedPhase, { ...run, startedAt: run.createdAt })
        }
      }
      this.setActivity(run.reconnecting ? 'reconnecting' : resumedPhase, { ...run, startedAt: run.createdAt })
      source.addEventListener('run.started', (event) => {
        if (this.eventSource !== source) return
        const payload = JSON.parse(event.data)
        this.runAgentProfileId = payload.agentProfileId || this.runAgentProfileId
        this.streamModelName = payload.modelName || this.streamModelName
        this.setSessionRunStatus(sessionId, 'running')
        this.setActivity('preparing_context', { ...payload, startedAt: payload.createdAt })
      })
      source.addEventListener('run.snapshot', (event) => {
        if (this.eventSource !== source) return
        const payload = JSON.parse(event.data)
        resetStreamText()
        this.activity.wakeup = null
        this.streamUserMessageId = null
        this.streamReasoning = null
        this.streamContextSummary = null
        this.streamResearchSources = mergeResearchSources([], payload.researchSources)
        this.runWarnings = []
        this.processOutputs = {}
        this.completedToolCallId = null
        // Rebuild the presentation without discarding the current run clock.
        if (payload.events?.length) this.setActivity('idle')
        // Reserve anchored reconciliation before replay handlers queue refreshes.
        const reconciliation = this.refreshSession(sessionId, { ...quiet, recoveryAnchor })
        for (const item of payload.events || []) {
          source.dispatchEvent(new MessageEvent(item.type, { data: JSON.stringify(item) }))
        }
        showStreamText(payload.content)
        void reconciliation.then((session) => {
          if (session && this.eventSource === source) {
            recoveryAnchor = session.messages?.findLast((message) => message.role !== 'tool')
          }
        }).catch(() => {})
        void this.refreshPendingInputs()
        if (useSubagentStore().parentId === sessionId) void useSubagentStore().loadChildren()
      })
      source.addEventListener('run.wakeup', (event) => {
        if (this.eventSource !== source) return
        const payload = JSON.parse(event.data)
        if (payload.runId === runId) this.activity.wakeup = payload.wakeup
      })
      source.addEventListener('run.timing', (event) => {
        if (this.eventSource !== source) return
        this.setRunTiming(JSON.parse(event.data))
      })
      source.addEventListener('run.profile.updated', (event) => {
        if (this.eventSource !== source) return
        const payload = JSON.parse(event.data)
        this.runAgentProfileId = payload.agentProfileId
        this.streamModelName = payload.modelName
        this.streamModelSelection = null
        const selection = { agentProfileId: payload.agentProfileId }
        if (payload.sessionTrustLevel) selection.trustLevel = payload.sessionTrustLevel
        this.updateCachedSession(sessionId, session => ({ ...session, ...selection }))
        if (this.current?.id === sessionId) {
          Object.assign(this.current, selection)
          if (this.current.activeRun?.id === runId) {
            this.current.activeRun.agentProfileId = payload.agentProfileId
            this.current.activeRun.modelName = payload.modelName
          }
        }
      })
      source.addEventListener('run.phase', (event) => {
        if (this.eventSource !== source) return
        const payload = JSON.parse(event.data)
        if (payload.phase === 'waiting_model') {
          this.streamUserMessageId = payload.userMessageId || null
          this.streamModelSelection = payload.modelSelection || null
        }
        this.setActivity(payload.phase, payload)
        if (payload.phase !== 'compacting_context') this.streamContextSummary = null
      })
      source.addEventListener('session.title.updated', (event) => {
        if (this.eventSource !== source) return
        const { sessionId, title, titleGenerationStatus = 'completed' } = JSON.parse(event.data)
        const current = this.current?.id === sessionId ? this.current : this.findCachedSession(sessionId)
        if (current?.titleGenerationStatus === 'skipped') return
        if (titleGenerationStatus === 'running' && current?.titleGenerationStatus === 'completed') return
        if (this.current?.id === sessionId) Object.assign(this.current, { title, titleGenerationStatus })
        this.updateCachedSession(sessionId, (session) => ({ ...session, title, titleGenerationStatus }))
      })
      source.addEventListener('agent.identity.updated', (event) => {
        if (this.eventSource !== source) return
        useAgentIdentityStore().assignIdentity(JSON.parse(event.data).identity)
      })
      source.addEventListener('subagent.updated', () => {
        if (this.eventSource !== source || useSubagentStore().parentId !== sessionId) return
        void useSubagentStore().loadChildren()
      })
      source.addEventListener('message.delta', (event) => {
        if (this.eventSource !== source) return
        showStreamText(JSON.parse(event.data).delta)
      })
      source.addEventListener('reasoning.updated', (event) => {
        if (this.eventSource !== source) return
        const payload = JSON.parse(event.data)
        this.streamReasoning = payload.reasoning
        this.activity = withReasoningLabel(this.activity, payload.activityLabel)
      })
      source.addEventListener('context.summary.updated', (event) => {
        if (this.eventSource !== source) return
        if (this.activity.phase !== 'compacting_context') this.setActivity('compacting_context')
        const summary = JSON.parse(event.data).summary
        this.streamContextSummary = summary && typeof summary.content === 'string'
          ? summary
          : null
      })
      source.addEventListener('run.warning', (event) => {
        if (this.eventSource !== source) return
        const warning = JSON.parse(event.data)
        if (typeof warning.code !== 'string' || this.runWarnings.some((item) => (
          item.code === warning.code && item.modelRequest === warning.modelRequest
        ))) return
        this.runWarnings.push({ code: warning.code, modelRequest: warning.modelRequest })
      })
      source.addEventListener('context.compacted', (event) => {
        if (this.eventSource !== source) return
        const summary = JSON.parse(event.data).summary
        if (summary?.id && this.current?.id === sessionId) {
          this.current.contextSummaries = mergeMessages(
            this.current.contextSummaries,
            [summary]
          )
        }
        this.streamContextSummary = null
        if (this.activity.phase === 'compacting_context') this.setActivity('preparing_context')
        void this.refreshSession(sessionId, quiet).catch(() => {})
      })
      source.addEventListener('process.output', (event) => {
        if (this.eventSource !== source) return
        const payload = JSON.parse(event.data)
        const toolCallId = payload.toolCallId
        if (!toolCallId) return
        const incoming = payload.output && typeof payload.output === 'object'
          ? payload.output
          : payload
        const existing = Object.hasOwn(this.processOutputs, toolCallId) ? this.processOutputs[toolCallId] : null
        const previous = existing || { stdout: '', stderr: '' }
        const next = { ...previous }
        if (typeof incoming.stdout === 'string') next.stdout = incoming.stdout
        if (typeof incoming.stderr === 'string') next.stderr = incoming.stderr
        const stream = incoming.stream || incoming.event
        const content = incoming.content ?? incoming.data
        if (['stdout', 'stderr'].includes(stream)) {
          if (typeof incoming.delta === 'string') next[stream] = (next[stream] || '') + incoming.delta
          else if (typeof content === 'string') next[stream] = content
        }
        if (typeof incoming.truncated === 'boolean') next.truncated = incoming.truncated
        if (typeof incoming.outputTruncated === 'boolean') next.truncated = incoming.outputTruncated
        if (toolCallId === '__proto__') this.processOutputs = { ...this.processOutputs, [toolCallId]: next }
        else if (!existing || Object.keys(next).some(key => next[key] !== previous[key])) {
          this.processOutputs[toolCallId] = next
        }
      })
      const promoteStreamedMessage = (message) => {
        if (message && this.current?.id === sessionId) {
          if (!this.current.messages) this.current.messages = []
          const messages = this.current.messages
          this.streamModelName = message.modelName || this.streamModelName
          const promoted = {
            ...message,
            content: message.content,
            reasoning: message.reasoning,
            modelName: this.streamModelName
          }
          const index = messages.findIndex((item) => item.id === message.id)
          if (index === -1) this.current.messages = mergeMessages(messages, [promoted])
          else messages[index] = { ...messages[index], ...promoted }
        }
        resetStreamText()
        this.streamReasoning = null
        this.streamContextSummary = null
      }
      source.addEventListener('message.updated', (event) => {
        if (this.eventSource !== source || this.current?.id !== sessionId) return
        void this.refreshMessage(sessionId, JSON.parse(event.data).messageId).catch(() => {})
      })
      source.addEventListener('message.completed', (event) => {
        if (this.eventSource !== source) return
        const payload = JSON.parse(event.data)
        promoteStreamedMessage(payload.message)
        if (payload.workspaceChanged) {
          void this.refreshSession(sessionId, quiet).catch(() => {})
          return
        }
        this.runWarnings = []
        const tool = payload.message?.toolCalls?.[0]
        this.setActivity(tool ? 'processing_tool' : 'finalizing', tool ? {
          tool: tool.name,
          toolCallId: tool.id,
          toolDisplay: tool.toolDisplay
        } : { activityLabel: payload.activityLabel })
        void this.refreshMessage(sessionId, payload.message?.id).catch(() => {})
      })
      source.addEventListener('message.interrupted', (event) => {
        if (this.eventSource !== source) return
        promoteStreamedMessage(JSON.parse(event.data).message)
        this.runWarnings = []
      })
      source.addEventListener('message.continued', () => {
        if (this.eventSource !== source) return
        resetStreamText()
        this.streamReasoning = null
        this.streamContextSummary = null
        this.runWarnings = []
      })
      source.addEventListener('tool.completed', (event) => {
        if (this.eventSource !== source) return
        const payload = JSON.parse(event.data)
        this.streamResearchSources = mergeResearchSources(
          this.streamResearchSources,
          payload.metadata?.sources
        )
        this.completedToolCallId = payload.toolCallId || null
        if (payload.tool === 'end_turn' && !payload.metadata?.errorCode && payload.messageId
          && payload.toolCallId && payload.createdAt && this.current?.id === sessionId) {
          const messages = this.current.messages || []
          // Keep the notice in place if run.completed arrives before the message fetch.
          if (!messages.some((message) => message.id === payload.messageId)) {
            this.current.messages = mergeMessages(messages, [{
              id: payload.messageId, role: 'tool', runId, toolCallId: payload.toolCallId,
              content: payload.output, createdAt: payload.createdAt
            }])
          }
        }
        if (payload.tool === 'm365_file_save' && !payload.metadata?.errorCode) useOneDriveStore().noteChange()
        const refresh = this.refreshMessage(sessionId, payload.messageId)
        const resolved = payload.metadata?.filesTarget
        // Relative tool arguments need not refer to the current session's own files.
        if (resolved && !payload.metadata.errorCode && FILESYSTEM_MUTATION_TOOLS.has(payload.tool)
          && this.current?.id === sessionId) {
          const target = resolvedFileTarget(resolved, resolved.path, sessionId)
          const sourceTarget = payload.tool === 'move_path' ? resolvedFileTarget(resolved, resolved.sourcePath, sessionId) : target
          void reconcileFileTabs(payload.tool, sourceTarget, target).catch(() => {})
          if (target?.scope === 'session') void workspace.refreshStorageUsage(sessionId)
        }
        void refresh?.then(async (session) => {
          if (resolved || !session || this.current?.id !== sessionId) return
          const result = session.messages?.find((message) => (
            payload.messageId ? message.id === payload.messageId
              : message.role === 'tool' && message.toolCallId === payload.toolCallId
          ))
          const workspace = useWorkspaceStore()
          const attachmentAction = result?.attachments
            ?.map((attachment) => managedSessionFileTarget(attachment, sessionId))
            .find(Boolean)
          const toolCall = session.messages
            ?.filter((message) => !message.runId || message.runId === runId)
            ?.flatMap((message) => message.toolCalls || [])
            .find((item) => item.id === payload.toolCallId)
          const argumentsValue = toolCall?.arguments || {}
          const sourceRoot = argumentsValue.source_root || argumentsValue.root
          const managedRootMutation = FILESYSTEM_MUTATION_TOOLS.has(payload.tool) && [
            argumentsValue.root,
            argumentsValue.source_root,
            argumentsValue.destination_root
          ].some((root) => ['files', 'session'].includes(root))
          if (
            !payload.metadata?.errorCode
            && (managedRootMutation || attachmentAction?.root === 'session')
          ) void workspace.refreshStorageUsage(sessionId)
          const sourcePath = argumentsValue.source_path || argumentsValue.path
          if (
            !payload.metadata?.errorCode
            && sourcePath
            && ['delete_path', 'move_path'].includes(payload.tool)
          ) {
            const sourceTarget = controlCenterFileTarget(sourceRoot, sourcePath, session)
            const destination = payload.tool === 'move_path'
              ? controlCenterFileTarget(argumentsValue.destination_root, argumentsValue.destination_path, session) : null
            await reconcileFileTabs(payload.tool, sourceTarget, destination)
          }
          const sourceMatchesOpenFile = ['delete_path', 'move_path'].includes(payload.tool)
            && workspace.viewedEntry?.path
            && (workspace.viewedEntry.path === sourcePath
              || workspace.viewedEntry.path.startsWith(`${sourcePath}/`))
            && (!['files', 'session'].includes(sourceRoot) || workspace.rootIdentity === sessionId)
            && ((sourceRoot === 'files' && workspace.scope === 'session')
              || (sourceRoot === 'computer' && workspace.scope === 'filesystem'
                && workspace.workspaceContext?.executionAgentId === session.preferredExecutionAgentId))
          if (sourceMatchesOpenFile) workspace.noteFileMutation(workspace.viewedEntry.path)
        }).catch(() => {})
        if (FILESYSTEM_MUTATION_TOOLS.has(payload.tool) && !payload.metadata?.errorCode) {
          const workspace = useWorkspaceStore()
          if (
            workspace.sessionId === sessionId
            && (workspace.scope !== 'session' || workspace.rootIdentity === sessionId)
          ) void workspace.refresh()
        }
      })
      source.addEventListener('todo.updated', (event) => {
        if (this.eventSource !== source || this.current?.id !== sessionId) return
        this.current.todos = JSON.parse(event.data).todos
      })
      source.addEventListener('approval.created', (event) => {
        if (this.eventSource !== source) return
        const payload = JSON.parse(event.data)
        const approval = payload.approval
        if (approval.payload?.subagentSessionId) {
          useApprovalStore().add(approval)
          return
        }
        this.setActivity('waiting_approval', {
          tool: approval.details?.tool,
          toolCallId: approval.details?.toolCallId,
          activityLabel: payload.activityLabel
        })
        this.setSessionRunStatus(sessionId, 'waiting_approval')
        useApprovalStore().add(approval)
      })
      for (const name of ['approval.resolved', 'approval.expired']) {
        source.addEventListener(name, (event) => {
          if (this.eventSource !== source) return
          const payload = JSON.parse(event.data)
          const approvals = useApprovalStore()
          approvals.remove(payload.approvalId)
          if (!payload.subagentSessionId) {
            this.setActivity('processing_tool', { tool: this.activity.tool, toolCallId: this.activity.toolCallId })
            this.setSessionRunStatus(sessionId, 'running')
          }
          void approvals.fetchPending(quiet).catch(() => {})
        })
      }
      source.addEventListener('question.created', (event) => {
        if (this.eventSource !== source) return
        const payload = JSON.parse(event.data)
        const question = payload.question
        if (question.payload?.subagentSessionId) {
          useQuestionStore().add(question)
          return
        }
        this.setActivity('waiting_input', {
          tool: 'question',
          toolCallId: question.toolCallId,
          activityLabel: payload.activityLabel
        })
        this.setSessionRunStatus(sessionId, 'waiting_input')
        useQuestionStore().add(question)
      })
      for (const name of ['question.answered', 'question.rejected', 'question.expired']) {
        source.addEventListener(name, (event) => {
          if (this.eventSource !== source) return
          if (!JSON.parse(event.data).subagentSessionId) {
            this.setActivity('processing_tool', { tool: 'question', toolCallId: this.activity.toolCallId })
            this.setSessionRunStatus(sessionId, 'running')
          }
          void useQuestionStore().fetchPending(quiet).catch(() => {})
        })
      }
      for (const name of ['session.executionAgentChanged', 'session.browserTabAdded']) {
        source.addEventListener(name, () => {
          if (this.eventSource !== source) return
          void this.refreshSession(sessionId, quiet).catch(() => {})
        })
      }
      const finish = () => {
        if (this.eventSource !== source) return
        const current = this.current?.id === sessionId ? this.current : null
        const titleGenerationActive = ACTIVE_TITLE_GENERATION_STATUSES.has(
          current?.titleGenerationStatus
        )
        finished = true
        clearTimeout(this.reconnectTimer)
        this.reconnectTimer = null
        this.reconnectAttempts = 0
        source.close()
        this.eventSource = null
        this.runSessionId = null
        this.runId = null
        this.runAgentProfileId = null
        this.running = false
        this.stopping = false
        this.cancelRequested = false
        resetStreamText()
        this.streamResearchSources = []
        this.streamReasoning = null
        this.streamContextSummary = null
        this.runWarnings = []
        this.streamModelName = null
        this.clearActivity()
        this.setSessionRunStatus(sessionId, null)
        if (useSubagentStore().parentId === sessionId) void useSubagentStore().loadChildren()
        if (!this.historyActionPending) {
          void this.refreshSession(sessionId, quiet)
            .then(refreshChangedFiles)
            .catch(() => {})
            .finally(() => {
              this.cancelQueueDrain()
              this.scheduleQueueDrain(0)
            })
          void this.syncSessionSummaries([sessionId], quiet).catch(() => {})
        } else {
          this.scheduleQueueDrain(0)
        }
        void this.refreshPendingInputs()
        void useAgentIdentityStore().fetchIdentity(quiet).catch(() => {})
        if (titleGenerationActive) void this.refreshGeneratedTitle(sessionId)
      }
      for (const name of ['run.failed', 'run.completed', 'run.cancelled']) {
        source.addEventListener(name, finish)
      }
      source.onerror = async () => {
        if (this.eventSource !== source) return
        source.close()
        this.eventSource = null
        resetStreamText()
        this.streamResearchSources = []
        this.streamReasoning = null
        this.streamContextSummary = null
        this.activity.wakeup = null
        if (finished) return
        this.running = !this.cancelRequested
        if (!this.cancelRequested) this.setActivity('reconnecting')
        this.reconnectAttempts += 1
        if (useSubagentStore().parentId === sessionId) void useSubagentStore().loadChildren()
        void this.refreshPendingInputs()

        const stopDisconnectedRun = (terminal = false) => {
          if (this.runId !== runId) return
          clearTimeout(this.reconnectTimer)
          this.reconnectTimer = null
          this.runSessionId = null
          this.runId = null
          this.runAgentProfileId = null
          this.running = false
          this.stopping = false
          this.cancelRequested = false
          this.streamModelName = null
          this.clearActivity()
          this.setSessionRunStatus(sessionId, null)
          void this.refreshSession(sessionId, quiet).then((session) => {
            if (terminal) return refreshChangedFiles(session)
          }).catch(() => {})
          void this.syncSessionSummaries([sessionId], quiet).catch(() => {})
          void this.refreshPendingInputs()
        }
        const scheduleReconnect = (runState = {}) => {
          if (this.reconnectAttempts > 3) {
            notifyError({ code: 'stream.connectionLost' })
            stopDisconnectedRun()
            return
          }
          this.reconnectTimer = setTimeout(() => {
            if (this.selectedSessionId !== sessionId || this.runId !== runId) return
            this.watchRun(sessionId, runId, { ...runState, reconnecting: true })
          }, this.reconnectAttempts * 1000)
        }

        try {
          const { data } = await api.get(`/sessions/${sessionId}/runs/${runId}`, quiet)
          if (this.selectedSessionId !== sessionId || this.runId !== runId) return
          if (['queued', 'running', 'waiting_approval', 'waiting_input'].includes(data.status)) {
            scheduleReconnect(data)
          } else {
            stopDisconnectedRun(true)
          }
        } catch {
          scheduleReconnect({ createdAt: this.activity.startedAt })
        }
      }
    }
}
