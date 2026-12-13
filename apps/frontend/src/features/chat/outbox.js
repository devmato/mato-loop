import { markRaw, toRaw } from 'vue'
import { api } from 'src/boot/axios'
import { controlCenterRequestState, useControlCenterStore } from 'src/stores/control-center'
import { useWorkspaceStore } from 'src/stores/workspace'
import { useOneDriveStore } from 'src/stores/onedrive'
import { buildAttachmentFormData, releaseAttachmentDrafts } from 'src/features/chat/attachments'
import { newSessionQueueKey, queueKeyForEntry, sanitizedSessionOptions, sessionCreatePayload, sessionScopeKey, sortSessions } from 'src/features/chat/state'
import { apiErrorMessage, errorDescriptor, isApiConnectionFailure } from 'src/utils/api-errors'
import { compareChatOutboxEntries, deleteChatOutboxEntry, deleteChatOutboxEntries, pauseChatOutboxEntries, saveChatOutboxEntry, saveChatOutboxEntries } from 'src/features/chat/outbox-storage'
import { notifyError, withProgressNotice, withRemovalNotice } from 'src/utils/notifications'
import { randomUuid } from 'src/utils/random-id'
import { notifyWorktreeFallback, OUTBOX_RETRY_MS } from 'src/features/chat/model'
import { equalJson, reuseList } from 'src/utils/api-snapshot'

const queueRefreshScopes = new WeakMap()
const directSubmissions = new WeakMap()

function directRequests(store) {
  return directSubmissions.get(store.$state) || new Map()
}

function queueRefreshScope(store) {
  const state = store.$state
  let scope = queueRefreshScopes.get(state)
  if (!scope || scope.loadVersion !== store.outboxLoadVersion) {
    scope = { loadVersion: store.outboxLoadVersion, sessions: new Map(), checking: new Set(), settling: new Map() }
    queueRefreshScopes.set(state, scope)
  }
  return scope
}

function invalidateQueueSession(store, sessionId) {
  queueRefreshScope(store).sessions.set(sessionId, { fullVersion: store.serverQueueVersion })
}

async function findOutboxSubmission(entry) {
  try {
    if (entry.continuationRunId) {
      const { data } = await api.get(`/sessions/${entry.sessionId}/messages/${entry.id}`, { suppressErrorToast: true })
      return { sessionId: entry.sessionId, messageId: data.id }
    }
    const { data } = await api.get(`/sessions/message-submissions/${entry.id}`, { suppressErrorToast: true })
    return data
  } catch (error) {
    if (error?.response?.status === 404 && errorDescriptor(error)?.code === 'session.messageNotFound') return null
    throw error
  }
}

