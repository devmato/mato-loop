import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import { api } from 'src/boot/axios'
import { emptyActivity } from 'src/features/chat/state'
import { mergeMessages } from 'src/features/chat/model'
import { mergeAgentActivity, withReasoningLabel } from 'src/features/chat/agent-activity'
import { useApprovalStore } from 'src/stores/approvals'
import { useQuestionStore } from 'src/stores/questions'
import { mergeResearchSources } from 'src/features/chat/research-sources'
import { parseToolResult } from 'src/features/chat/tool-display'

const ACTIVE = new Set(['queued', 'running', 'waiting_approval', 'waiting_input'])

export const isActiveSubagent = (child) => ACTIVE.has(child.run?.status)

export function subagentStatus(run) {
  return ({
    queued: 'Wartet', running: 'Arbeitet', waiting_approval: 'Freigabe erforderlich',
    waiting_input: 'Antwort erforderlich', completed: 'Abgeschlossen',
    failed: 'Fehlgeschlagen', cancelled: 'Abgebrochen'
  })[run?.status] || 'Noch nicht gestartet'
}

export const useSubagentStore = defineStore('subagents', () => {
  const parentId = ref(null)
  const children = ref([])
  const childrenLoading = ref(false)
  const childrenError = ref(null)
  const current = ref(null)
  const run = ref(null)
  const loading = ref(false)
  const error = ref(null)
  const olderLoading = ref(false)
  const olderLoadFailed = ref(false)
  const streamContent = ref('')
  const streamUserMessageId = ref(null)
  const streamResearchSources = ref([])
  const streamReasoning = ref(null)
  const streamContextSummary = ref(null)
  const processOutputs = ref({})
  const completedToolCallId = ref(null)
  const warnings = ref([])
  const activity = ref(emptyActivity())
  const reconnecting = ref(false)
  const running = computed(() => ACTIVE.has(run.value?.status))
  let listVersion = 0
  let listRequest = null
  let listController = null
  let listDirty = false
  let selectedId = null
  let selectionVersion = 0
  let controller = null
  let source = null
  let reconnectTimer = null
  let reconnectAttempts = 0
  let refreshRequest = null
  let refreshDirty = false
  let messageRevision = 0
  let resetHistory = false

  async function loadChildren(id = parentId.value) {
    if (id !== parentId.value) {
      listVersion += 1
      listController?.abort()
      parentId.value = id
      children.value = []
      childrenError.value = null
      listRequest = null
      close()
    }
    if (!id) {
      childrenLoading.value = false
      return
    }
    if (listRequest) {
      listDirty = true
      return listRequest
    }
    const version = listVersion
    listController = new AbortController()
    childrenLoading.value = true
    const request = (async () => {
      do {
        listDirty = false
        try {
          const { data } = await api.get(`/sessions/${id}/children`, { suppressErrorToast: true, signal: listController.signal })
          if (version !== listVersion) return
          if (listDirty) continue
          children.value = Array.isArray(data) ? data : []
          childrenError.value = null
          const selected = children.value.find((child) => child.id === selectedId)
          if (selected?.run?.id && selected.run.id !== run.value?.id) {
            setRun(selected.run)
            await refresh(id)
            if (version !== listVersion) return
          }
          if (selected) connect(id)
        } catch (failure) {
          if (version === listVersion) childrenError.value = failure
          return
        }
      } while (listDirty && version === listVersion)
    })()
    listRequest = request
    try { await request } finally {
      if (listRequest === request) {
        listRequest = null
        listController = null
        childrenLoading.value = false
      }
    }
  }

  function close() {
    selectionVersion += 1
    selectedId = null
    source?.close()
    source = null
    controller?.abort()
    controller = null
    clearTimeout(reconnectTimer)
    reconnectTimer = null
    reconnectAttempts = 0
    refreshRequest = null
    refreshDirty = false
    resetHistory = false
    current.value = null
    run.value = null
    loading.value = false
    olderLoading.value = false
    olderLoadFailed.value = false
    error.value = null
    reconnecting.value = false
    clearStream()
    processOutputs.value = {}
    completedToolCallId.value = null
    activity.value = emptyActivity()
  }

  function clearStream({ preserveResearch = false } = {}) {
    streamContent.value = ''
    if (!preserveResearch) {
      streamUserMessageId.value = null
      streamResearchSources.value = []
    }
    streamReasoning.value = null
    streamContextSummary.value = null
    warnings.value = []
  }

  function setRun(next) {
    if (run.value?.id && next?.id !== run.value.id) {
      source?.close()
      source = null
      clearTimeout(reconnectTimer)
      reconnectTimer = null
      reconnectAttempts = 0
      clearStream()
      processOutputs.value = {}
      completedToolCallId.value = null
      activity.value = emptyActivity()
    }
    run.value = next
  }

  async function open(parent, id) {
    close()
    if (!parent || !id) return
    selectedId = id
    controller = new AbortController()
    loading.value = true
    const version = selectionVersion
    await refresh(parent)
    if (version !== selectionVersion) return
    loading.value = false
    if (current.value) connect(parent)
  }

  async function refresh(parent = parentId.value) {
    if (!selectedId) return
    if (refreshRequest) {
      refreshDirty = true
      return refreshRequest
    }
    const id = selectedId
    const version = selectionVersion
    const signal = controller.signal
    const request = (async () => {
      do {
        refreshDirty = false
        const revision = messageRevision
        try {
          const { data } = await api.get(`/sessions/${id}`, {
            signal, params: { historyPreview: !current.value || resetHistory }, suppressErrorToast: true
          })
          if (version !== selectionVersion) return
          if (data.id !== id || data.parentSessionId !== parent || data.readOnly !== true) {
            error.value = { code: 'session.notFound' }
            return
          }
          const knownRun = data.activeRun || run.value || children.value.find((child) => child.id === id)?.run
          const runData = knownRun?.id
            ? (await api.get(`/sessions/${id}/runs/${knownRun.id}`, { signal, suppressErrorToast: true })).data
            : null
          if (version !== selectionVersion) return
          if (revision !== messageRevision) {
            refreshDirty = true
            continue
          }
          const previous = resetHistory ? null : current.value
          current.value = {
            ...data,
            messages: mergeMessages(previous?.messages, data.messages),
            contextSummaries: mergeMessages(previous?.contextSummaries, data.contextSummaries),
            nextMessageCursor: previous ? previous.nextMessageCursor : data.nextMessageCursor
          }
          setRun(runData)
          for (const message of current.value.messages) {
            if (message.role === 'tool' && message.runId === run.value?.id && processOutputs.value[message.toolCallId]
              && typeof parseToolResult(message.content).stdout === 'string') {
              delete processOutputs.value[message.toolCallId]
            }
          }
          if (resetHistory) olderLoadFailed.value = false
          resetHistory = false
          error.value = null
          if (!source) activity.value = mergeAgentActivity(emptyActivity(), {
            ...runData,
            phase: runData?.status || 'idle'
          })
        } catch (failure) {
          if (version === selectionVersion && !signal.aborted) error.value = failure
          return
        }
      } while (refreshDirty && version === selectionVersion)
    })()
    refreshRequest = request
    try { await request } finally {
      if (refreshRequest === request) refreshRequest = null
    }
  }

  async function loadOlderMessages(id = selectedId, pageSize = 20) {
    const cursor = current.value?.nextMessageCursor
    if (id !== selectedId || !cursor || loading.value || olderLoading.value || reconnecting.value) return false
    const version = selectionVersion
    olderLoading.value = true
    olderLoadFailed.value = false
    try {
      const { data } = await api.get(`/sessions/${id}/messages`, {
        params: { cursor, pageSize }, signal: controller.signal, suppressErrorToast: true
      })
      if (version !== selectionVersion || resetHistory || current.value?.nextMessageCursor !== cursor) return false
      if (data.nextCursor === cursor) {
        olderLoadFailed.value = true
        return false
      }
      current.value.messages = mergeMessages(data.items, current.value.messages)
      current.value.contextSummaries = mergeMessages(data.contextSummaries, current.value.contextSummaries)
      current.value.nextMessageCursor = data.nextCursor || null
      return true
    } catch {
      if (version === selectionVersion && !resetHistory && current.value?.nextMessageCursor === cursor) olderLoadFailed.value = true
      return false
    } finally {
      if (version === selectionVersion) olderLoading.value = false
    }
  }

  function connect(parent) {
    if (!running.value || source || !selectedId) return
    const version = selectionVersion
    const connection = new EventSource(`/api/sessions/${selectedId}/runs/${run.value.id}/events`)
    source = connection
    // A broker snapshot replaces live state; durable messages are merged by ID.
    clearStream()
    const seenIds = new Set()
    const on = (name, handler) => connection.addEventListener(name, (event) => {
      if (source !== connection || version !== selectionVersion) return
      if (event.lastEventId && seenIds.has(event.lastEventId)) return
      if (event.lastEventId) seenIds.add(event.lastEventId)
      try { handler(JSON.parse(event.data)) } catch {
        connection.onerror()
      }
    })
    connection.onopen = () => {
      if (source === connection) reconnecting.value = false
    }
    on('run.started', (payload) => {
      messageRevision += 1
      run.value = { ...run.value, ...payload, status: 'running' }
      activity.value = mergeAgentActivity(activity.value, { ...payload, phase: 'preparing_context' })
    })
    on('run.snapshot', (payload) => {
      messageRevision += 1
      clearStream()
      streamResearchSources.value = mergeResearchSources([], payload.researchSources)
      processOutputs.value = {}
      completedToolCallId.value = null
      // Rebuild the presentation without discarding the current run clock.
      if (payload.events?.length) activity.value = mergeAgentActivity(activity.value, { phase: 'idle' })
      for (const item of payload.events || []) {
        connection.dispatchEvent(new MessageEvent(item.type, { data: JSON.stringify(item) }))
      }
      if (payload.content) connection.dispatchEvent(new MessageEvent('message.delta', {
        data: JSON.stringify({ delta: payload.content })
      }))
      void refresh(parent)
      void useApprovalStore().fetchPending().catch(() => {})
      void useQuestionStore().fetchPending().catch(() => {})
    })
    on('run.phase', (payload) => {
      if (payload.phase === 'waiting_model') streamUserMessageId.value = payload.userMessageId || null
      activity.value = mergeAgentActivity(activity.value, payload)
      if (payload.phase !== 'compacting_context') streamContextSummary.value = null
    })
    on('run.timing', (payload) => { activity.value = mergeAgentActivity(activity.value, { ...payload, phase: null }) })
    on('message.delta', (payload) => {
      if (typeof payload.delta === 'string') streamContent.value += payload.delta
      if (activity.value.phase !== 'streaming') activity.value = mergeAgentActivity(activity.value, { phase: 'streaming' })
    })
    on('reasoning.updated', (payload) => {
      streamReasoning.value = payload.reasoning
      activity.value = withReasoningLabel(activity.value, payload.activityLabel)
    })
    on('context.summary.updated', (payload) => {
      activity.value = mergeAgentActivity(activity.value, { phase: 'compacting_context' })
      streamContextSummary.value = payload.summary
    })
    on('message.continued', () => { clearStream({ preserveResearch: true }) })
    on('run.warning', (payload) => {
      if (!warnings.value.some((item) => item.code === payload.code && item.modelRequest === payload.modelRequest)) {
        warnings.value.push(payload)
      }
    })
    on('process.output', (payload) => {
      if (!payload.toolCallId) return
      const incoming = payload.output || payload
      const output = { ...processOutputs.value[payload.toolCallId] }
      for (const key of ['stdout', 'stderr']) {
        if (typeof incoming[key] === 'string') output[key] = incoming[key]
      }
      const stream = incoming.stream || incoming.event
      const content = incoming.content ?? incoming.data
      if (['stdout', 'stderr'].includes(stream)) {
        if (typeof incoming.delta === 'string') output[stream] = (output[stream] || '') + incoming.delta
        else if (typeof content === 'string') output[stream] = content
      }
      output.truncated = incoming.truncated ?? incoming.outputTruncated ?? output.truncated
      processOutputs.value[payload.toolCallId] = output
    })
    for (const name of ['message.completed', 'message.interrupted']) on(name, (payload) => {
      if (payload.message?.id && current.value) {
        current.value.messages = mergeMessages(current.value.messages, [payload.message])
        messageRevision += 1
      }
      clearStream({ preserveResearch: true })
      if (name === 'message.completed') {
        const tool = payload.message?.toolCalls?.[0]
        activity.value = mergeAgentActivity(activity.value, tool ? {
          phase: 'processing_tool',
          tool: tool.name,
          toolCallId: tool.id,
          toolDisplay: tool.toolDisplay
        } : { phase: 'finalizing', activityLabel: payload.activityLabel })
      }
      void refresh(parent)
    })
    for (const name of ['message.updated', 'tool.completed', 'context.compacted', 'session.title.updated']) {
      on(name, (payload) => {
        if (name === 'tool.completed') {
          streamResearchSources.value = mergeResearchSources(
            streamResearchSources.value,
            payload.metadata?.sources
          )
          completedToolCallId.value = payload.toolCallId || null
        }
        if (name === 'context.compacted') {
          streamContextSummary.value = null
          if (activity.value.phase === 'compacting_context') {
            activity.value = mergeAgentActivity(activity.value, { phase: 'preparing_context' })
          }
        }
        messageRevision += 1
        void refresh(parent)
      })
    }
    for (const [name, status] of [['approval.created', 'waiting_approval'], ['question.created', 'waiting_input']]) {
      on(name, (payload) => {
        if (name === 'approval.created') useApprovalStore().add(payload.approval)
        messageRevision += 1
        run.value.status = status
        activity.value.phase = status
      })
    }
    for (const name of ['approval.resolved', 'approval.expired', 'question.answered', 'question.rejected', 'question.expired']) {
      on(name, (payload) => {
        if (name.startsWith('approval.')) {
          useApprovalStore().remove(payload.approvalId)
          void useApprovalStore().fetchPending().catch(() => {})
        }
        void refresh(parent)
      })
    }
    for (const status of ['completed', 'failed', 'cancelled']) on(`run.${status}`, () => {
      connection.close()
      source = null
      run.value.status = status
      clearStream()
      messageRevision += 1
      void refresh(parent)
      void loadChildren(parent)
    })
    connection.onerror = () => {
      if (source !== connection || version !== selectionVersion) return
      connection.close()
      source = null
      clearStream()
      processOutputs.value = {}
      completedToolCallId.value = null
      // A disconnect can span more than one page. Restart pagination from the
      // canonical head instead of retaining a cursor that skips the missing gap.
      resetHistory = true
      messageRevision += 1
      reconnecting.value = true
      const recover = async () => {
        if (version !== selectionVersion) return
        reconnectAttempts += 1
        await refresh(parent)
        if (version !== selectionVersion) return
        if (!error.value && !running.value) {
          reconnecting.value = false
          void loadChildren(parent)
        } else if (reconnectAttempts <= 3) {
          reconnectTimer = setTimeout(() => {
            if (version !== selectionVersion) return
            if (error.value) void recover()
            else connect(parent)
          }, reconnectAttempts * 1000)
        } else {
          reconnecting.value = false
          error.value = { code: 'stream.connectionLost' }
        }
      }
      void recover()
    }
  }

  return {
    parentId, children, childrenLoading, childrenError, current, run, running,
    loading, error, olderMessagesLoading: olderLoading, olderMessagesLoadFailed: olderLoadFailed,
    streamContent, streamUserMessageId, streamResearchSources, streamReasoning, streamContextSummary,
    processOutputs, completedToolCallId, warnings, activity, reconnecting, loadChildren, open, close, loadOlderMessages
  }
})