export const outboxActions = {
    async send(content, { preserveDraft = false, interrupt = false, activeFile, canSubmit } = {}) {
      const blocked = () => this.loading || this.sessionVerifying || this.cachedTranscript || this.current?.archived
        || this.current?.readOnly || this.historyActionPending || this.queueUndoId
        || queueRefreshScope(this).settling.has(this.activeQueueKey)
      if (blocked() || this.outboxSaving || (canSubmit && !canSubmit())) return null
      const sessionId = this.current?.id
      const oneDrive = useOneDriveStore()
      if (oneDrive.hasDirtyDraft(sessionId)) {
        const selected = oneDrive.activeFileSnapshot(sessionId)
        if (!selected?.dirty || (activeFile !== undefined && (
          activeFile?.root !== 'onedrive'
          || activeFile.integration_id !== selected.integration_id
          || activeFile.item_id !== selected.item_id
        ))) {
          notifyError({}, 'Öffne den OneDrive-Entwurf oder speichere ihn, bevor du eine Nachricht sendest.')
          return null
        }
        activeFile = selected
      }
      const ownerUserId = this.draftOwnerUserId
      const version = this.outboxLoadVersion
      const key = this.activeQueueKey
      const draft = this.drafts.newSession
      const stillTargeted = () => this.draftOwnerUserId === ownerUserId && this.outboxLoadVersion === version
        && this.current?.id === sessionId && this.activeQueueKey === key
        && (sessionId || this.drafts.newSession === draft) && (!canSubmit || canSubmit()) && !blocked()
      this.outboxSaving = true
      let entry
      let delivery
      try {
        while (this.sessionSettingsPromise) await this.sessionSettingsPromise
        if (!stillTargeted()) return null
        if (!this.current && this.draftPreviewRequests[sessionScopeKey(this.sessionsProjectId)]) {
          await this.waitForDraftDefaults()
        }
        if (!stillTargeted() || this.sessionSettingsPending) return null
        if (/^\/fork(?:\s|$)/iu.test(String(content || '').trim())) {
          if (String(content).trim().toLowerCase() !== '/fork' || (!preserveDraft && this.activeAttachmentDraft.length)) {
            notifyError({}, '/fork wird ohne Argumente oder neue Anhänge ausgeführt.')
            return null
          }
          return await this.forkSession()
        }
        // Wait only until local recovery can rule out an earlier same-session entry.
        if (!this.outboxLoaded && this.outboxLoadPromise) await this.outboxLoadPromise
        if (!stillTargeted() || this.sessionSettingsPending) return null
        const interruptRun = interrupt && this.running && Boolean(sessionId)
          && (!this.runSessionId || this.runSessionId === this.current.id)
        const immediate = this.outboxLoaded && !interruptRun && !this.stopping && !this.running && !this.runId
          && !this.activeQueuedMessages.length && !this.messageQueueActive
          && (preserveDraft || !this.activeAttachmentDraft.length) && !/^\s*\//u.test(String(content || ''))
        entry = await this.queueMessage(content, {
          preserveDraft, interrupt: interruptRun, activeFile,
          ...(immediate ? { submit: (entry, saved) => { delivery = this.submitDirectOutboxEntry(key, entry, saved) } } : {})
        })
      } finally {
        if (this.draftOwnerUserId === ownerUserId && this.outboxLoadVersion === version) this.outboxSaving = false
      }
      return delivery || (entry ? this.drainOutbox() : null)
    },
    async queueMessage(content, { preserveDraft = false, interrupt = false, activeFile, submit } = {}) {
      const ownerUserId = this.draftOwnerUserId
      const loadVersion = this.outboxLoadVersion
      if (!ownerUserId) return null
      const text = String(content || '').trim()
      const attachments = preserveDraft ? [] : [...this.activeAttachmentDraft]
      if (!text && !attachments.length) return null
      const sessionId = this.current?.id || null
      const draft = this.drafts.newSession
      const entry = {
        id: randomUuid(),
        ownerUserId,
        sessionId,
        projectId: this.current?.projectId || this.sessionsProjectId || null,
        content: text,
        attachments: attachments.map((attachment) => ({
          id: attachment.id,
          file: attachment.file,
          name: attachment.file.name || 'datei',
          kind: attachment.kind,
          mimeType: attachment.mimeType,
          voiceMessage: attachment.voiceMessage === true
        })),
        options: sessionId ? null : JSON.parse(JSON.stringify(
          sanitizedSessionOptions(this.drafts.newSession.options)
        )),
        agentProfileId: sessionId ? this.activeAgentProfileId || null : null,
        ...(this.current?.workspaceMode === 'worktree' && this.current.codingWorkspace?.path
          ? { expectedWorktreePath: this.current.codingWorkspace.path } : {}),
        controlCenter: sessionId ? null : controlCenterRequestState(useControlCenterStore()),
        activeFile: activeFile === undefined ? useOneDriveStore().activeFileSnapshot(sessionId) || useWorkspaceStore().activeFileSnapshot(
          this.activeContext?.preferredExecutionAgentId
        ) : activeFile,
        queuedAt: new Date(this.activeQueuedMessages.reduce(
          (latest, item) => Math.max(latest, Date.parse(item.queuedAt) + 1), Date.now()
        )).toISOString(),
        ...(interrupt ? { interrupt: true } : {}),
        ...(interrupt && this.runId && this.runSessionId === sessionId
          ? { continuationRunId: this.runId } : {}),
        paused: false
      }
      const key = queueKeyForEntry(entry)
      const insert = () => {
        const queue = this.queuedMessages[key] ||= []
        queue.push(entry)
        queue.sort(compareChatOutboxEntries)
        if (!queue[0].paused) delete this.queuedSendPausedSessions[key]
        return queue.find(item => item.id === entry.id)
      }
      this.pendingOutboxEntry = submit ? null : { ...entry, preserveDraft }
      const save = markRaw(saveChatOutboxEntry(toRaw(entry)))
      this.pendingOutboxSave = save
      if (submit) submit(insert(), save)
      try {
        await save
      } catch {
        if (!submit) notifyError({}, 'Die Nachricht konnte nicht auf diesem Gerät vorgemerkt werden.')
        return null
      } finally {
        if (this.pendingOutboxEntry?.id === entry.id) this.pendingOutboxEntry = null
        if (this.pendingOutboxSave === save) this.pendingOutboxSave = null
      }
      if (ownerUserId !== this.draftOwnerUserId || loadVersion !== this.outboxLoadVersion) {
        await deleteChatOutboxEntry(entry.id).catch(() => {})
        return null
      }
      if (!submit) insert()
      if (sessionId && entry.agentProfileId) this.drafts.sessionAgentProfiles[sessionId] = entry.agentProfileId
      if (!preserveDraft && (sessionId || this.drafts.newSessions[sessionScopeKey(entry.projectId)] === draft)) {
        this.clearAttachmentDraft(sessionId, entry.projectId)
        if (sessionId) delete this.drafts.sessionMessages[sessionId]
        else draft.message = ''
      }
      if (!preserveDraft || (sessionId && entry.agentProfileId)) this.persistDrafts()
      return entry
    },
    async removeQueuedMessage(id, key = this.activeQueueKey, { undoEntry, localOnly = false, stillOwned = () => true } = {}) {
      if (id === this.queueSendingEntryId || directRequests(this).has(key)) return null
      const queue = this.queuedMessages[key] || []
      const entry = queue.find((item) => item.id === id) || undoEntry
      if (!entry) return null
      const paused = entry.paused
      const checkServer = entry.serverQueued || (entry.deliveryUnconfirmed && !localOnly)
      const ids = [...new Set([id, ...queue.filter((item) => item.afterRunId === id).map((item) => item.id)])]
      // Keep the local copy, but prevent a reload from retrying it during removal.
      entry.paused = true
      try {
        if (checkServer) {
          await pauseChatOutboxEntries([id])
          if (!stillOwned()) return null
          await api.delete(`/sessions/${entry.sessionId}/queue/${entry.id}`, { suppressErrorToast: true })
          if (stillOwned()) invalidateQueueSession(this, entry.sessionId)
        }
        if (!stillOwned()) return null
        // Server removal can resolve to a sent message that still needs confirmation.
        // Only announce queue removal once that fallback is no longer possible.
        if (undoEntry) {
          await withRemovalNotice(() => deleteChatOutboxEntries(ids), {
            pending: 'Nachricht wird aus der Warteschlange entfernt …'
          })
        } else await deleteChatOutboxEntries(ids)
      } catch (error) {
        if (!stillOwned()) return null
        entry.paused = Boolean(entry.deliveryUnconfirmed || paused)
        if (entry.paused && this.queuedMessages[key]?.[0]?.id === id) this.queuedSendPausedSessions[key] = true
        if (undoEntry) throw error
        notifyError(error)
        return null
      }
      if (!stillOwned()) return null
      entry.paused = paused
      this.queuedMessages[key] = (this.queuedMessages[key] || queue).filter((item) => item.id !== id && item.afterRunId !== id)
      const remaining = this.queuedMessages[key]
      releaseAttachmentDrafts(entry.attachments)
      if (!remaining.length) {
        delete this.queuedMessages[key]
        delete this.queuedSendPausedSessions[key]
      } else if (remaining[0].paused) {
        this.queuedSendPausedSessions[key] = true
      } else {
        delete this.queuedSendPausedSessions[key]
        this.scheduleQueueDrain(0)
      }
      return entry
    },
    async restoreQueuedMessage(id, key = this.activeQueueKey, { confirmDraftUndo, confirmSentUndo } = {}) {
      const owner = this.draftOwnerUserId
      const version = this.outboxLoadVersion
      const stillOwned = () => owner === this.draftOwnerUserId && version === this.outboxLoadVersion
      const settling = queueRefreshScope(this).settling.get(key)
      if (settling) await settling.catch(() => {})
      if (!stillOwned() || this.queueUndoId || this.historyActionPending) return null
      const direct = directRequests(this).get(key)
      const sending = direct?.id === id ? direct.request : id === this.queueSendingEntryId ? this.queueDrainPromise : null
      const saving = id === this.pendingOutboxEntry?.id ? this.pendingOutboxSave : null
      let entry = this.queuedMessages[key]?.find((item) => item.id === id)
      if (!entry && !saving) return null
      this.queueUndoId = id
      try {
        if (saving) {
          await saving.catch(() => {})
          if (!stillOwned()) return null
          entry = this.queuedMessages[key]?.find((item) => item.id === id)
        }
        // An aborted HTTP request may already have committed on the server.
        if (sending) {
          await withProgressNotice(() => sending, 'Versand wird geprüft, bevor die Nachricht rückgängig gemacht wird …')
        }
        if (!entry || !stillOwned()) return null
        const sessionId = entry.sessionId || null
        const restoreSent = async (messageId, sentSessionId = sessionId) => {
          if (!stillOwned()) return null
          const session = this.current?.id === sentSessionId && this.current.messages.some((message) => message.id === messageId)
            ? this.current : await this.fetchSession(sentSessionId)
          const message = session.messages.find((item) => item.id === messageId)
            || (await api.get(`/sessions/${sentSessionId}/messages/${messageId}`, { suppressErrorToast: true })).data
          if (!stillOwned()) return null
          if (confirmSentUndo && !await confirmSentUndo(session)) return null
          if (!stillOwned()) return null
          const files = entry.attachments.length === (message.attachments || []).length
            && entry.attachments.every((item) => item.file instanceof Blob)
            ? entry.attachments.map((item) => item.file) : undefined
          const history = session.messages.includes(message) ? session : { ...session, messages: [message] }
          const result = await this.undoUserMessage(message, { session: history, files, outboxId: id }).catch(() => null)
          if (result && stillOwned()) {
            invalidateQueueSession(this, sentSessionId)
            await deleteChatOutboxEntry(id)
            if (!stillOwned()) return null
            const entryKey = queueKeyForEntry(entry)
            const queue = this.queuedMessages[entryKey]?.filter((item) => item.id !== id)
            if (queue?.length) this.queuedMessages[entryKey] = queue
            else delete this.queuedMessages[entryKey]
            if (!sessionId && !this.current && this.activeQueueKey === key) {
              this.createdSessionResult = { created: true, sessionId: sentSessionId, projectId: session.projectId }
            }
            void this.refreshServerQueue().catch(() => {})
          }
          return result
        }
        if (entry.sentMessageId) return await restoreSent(entry.sentMessageId)
        let localOnly = false
        if (entry.deliveryUnconfirmed && (!sessionId || entry.continuationRunId)) {
          const submission = await findOutboxSubmission(entry)
          if (submission) return await restoreSent(submission.messageId, submission.sessionId)
          localOnly = true
        }
        if (confirmDraftUndo && !await confirmDraftUndo()) return null
        if (!stillOwned()) return null
        let attachments = entry.attachments
        try {
          if (entry.serverQueued) {
            attachments = await Promise.all(attachments.map(async (attachment, index) => {
              if (attachment.file instanceof Blob) return attachment
              const { data } = await api.get(`/sessions/${sessionId}/queue/${id}/attachments/${index}`, {
                responseType: 'blob', suppressErrorToast: true
              })
              return { ...attachment, file: markRaw(new File([data], attachment.name, { type: attachment.mimeType })) }
            }))
          }
          if (!stillOwned()) return null
          this.removingQueuedId = id
          try {
            const removed = await this.removeQueuedMessage(id, sessionId || key, { undoEntry: entry, localOnly, stillOwned })
            if (!removed) return null
          } finally {
            if (this.removingQueuedId === id) this.removingQueuedId = null
          }
        } catch (error) {
          const descriptor = errorDescriptor(error)
          if (descriptor?.code !== 'session.runAlreadyActive' || !descriptor.params?.messageId) throw error
          return await restoreSent(descriptor.params.messageId)
        }
        if (!stillOwned()) return null
        if (sessionId) this.drafts.sessionMessages[sessionId] = entry.content
        else {
          const draft = this.drafts.newSessions[sessionScopeKey(entry.projectId)]
          if (draft) draft.message = entry.content
        }
        if (sessionId && entry.agentProfileId) {
          this.profileSelectionVersions[sessionId] = (this.profileSelectionVersions[sessionId] || 0) + 1
          this.drafts.sessionAgentProfiles[sessionId] = entry.agentProfileId
        }
        this.replaceAttachmentFiles(attachments.map((attachment) => attachment.file), sessionId, attachments, entry.projectId)
        this.persistDrafts()
        return entry
      } catch (error) {
        if (stillOwned()) {
          if (entry?.deliveryUnconfirmed && isApiConnectionFailure(error)) {
            notifyError({}, 'Der Server antwortet nicht. Deine Nachricht bleibt im Postausgang gespeichert.')
          } else notifyError(error)
        }
        return null
      } finally {
        if (this.queueUndoId === id) {
          this.queueUndoId = null
          this.scheduleQueueDrain(0)
        }
      }
    },
    async clearQueuedMessages(key = this.activeQueueKey) {
      const entries = this.queuedMessages[key] || []
      if (!entries.length) return
      for (const entry of [...entries]) {
        if (entry.serverQueued && !await this.removeQueuedMessage(entry.id, key)) return
      }
      await deleteChatOutboxEntries(entries.filter((entry) => !entry.serverQueued).map((entry) => entry.id))
      releaseAttachmentDrafts(entries.flatMap((entry) => entry.attachments))
      delete this.queuedMessages[key]
      delete this.queuedSendPausedSessions[key]
    },
    async resumeQueuedSend(key = this.activeQueueKey) {
      if (!key || this.queueUndoId || queueRefreshScope(this).settling.has(key)) return
      const entry = this.queuedMessages[key]?.[0]
      if (entry?.paused) {
        if (entry.serverQueued) {
          await api.patch(`/sessions/${entry.sessionId}/queue/${entry.id}`, { paused: false })
          invalidateQueueSession(this, entry.sessionId)
          await this.refreshServerQueue()
          return
        }
        entry.paused = false
        try {
          await saveChatOutboxEntry(toRaw(entry))
        } catch {
          entry.paused = true
          notifyError({}, 'Der Versand konnte nicht wieder aufgenommen werden.')
          return
        }
      }
      delete this.queuedSendPausedSessions[key]
      this.scheduleQueueDrain(0)
    },
    cancelQueueDrain() {
      if (this.queueDrainTimer !== null) clearTimeout(this.queueDrainTimer)
      this.queueDrainTimer = null
    },
    scheduleQueueDrain(delay = OUTBOX_RETRY_MS) {
      if (this.queueDrainTimer !== null) return
      this.queueDrainTimer = setTimeout(() => {
        this.queueDrainTimer = null
        void this.drainOutbox()
      }, delay)
    },
    async drainOutbox() {
      if (!this.outboxLoaded) return null
      if (this.queueDrainPromise) return this.queueDrainPromise
      const request = this.drainNextOutboxEntry()
      this.queueDrainPromise = markRaw(request)
      try {
        return await request
      } finally {
        if (this.queueDrainPromise === request) this.queueDrainPromise = null
        if (
          Object.entries(this.queuedMessages).some(([key, queue]) => {
            if (directRequests(this).has(key)) return false
            const entry = queue.find((item) => !item.serverQueued)
            return entry && !entry.paused && (entry.sessionId || key === this.activeQueueKey)
          })
        ) this.scheduleQueueDrain(this.historyActionPending || this.queueUndoId || this.sessionSettingsPending || this.stopping ? OUTBOX_RETRY_MS : 0)
      }
    },
    async drainNextOutboxEntry() {
      this.cancelQueueDrain()
      if (this.historyActionPending || this.queueUndoId || this.sessionSettingsPending || this.stopping) return null
      const entry = Object.entries(this.queuedMessages)
        .filter(([key]) => !directRequests(this).has(key) && (key === this.activeQueueKey || !key.startsWith('new:')))
        .map(([, queue]) => queue.find((item) => !item.serverQueued)).filter((item) => item && !item.paused)
        .sort(compareChatOutboxEntries)[0]
      if (!entry) return null
      return this.submitOutboxEntry(entry)
    },
    async submitDirectOutboxEntry(key, entry, saved) {
      let requests = directSubmissions.get(this.$state)
      if (!requests) directSubmissions.set(this.$state, requests = new Map())
      const request = this.submitOutboxEntry(entry, { saved })
      requests.set(key, { id: entry.id, request })
      try {
        return await request
      } finally {
        if (requests.get(key)?.request === request) requests.delete(key)
        if (this.queuedMessages[key]?.some(item => !item.serverQueued && !item.paused)) this.scheduleQueueDrain()
      }
    },
    async refreshServerQueue(sessionIds = null) {
      const owner = this.draftOwnerUserId, version = this.outboxLoadVersion
      if (!owner) return
      const requested = sessionIds && [...new Set(sessionIds)]
      if (requested?.length === 0) return
      if (!requested) this.serverQueueVersion += 1
      const fullVersion = this.serverQueueVersion
      const scope = queueRefreshScope(this)
      const token = { fullVersion }
      requested?.forEach(id => scope.sessions.set(id, token))
      const isCurrent = () => owner === this.draftOwnerUserId && version === this.outboxLoadVersion
        && (requested || fullVersion === this.serverQueueVersion)
      // A full snapshot leaves sessions claimed by a later fetch or mutation alone.
      const applies = key => requested ? scope.sessions.get(key) === token
        : (scope.sessions.get(key)?.fullVersion ?? -1) < fullVersion
      const incoming = new Map()
      for (let offset = 0; offset < (requested?.length || 1); offset += 100) {
        const params = new URLSearchParams()
        requested?.slice(offset, offset + 100).forEach(id => params.append('sessionIds', id))
        const { data } = await api.get('/sessions/message-queue', {
          suppressErrorToast: true, ...(requested ? { params } : {})
        })
        if (!isCurrent()) return
        for (const entry of data.items || []) {
          if (!incoming.has(entry.sessionId)) incoming.set(entry.sessionId, [])
          incoming.get(entry.sessionId).push(entry)
        }
      }
      const currentId = this.current?.id
      if (currentId && applies(currentId) && this.queuedMessages[currentId]?.some(entry => (
        entry.serverQueued && !incoming.get(currentId)?.some(item => item.id === entry.id)
      ))) {
        await this.refreshSession(currentId)
      }
      if (!isCurrent()) return
      const keys = () => requested || new Set([...Object.keys(this.queuedMessages), ...incoming.keys()])
      const accepted = []
      for (const key of keys()) {
        if (!applies(key)) continue
        const ids = new Set((incoming.get(key) || []).map(entry => entry.id))
        for (const entry of this.queuedMessages[key] || []) {
          if (!entry.serverQueued && ids.has(entry.id) && directRequests(this).get(key)?.id !== entry.id) accepted.push(entry.id)
        }
      }
      if (accepted.length) await deleteChatOutboxEntries(accepted)
      if (!isCurrent()) return
      if (!requested) {
        // Only a successfully reconciled full snapshot supersedes older targeted reads.
        for (const [key, claim] of scope.sessions) {
          if (claim.fullVersion < fullVersion) scope.sessions.delete(key)
        }
      }
      let reattachedCurrent = false
      for (const key of keys()) {
        if (!applies(key)) continue
        const previous = this.queuedMessages[key] || []
        const byId = new Map(previous.map(entry => [entry.id, entry]))
        const server = (incoming.get(key) || []).map(entry => {
          const old = byId.get(entry.id)
          const next = { ...entry, attachments: entry.attachments.map((attachment, index) => ({ ...attachment,
            ...(old?.attachments[index]?.file ? { file: old.attachments[index].file } : {}) })) }
          if (entry.paused && entry.errorCode && entry.errorCode !== old?.errorCode) {
            if (key !== this.activeQueueKey) {
              const detail = apiErrorMessage({ code: entry.errorCode }, 'Die Nachricht konnte nicht gesendet werden.')
              notifyError({}, `Versand in einer anderen Session: ${detail}`)
            } else if (entry.errorCode === 'git.worktreeReattached') {
              notifyError({ code: entry.errorCode })
              reattachedCurrent = true
            }
          }
          return equalJson(old, next) ? old : next
        })
        const serverIds = new Set(server.map(entry => entry.id))
        const next = reuseList(previous, [...previous.filter(entry => !entry.serverQueued && !serverIds.has(entry.id)),
          ...server].sort(compareChatOutboxEntries))
        if (next !== previous) {
          if (next.length) this.queuedMessages[key] = next
          else delete this.queuedMessages[key]
        }
        if (next[0]?.paused) this.queuedSendPausedSessions[key] = true
        else delete this.queuedSendPausedSessions[key]
      }
      if (reattachedCurrent && currentId === this.current?.id) {
        await this.refreshSession(currentId, { suppressErrorToast: true }).catch(() => {})
      }
    },
    async reconcileUnconfirmedOutbox({ refreshQueue = false } = {}) {
      if (!this.outboxLoaded || !this.draftOwnerUserId) return
      const scope = queueRefreshScope(this)
      const eligible = (key, entry) => queueRefreshScope(this) === scope
        && entry.paused && entry.deliveryUnconfirmed && !entry.serverQueued
        && this.queueUndoId !== entry.id && this.queueSendingEntryId !== entry.id && !directRequests(this).has(key)
        && this.queuedMessages[key]?.includes(entry) && !scope.settling.has(key)
      const entries = () => Object.entries(this.queuedMessages).flatMap(([key, queue]) => (
        queue.filter(entry => eligible(key, entry) && !scope.checking.has(entry.id)).map(entry => [key, entry])
      ))
      if (refreshQueue && entries().length) await this.refreshServerQueue()
      for (const [key, entry] of entries()) {
        if (!eligible(key, entry) || scope.checking.has(entry.id)) continue
        scope.checking.add(entry.id)
        try {
          const submission = await findOutboxSubmission(entry)
          if (!submission?.messageId || !submission.sessionId || !eligible(key, entry)) continue
          const { sessionId } = submission
          if (entry.sessionId && entry.sessionId !== sessionId) continue
          if (this.selectedSessionId === sessionId) await this.refreshSession(sessionId, { suppressErrorToast: true })
          if (!eligible(key, entry) || (!entry.sessionId && this.outboxSaving)) continue

          // A recovered first message owns the same follow-ups as a successful send.
          const moved = entry.sessionId ? [] : this.queuedMessages[key].filter(item => item !== entry)
          const canOpen = !entry.sessionId && !this.current && this.activeQueueKey === key
          const loadVersion = this.sessionLoadVersion
          invalidateQueueSession(this, sessionId)
          const settling = saveChatOutboxEntries(moved.map(item => ({ ...toRaw(item), sessionId })), { removeId: entry.id })
          scope.settling.set(key, settling)
          try {
            await settling
            if (queueRefreshScope(this) !== scope) continue
            const remaining = this.queuedMessages[key]?.filter(item => item !== entry && !moved.includes(item)) || []
            if (remaining.length) this.queuedMessages[key] = remaining
            else delete this.queuedMessages[key]
            if (!remaining[0]?.paused) delete this.queuedSendPausedSessions[key]
            if (moved.length) {
              for (const item of moved) item.sessionId = sessionId
              const queue = this.queuedMessages[sessionId] = [...(this.queuedMessages[sessionId] || []), ...moved].sort(compareChatOutboxEntries)
              if (queue[0]?.paused) this.queuedSendPausedSessions[sessionId] = true
            }
            releaseAttachmentDrafts(entry.attachments)
            this.scheduleQueueDrain(0)
            if (canOpen && !this.current && this.sessionLoadVersion === loadVersion && this.activeQueueKey === key
              && !this.activeDraft && !this.activeAttachmentDraft.length && !this.getAudioDictation(null, entry.projectId)) {
              this.createdSessionResult = { created: true, sessionId, projectId: entry.projectId }
            }
            if (!entry.sessionId) void this.refreshSessions(null, entry.projectId).catch(() => {})
          } finally {
            scope.settling.delete(key)
          }
        } catch { /* Leave the local copy paused if verification or cleanup fails. */ } finally {
          scope.checking.delete(entry.id)
        }
      }
    },
    async submitOutboxEntry(entry, { saved = Promise.resolve() } = {}) {
      const owner = this.draftOwnerUserId, version = this.outboxLoadVersion
      const stillOwned = () => owner === this.draftOwnerUserId && version === this.outboxLoadVersion
      this.queueSendingEntryId = entry.id
      try {
        let result
        if (entry.sentMessageId) {
          result = { created: false, sessionId: entry.sessionId }
        } else if (!entry.sessionId) {
          result = await this.startSession(entry.content, entry.attachments, {
            options: entry.options,
            projectId: entry.projectId,
            controlCenter: entry.controlCenter,
            activeFile: entry.activeFile,
            runId: entry.id,
            suppressErrorToast: true
          })
          if (stillOwned() && result?.created && this.selectedSessionId === result.sessionId) this.createdSessionResult = result
        } else if (entry.continuationRunId) {
          const payload = {
            content: entry.content,
            message_id: entry.id,
            ...(entry.agentProfileId ? { agent_profile_id: entry.agentProfileId } : {}),
            ...(entry.activeFile ? { active_file: entry.activeFile } : {})
          }
          const url = `/sessions/${entry.sessionId}/runs/${entry.continuationRunId}/messages`
          const { data } = await (entry.attachments.length
            ? api.post(`${url}/with-attachments`, buildAttachmentFormData(payload, entry.attachments), { suppressErrorToast: true })
            : api.post(url, payload, { suppressErrorToast: true }))
          if (!stillOwned()) return null
          entry.sentMessageId = data.message.id
          data.message.renderId = entry.id
          this.updateCachedSession(entry.sessionId, (session) => ({ ...session, lastUserMessageAt: data.message.createdAt }))
          if (this.current?.id === entry.sessionId && this.selectedSessionId === entry.sessionId) {
            this.current.lastUserMessageAt = data.message.createdAt
            if (!this.current.messages.some((message) => message.id === data.message.id)) {
              const later = this.current.messages.findIndex((message) => (
                message.role === 'assistant' && message.runId === entry.continuationRunId
                && message.createdAt && data.message.createdAt && message.createdAt > data.message.createdAt
              ))
              if (later < 0) this.current.messages.push(data.message)
              else this.current.messages.splice(later, 0, data.message)
            }
          } else {
            void this.refreshSessions(null, entry.projectId).catch(() => {})
          }
          result = { created: false, sessionId: entry.sessionId }
        } else {
          const payload = {
            content: entry.content,
            run_id: entry.id,
            enqueue: true,
            ...(entry.expectedWorktreePath ? { expected_worktree_path: entry.expectedWorktreePath } : {}),
            ...(entry.afterRunId ? { after_run_id: entry.afterRunId } : {}),
            ...(entry.agentProfileId ? { agent_profile_id: entry.agentProfileId } : {}),
            ...(entry.activeFile ? { active_file: entry.activeFile } : {})
          }
          const config = { suppressErrorToast: true }
          const { data } = await (entry.attachments.length
            ? api.post(
                `/sessions/${entry.sessionId}/messages/with-attachments`,
                buildAttachmentFormData(payload, entry.attachments),
                config
              )
            : api.post(`/sessions/${entry.sessionId}/messages`, payload, config))
          if (!stillOwned()) return null
          if (data?.message?.id) {
            const message = { ...data.message, requestId: data.message.requestId || entry.id, renderId: entry.id }
            entry.sentMessageId = message.id
            const updateActivity = session => {
              if (!message.createdAt) return session
              const latest = previous => Date.parse(previous) > Date.parse(message.createdAt) ? previous : message.createdAt
              return { ...session, lastUserMessageAt: latest(session.lastUserMessageAt), lastMessageAt: latest(session.lastMessageAt) }
            }
            this.updateCachedSession(entry.sessionId, updateActivity)
            if (this.current?.id === entry.sessionId && this.selectedSessionId === entry.sessionId) {
              Object.assign(this.current, updateActivity(this.current))
              if (!this.current.messages.some(item => item.id === message.id)) {
                const later = this.current.messages.findIndex(item => item.createdAt && message.createdAt && item.createdAt > message.createdAt)
                if (later < 0) this.current.messages.push(message)
                else this.current.messages.splice(later, 0, message)
                if (Number.isInteger(this.current.userRequestCount)) this.current.userRequestCount += 1
              }
              this.updateSessionSummary(this.current)
              if (data.runId && !this.runId) this.watchRun(entry.sessionId, data.runId, { ...data, status: 'queued' })
            }
            result = { created: false, sessionId: entry.sessionId }
          } else {
            entry.serverQueued = true
            invalidateQueueSession(this, entry.sessionId)
            await saved.catch(() => {})
            await deleteChatOutboxEntry(entry.id)
            if (stillOwned()) await this.refreshServerQueue([entry.sessionId])
            return { created: false, sessionId: entry.sessionId }
          }
        }
        await saved.catch(() => {})
        if (!stillOwned()) return null
        const key = queueKeyForEntry(entry)
        await deleteChatOutboxEntry(entry.id)
        if (!stillOwned()) return null
        const queue = this.queuedMessages[key] || []
        this.queuedMessages[key] = queue.filter((item) => item.id !== entry.id)
        if (!this.queuedMessages[key].length) delete this.queuedMessages[key]
        if (this.queuedMessages[key]?.[0]?.paused) this.queuedSendPausedSessions[key] = true
        else delete this.queuedSendPausedSessions[key]
        releaseAttachmentDrafts(entry.attachments)
        return result
      } catch (error) {
        await saved.catch(() => {})
        if (!stillOwned()) return null
        const key = queueKeyForEntry(entry)
        if (entry.serverQueued) return { created: false, sessionId: entry.sessionId }
        const stillQueued = this.queuedMessages[key]?.some((item) => item.id === entry.id)
        if (!stillQueued) return null
        if (entry.continuationRunId && errorDescriptor(error)?.code === 'session.runInactive') {
          delete entry.continuationRunId
          try {
            await saveChatOutboxEntry(toRaw(entry))
          } catch {
            notifyError({}, 'Die vorgemerkte Nachricht konnte nicht gespeichert werden.')
          }
          this.scheduleQueueDrain(0)
        } else if (errorDescriptor(error)?.code === 'session.runAlreadyActive') {
          this.scheduleQueueDrain()
        } else {
          entry.paused = true
          if (!error?.response || error.response.status >= 500) entry.deliveryUnconfirmed = true
          entry.deliveryError = entry.deliveryUnconfirmed ? null : apiErrorMessage(error, entry.sessionId
            ? 'Die Nachricht konnte nicht gesendet werden.' : 'Die Session konnte nicht erstellt werden.')
          try {
            await saveChatOutboxEntry(toRaw(entry))
          } catch {
            notifyError({}, 'Der Pausenstatus konnte nicht gespeichert werden.')
          }
          this.queuedSendPausedSessions[key] = true
          if (errorDescriptor(error)?.code === 'git.worktreeReattached') {
            notifyError(error)
            await this.refreshSession(entry.sessionId, { suppressErrorToast: true }).catch(() => {})
          } else if (key !== this.activeQueueKey) {
            const detail = entry.deliveryError || 'Der Versand konnte nicht bestätigt werden.'
            notifyError({}, `Versand in einer anderen Session: ${detail}`)
          }
        }
        return null
      } finally {
        if (this.queueSendingEntryId === entry.id) this.queueSendingEntryId = null
      }
    },
    async stop() {
      if (!this.running || this.stopping) return
      this.cancelRequested = true
      this.running = false
      this.stopping = false
      void this.cancelActiveRun()
    },
    async cancelActiveRun() {
      if (!this.cancelRequested || !this.runSessionId || !this.runId) return
      const sessionId = this.runSessionId
      const runId = this.runId
      try {
        const url = `/sessions/${sessionId}/runs/${runId}/cancel`
        await api.post(url)
      } catch {
        if (this.runSessionId === sessionId && this.runId === runId) {
          this.cancelRequested = false
          this.stopping = false
          this.running = true
        }
      }
    },
    async startSession(
      content,
      attachments = [],
      {
        options: requestedOptions = null,
        projectId: requestedProjectId,
        controlCenter: requestedControlCenter = null,
        activeFile: requestedActiveFile,
        runId = null,
        suppressErrorToast = false
      } = {}
    ) {
      const sessionLoadVersion = this.sessionLoadVersion
      const selectedSessionId = this.selectedSessionId
      const owner = this.draftOwnerUserId
      const projectId = requestedProjectId === undefined ? this.sessionsProjectId : requestedProjectId
      this.running = !this.cancelRequested
      this.streamContent = ''
      this.streamResearchSources = []
      this.streamReasoning = null
      this.streamContextSummary = null
      this.streamModelName = null
      this.processOutputs = {}
      this.completedToolCallId = null
      this.setActivity('submitting', { startedAt: new Date().toISOString() })
      const options = sanitizedSessionOptions(requestedOptions || this.drafts.newSession.options)
      try {
        const activeFile = requestedActiveFile === undefined
          ? useOneDriveStore().activeFileSnapshot(this.current?.id || null) || useWorkspaceStore().activeFileSnapshot(
              this.activeContext?.preferredExecutionAgentId
            )
          : requestedActiveFile
        const payload = {
          content,
          ...(runId ? { run_id: runId } : {}),
          ...sessionCreatePayload(
            options, projectId,
            requestedControlCenter || controlCenterRequestState(useControlCenterStore())
          ),
          ...(activeFile ? { active_file: activeFile } : {})
        }
        const config = suppressErrorToast ? [{ suppressErrorToast: true }] : []
        const { data } = attachments.length
          ? await api.post('/sessions/with-attachments', buildAttachmentFormData(payload, attachments), ...config)
          : await api.post('/sessions', payload, ...config)
        if (owner !== this.draftOwnerUserId) return null
        notifyWorktreeFallback(data)
        const userMessage = data.message || { id: `local-${Date.now()}`, role: 'user', content }
        if (runId) userMessage.renderId = runId
        const queuedEntry = this.queuedMessages[newSessionQueueKey(projectId)]?.find((entry) => entry.id === runId)
        if (queuedEntry) queuedEntry.sentMessageId = userMessage.id
        const session = {
          ...data.session,
          userRequestCount: Number.isInteger(data.session.userRequestCount)
            ? Math.max(data.session.userRequestCount, 1)
            : 1,
          messages: [userMessage]
        }
        const stillSelected = this.sessionLoadVersion === sessionLoadVersion
          && this.selectedSessionId === selectedSessionId
          && !this.current
        if (stillSelected) {
          const controlCenter = useControlCenterStore()
          this.current = session
          this.selectedSessionId = session.id
          this.watchRun(session.id, data.runId, {
            status: 'queued',
            modelName: data.modelName,
            agentProfileId: data.agentProfileId,
            activeDurationMs: data.activeDurationMs,
            activeDurationRunning: data.activeDurationRunning,
            activeTimingRevision: data.activeTimingRevision
          })
          // Binding is synchronous; saving any newer tab layout need not block the chat.
          void controlCenter.attachCreatedSession(session.id, session.controlCenter).then(state => {
            if (state && this.current?.id === session.id && this.sessionLoadVersion === sessionLoadVersion) {
              this.current.controlCenter = state
            }
          }).catch(() => { /* The store restores the confirmed layout on failure. */ })
        }
        const list = this.ensureSessionList(data.session.projectId)
        const insertSession = () => {
          if (owner !== this.draftOwnerUserId || list.items.some(item => item.id === session.id)) return
          list.version += 1
          list.items = sortSessions([
            { ...data.session, lastUserMessageAt: data.session.lastUserMessageAt || userMessage.createdAt,
              activeRunStatus: session.activeRunStatus },
            ...list.items
          ])
        }
        if (list.loadRequest) void list.loadRequest.then(insertSession, insertSession)
        else insertSession()
        const recordings = this.getAudioDictation(null, projectId)
        if (recordings) this.setAudioDictation(recordings, session.id)
        const composerProfileId = stillSelected
          ? this.drafts.newSession.options.agentProfileId || options.agentProfileId
          : options.agentProfileId
        if (composerProfileId) this.drafts.sessionAgentProfiles[session.id] = composerProfileId
        this.resetNewDraft(projectId)
        if (queuedEntry) {
          const key = newSessionQueueKey(projectId)
          const queue = this.queuedMessages[key]
          for (const entry of queue) {
            entry.sessionId = session.id
            if (entry.id !== runId) await saveChatOutboxEntry(toRaw(entry))
          }
          this.queuedMessages[session.id] = [...(this.queuedMessages[session.id] || []), ...queue].sort(compareChatOutboxEntries)
          delete this.queuedMessages[key]
        }
        if (stillSelected && this.selectedSessionId === session.id) void this.cancelActiveRun()
        return { created: stillSelected && this.selectedSessionId === session.id, sessionId: session.id }
      } catch (error) {
        if (
          this.sessionLoadVersion === sessionLoadVersion
          && this.selectedSessionId === selectedSessionId
        ) {
          this.running = false
          this.stopping = false
          this.cancelRequested = false
          this.clearActivity()
        }
        throw error
      }
    },
}
