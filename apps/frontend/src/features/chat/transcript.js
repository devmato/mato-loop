import { runWarningEntries } from 'src/features/chat/agent-activity'
import { toolFileActions, toolFileAttachment, toolOpenFileActions, toolOutputAttachments } from 'src/features/files/attachments'
import { apiErrorMessage } from 'src/utils/api-errors'

// Read reactive text only in the rendered row, not during transcript projection.
export function chatMessageText(message) {
  return message.liveText ? `${message.content || ''}${message.liveText()}` : message.content
}

function hasMessageText(message) {
  return Boolean(message.content || message.liveText)
}

function runFileChanges(actions, git) {
  const changes = actions.filter(action => action.operation !== 'provide')
  if (!git) return changes
  const prefix = `${git.repository.replace(/\/$/u, '')}/`
  const inRepo = action => action.root === 'workspace' && action.executionAgentId === git.executionAgentId
    && action.kind !== 'directory' && action.path.startsWith(prefix)
  const direct = new Map(changes.filter(inRepo).map(action => [action.path, action]))
  return [
    ...changes.filter(action => !inRepo(action)),
    ...git.files.map(file => direct.get(prefix + file.path) || {
      root: 'workspace', executionAgentId: git.executionAgentId, path: prefix + file.path,
      filename: file.path.split('/').at(-1), kind: 'file', gitOnly: true,
      operation: { added: 'create', modified: 'edit', deleted: 'delete' }[file.status]
    })
  ]
}

function isWaitReply(message) {
  return message?.continuationSegment && Boolean(message.content?.trim())
}

function finalAssistantAnswer(section) {
  const isModelResponse = (message) => message.kind !== 'runtime_error'
  if (section.some((message) => message.generationStatus === 'interrupted' && !message.redirected)) {
    return section.findLast((message) => isModelResponse(message) && hasMessageText(message)) || null
  }
  const lastResponse = section.findLast((message) => (
    isModelResponse(message) && (hasMessageText(message) || message.toolCalls.length)
  ))
  return lastResponse && hasMessageText(lastResponse) && (!lastResponse.toolCalls.length || isWaitReply(lastResponse))
    ? lastResponse : null
}

function hasNonTextAssistantOutput(message) {
  return message.kind === 'runtime_error' || message.sourceType === 'automationRun'
    || (message.generationStatus === 'interrupted' && !message.redirected) || message.attachments?.length
    || message.toolCalls.some(({ tool, result }) => result?.preparedReply || result?.attachments?.length
      || toolFileActions(result).length || toolFileAttachment(tool, result))
}

export function retryAvailableForMessage(message, messages = [], running = false) {
  return message?.kind === 'runtime_error'
    && message.retryAvailable === true
    && messages.at(-1)?.id === message.id
    && !running
}

export function withQueuedTranscriptMessages(messages, queuedMessages, sendingId, pendingId) {
  if (!queuedMessages.length) return messages
  const sentIds = new Set(messages.flatMap((message) => [message.id, message.requestId]))
  const pausedEntries = new Map(queuedMessages.filter((entry) => entry.paused)
    .map((entry) => [entry.sentMessageId || entry.id, entry.id]))
  const unconfirmedIds = new Set(queuedMessages.filter((entry) => entry.deliveryUnconfirmed).map((entry) => entry.id))
  return [...messages.map((message) => {
    const unconfirmedId = unconfirmedIds.has(message.id) ? message.id : message.requestId
    if (unconfirmedIds.has(unconfirmedId)) return { ...message, outboxId: unconfirmedId }
    return pausedEntries.has(message.id) ? { ...message, queueRecoveryId: pausedEntries.get(message.id) } : message
  }), ...queuedMessages
    .filter((entry) => !sentIds.has(entry.sentMessageId || entry.id))
    .map((entry) => ({
      id: entry.id,
      outboxId: entry.id,
      role: 'user',
      content: entry.content,
      sourceType: entry.sourceType,
      attachments: entry.attachments,
      ...(entry.deliveryUnconfirmed ? { deliveryUnconfirmed: true } : {}),
      ...(entry.paused && !entry.deliveryUnconfirmed ? {
        serverQueued: entry.serverQueued,
        deliveryError: entry.deliveryError || (entry.errorCode && apiErrorMessage({ code: entry.errorCode },
          entry.serverQueued ? 'Die Nachricht konnte nicht verarbeitet werden.' : 'Die Nachricht konnte nicht gesendet werden.'))
      } : {}),
      deliveryStatus: entry.paused ? 'failed'
        : !entry.serverQueued && (entry.id === sendingId || entry.id === pendingId) ? 'sending' : 'queued'
    }))]
}

export function groupWorkHistoryEntries(entries = [], current = null, includePending = false) {
  const grouped = []
  for (const entry of entries) {
    if (entry.type !== 'tool' || entry.subagents?.length) {
      grouped.push(entry)
      continue
    }
    const previous = grouped.at(-1)
    const completed = includePending || entry.result || entry.completed || entry === current
    if (completed && previous?.type === 'tool' && !previous.subagents?.length
      && (includePending || previous.result || previous.completed) && previous.tool?.name === entry.tool?.name) {
      grouped.splice(-1, 1, {
        key: `tool-group-${previous.key}`,
        type: 'tool-group',
        tool: previous.tool,
        items: [previous, entry],
        ...(entry.active ? { active: true } : {})
      })
      continue
    }
    if (completed && previous?.type === 'tool-group' && previous.tool?.name === entry.tool?.name) {
      previous.items.push(entry)
      previous.active ||= Boolean(entry.active)
      continue
    }
    grouped.push(entry)
  }
  return grouped
}

export function buildChatTranscript(
  messages = [],
  approvals = [],
  {
    running = false,
    runId = null,
    toolExecutionActive = running,
    activeToolCallId = null,
    completedToolCallId = null,
    readProcessOutput = null,
    questions = [],
    contextSummaries = [],
    liveMessage = null
  } = {}
) {
  let lastUserIndex = messages.findLastIndex((message) => message.role === 'user')
  const latestUser = messages[lastUserIndex]
  const continuingLatestUser = running && runId && latestUser?.continuationRunId === runId
  if (liveMessage) {
    if (runId && !liveMessage.runId) liveMessage = { ...liveMessage, runId }
    // The status can follow a direct message immediately. Streamed text still belongs to its source.
    const followDirectMessage = continuingLatestUser && !hasMessageText(liveMessage)
    const originIndex = followDirectMessage ? lastUserIndex
      : liveMessage.userMessageId
        ? messages.findIndex((message) => message.id === liveMessage.userMessageId)
        : messages.findIndex((message) => (!runId || !message.runId || message.runId === runId)
          && message.toolCalls?.some((tool) => tool.id === activeToolCallId))
    const nextUserIndex = originIndex >= 0
      ? messages.findIndex((message, index) => index > originIndex && message.role === 'user') : -1
    if (!liveMessage.userMessageId || originIndex >= 0) {
      const index = nextUserIndex < 0 ? messages.length : nextUserIndex
      messages = [...messages.slice(0, index), liveMessage, ...messages.slice(index)]
      if (index <= lastUserIndex) lastUserIndex += 1
    }
  }
  const results = new Map()
  const carriers = new Map()
  for (const message of messages) {
    if (message.role === 'assistant') {
      for (const tool of message.toolCalls || []) {
        const matches = carriers.get(tool.id) || []
        matches.push(message)
        carriers.set(tool.id, matches)
      }
    }
    if (message.role !== 'tool' || !message.toolCallId) continue
    const carrier = carriers.get(message.toolCallId)?.findLast((candidate) => (
      !candidate.runId || !message.runId || candidate.runId === message.runId
    ))
    if (!carrier) continue
    if (!results.has(carrier)) results.set(carrier, new Map())
    results.get(carrier).set(message.toolCallId, message)
  }

  const approvalsByToolCall = new Map()
  for (const approval of approvals) {
    const toolCallId = approval.details?.toolCallId
    if (toolCallId) approvalsByToolCall.set(`${approval.runId || ''}:${toolCallId}`, approval)
  }

  const questionsByToolCall = new Map(questions.map((question) => [`${question.runId || ''}:${question.toolCallId}`, question]))

  const liveContinuation = continuingLatestUser && liveMessage && messages.lastIndexOf(liveMessage) > lastUserIndex

  const matchedApprovalIds = new Set()
  const matchedQuestionIds = new Set()
  let activeAssigned = false
  let executionBlocked = false
  const transcriptMessages = messages
    .map((message, index) => ({ message, index }))
    .filter(({ message }) => message.role !== 'tool'
      && !['subagent_update', 'shell_job_update'].includes(message.kind))
    .map(({ message, index }) => ({
      ...message,
      content: message.error ? apiErrorMessage(message.error) : message.content,
      _sourceIndex: index,
      toolCalls: (message.toolCalls || []).map((tool, toolIndex) => {
        const currentRound = running && (runId && message.runId ? message.runId === runId : index > lastUserIndex)
        const result = results.get(message)?.get(tool.id) || null
        const toolRunId = message.runId || result?.runId || (currentRound ? runId : null)
        const requestKey = `${toolRunId || ''}:${tool.id}`
        const approval = currentRound ? approvalsByToolCall.get(requestKey) || null : null
        const question = currentRound ? questionsByToolCall.get(requestKey) || null : null
        if (approval) matchedApprovalIds.add(approval.id)
        if (question) matchedQuestionIds.add(question.id)
        const executionPending = currentRound && toolExecutionActive && !result
        const active = executionPending && !approval && !question && (activeToolCallId
          ? tool.id === activeToolCallId
          : !activeAssigned && !executionBlocked)
        if (active) activeAssigned = true
        if (executionPending && !activeToolCallId) executionBlocked = true
        return {
          key: `${message.id || index}:${tool.id || toolIndex}:${toolIndex}`,
          batchId: message.id || index,
          tool,
          ...(toolRunId ? { runId: toolRunId } : {}),
          result,
          approval,
          question,
          current: currentRound,
          active,
          completed: currentRound && tool.id === completedToolCallId,
          ...(readProcessOutput ? { readProcessOutput } : {})
        }
      }),
      workHistory: null
    }))
  const latestUserTime = Date.parse(latestUser?.createdAt || '')
  const summaryMessages = contextSummaries.map((summary) => {
    const summaryTime = Date.parse(summary.createdAt || '')
    return {
      id: `context-summary-${summary.id}`,
      role: 'assistant',
      kind: 'context_summary',
      content: '',
      toolCalls: [],
      reasoning: null,
      createdAt: summary.createdAt,
      coveredThroughMessageId: summary.coveredThroughMessageId,
      contextSummaryEntry: {
        key: `context-summary-${summary.id}`,
        type: 'context-summary',
        text: summary.content,
        warning: summary.isFallback,
        current: running
          && Number.isFinite(summaryTime)
          && Number.isFinite(latestUserTime)
          && summaryTime >= latestUserTime,
        presentation: {
          icon: 'compress',
          title: 'Kontextverdichtung',
          summary: summary.isFallback ? 'Vereinfachte Ersatzfassung' : null,
          duration: null
        }
      },
      _sourceIndex: -1,
      _timelineId: summary.id
    }
  }).sort((left, right) => {
    const leftTime = Date.parse(left.createdAt || '')
    const rightTime = Date.parse(right.createdAt || '')
    return leftTime - rightTime || left.id.localeCompare(right.id)
  })
  for (const summary of summaryMessages) {
    const summaryTime = Date.parse(summary.createdAt || '')
    const index = transcriptMessages.findIndex((message) => {
      // An undated live tail follows every summary already adopted by this turn.
      if (liveMessage && message.id === liveMessage.id && message === transcriptMessages.at(-1)) return true
      const messageTime = Date.parse(message.createdAt || '')
      if (!Number.isFinite(summaryTime) || !Number.isFinite(messageTime)) return false
      const messageId = String(message._timelineId || message.id)
      return summaryTime < messageTime
        || (summaryTime === messageTime && summary._timelineId < messageId)
    })
    if (index < 0) transcriptMessages.push(summary)
    else transcriptMessages.splice(index, 0, summary)
  }

  const groupedMessages = []
  let assistantSection = []
  let sectionRunId = null
  let turnStartedAt = null
  let turnRenderId = null
  let continuedHistoryId = null
  let adaptiveInput = false
  let previousModel = null
  let previousProfileId = null

  // Compare actual responses before folding tool rounds into a single visible turn.
  function timelineEvents(section) {
    const events = []
    for (const step of section) {
      if (step.contextSummaryEntry) {
        events.push({ key: step.id, summary: step.contextSummaryEntry, createdAt: step.createdAt })
        continue
      }
      if (step.origin === 'host' || step.kind === 'runtime_error') continue
      // The initial live name may still be the virtual model, not the selected target.
      if (liveMessage && step.id === liveMessage.id && !step.modelSelection) continue
      const { id, adaptive = adaptiveInput } = step.modelSelection || {}
      const sameModel = id && previousModel?.id ? id === previousModel.id : step.modelName === previousModel?.name
      const modelChanged = step.modelName && (previousModel ? !sameModel || adaptive !== previousModel.adaptive : adaptive)
      const profileChanged = step.agentProfileId && previousProfileId && step.agentProfileId !== previousProfileId
      if (modelChanged || profileChanged) {
        events.push({
          key: `selection-${step.id}`,
          profileId: profileChanged ? step.agentProfileId : null,
          modelName: modelChanged ? step.modelName : null,
          adaptive
        })
      }
      if (step.modelName) previousModel = { id, name: step.modelName, adaptive }
      previousProfileId = step.agentProfileId || previousProfileId
    }
    return events
  }

  function flushAssistantSection(resumed = false) {
    if (!assistantSection.length) return
    const live = assistantSection.find((message) => message.id === liveMessage?.id)
    const liveHistory = live ? liveMessage.workHistory : null
    const currentTurn = !resumed && running && (!runId || !sectionRunId || sectionRunId === runId) && assistantSection.some((message) => (
      message === live || message._sourceIndex > lastUserIndex || (!liveContinuation && (
        message.contextSummaryEntry?.current || message.toolCalls.some((tool) => tool.active || tool.approval || tool.question)
      ))
    ))
    const lastResponse = assistantSection.findLast((message) => hasMessageText(message) || message.toolCalls.length)
    const endTurn = lastResponse?.toolCalls.length === 1 ? lastResponse.toolCalls[0] : null
    const silentEnd = !currentTurn && endTurn?.tool.name === 'end_turn' && !endTurn.result?.error
      && /^\{\s*"ended"\s*:\s*true\s*\}$/u.test(endTurn.result?.content ?? '')
      && !assistantSection.some((message) => message.kind === 'runtime_error' || message.generationStatus === 'interrupted')
    // A silent end adds no reply, but it does not retract the last persisted status message.
    const finalAnswer = silentEnd
      ? assistantSection.findLast((message) => message.content?.trim())
      : finalAssistantAnswer(assistantSection)
    const workEntries = assistantSection.flatMap((message) => [
      ...(message.contextSummaryEntry ? [message.contextSummaryEntry] : []),
      ...(message.reasoning && !(silentEnd && message === lastResponse && !hasMessageText(message))
        ? [{ key: `reasoning-${message.id || message._sourceIndex}`, type: 'reasoning', reasoning: message.reasoning }]
        : []),
      ...runWarningEntries(message.warnings, message.id || message._sourceIndex),
      ...(hasMessageText(message) && message.kind !== 'runtime_error' && message !== finalAnswer
        ? [{
            key: `commentary-${message.id || message._sourceIndex}`,
            type: 'commentary',
            toolCallIds: message.toolCalls.map((item) => item.tool.id),
            message: {
              id: message.id,
              content: message.content,
              ...(message.liveText ? { liveText: message.liveText } : {}),
              research: message.research,
              streaming: message.streaming,
              attachments: message.attachments
            }
          }]
        : []),
      ...message.toolCalls.filter((item) => !silentEnd || item !== endTurn).map((item) => ({ ...item, type: 'tool' }))
    ])
    const historyCarrier = assistantSection.find((message) => message.agentProfileId) || assistantSection[0]
    const carrier = finalAnswer || historyCarrier
    carrier.agentProfileId ||= historyCarrier.agentProfileId
    carrier.preparedReply = workEntries.findLast((entry) => (
      entry.type === 'tool' && entry.result?.preparedReply
    ))?.result.preparedReply || null
    const finalCreatedAt = assistantSection.findLast((message) => message.createdAt)?.createdAt || null
    const activeDurationMs = assistantSection.findLast((message) => (
      Number.isInteger(message.activeDurationMs) && message.activeDurationMs >= 0
    ))?.activeDurationMs ?? null
    if (workEntries.length || (!silentEnd && Number.isInteger(activeDurationMs)) || liveHistory) {
      const observedDurationMs = workEntries.reduce((total, { type, reasoning }) => {
        const duration = type === 'reasoning' ? reasoning.observedDurationMs : null
        return Number.isFinite(duration) ? (total ?? 0) + duration : total
      }, null)
      carrier.workHistory = {
        id: continuedHistoryId || `work-history-${turnRenderId || historyCarrier.id}`,
        entries: workEntries,
        ...(silentEnd ? { silentEnd: true } : {}),
        observedDurationMs,
        activeDurationMs: liveHistory?.activeDurationMs ?? activeDurationMs,
        activeDurationUpdatedAt: liveHistory?.activeDurationUpdatedAt || null,
        startedAt: turnStartedAt,
        completedAt: currentTurn ? null : finalCreatedAt
      }
    }
    const response = finalAnswer || carrier
    response.fileActions = workEntries.flatMap((entry) => (
      entry.type === 'tool' ? toolOpenFileActions(entry.tool, entry.result) : []
    ))
    const fileChanges = runFileChanges(response.fileActions, assistantSection.findLast(message => message.gitChanges)?.gitChanges)
    const providedFiles = workEntries.flatMap((entry) => entry.type === 'tool'
      ? toolFileActions(entry.result).filter((action) => action.operation === 'provide')
      : [])
    const hasVisibleOutput = carrier.preparedReply || fileChanges.length || providedFiles.length
      || workEntries.some(({ type, tool, result }) => type === 'tool' && (
        toolOutputAttachments(tool, result?.attachments).length || toolFileAttachment(tool, result)
      ))
    const trustLevels = assistantSection.map((message) => message.trustLevel)
    const effectiveTrust = trustLevels.includes('private')
      ? 'private'
      : trustLevels.includes('public') ? 'public' : null
    const finalModelName = assistantSection.findLast((message) => message.modelName)?.modelName || null
    const hasContent = assistantSection.some(hasMessageText)
    const events = timelineEvents(assistantSection)

    for (const message of assistantSection) {
      if (message !== finalAnswer && message.kind !== 'runtime_error') {
        message.content = ''
        delete message.liveText
        if (!silentEnd) message.attachments = []
      }
      message.toolCalls = []
      message.reasoning = null
      message.createdAt = null
      message.modelName = null
      message.trustLevel = null
      message.activeDurationMs = null
    }
    const redirectedEmpty = !live && assistantSection.some((message) => message.redirected)
      && !hasContent
      && !assistantSection.some((message) => message.attachments?.length)
      && workEntries.every((entry) => entry.type === 'reasoning')
    const visibleMessages = (redirectedEmpty ? [] : assistantSection).filter((message) => (
      message.kind === 'runtime_error'
      || hasMessageText(message)
      || message.generationStatus === 'interrupted'
      || message.attachments?.length
      || (message.workHistory && (!silentEnd || hasVisibleOutput))
    ))
    if (visibleMessages.length) {
      const finalMessage = visibleMessages.at(-1)
      finalMessage.renderId = `reply-${turnRenderId || finalMessage.runId || finalMessage.id}`
      finalMessage.fileChanges = fileChanges
      finalMessage.providedFiles = providedFiles
      visibleMessages[0].showAgentLabel = true
      if (events.length) visibleMessages[0].timelineEvents = events
      visibleMessages.forEach((message, index) => {
        message.currentTurn = currentTurn
        message.continuesAssistantTurn = index < visibleMessages.length - 1
      })
      if (!currentTurn) {
        finalMessage.createdAt = finalCreatedAt
        finalMessage.modelName = hasContent ? finalModelName : null
        finalMessage.trustLevel = effectiveTrust
        finalMessage.hasAssistantContent = hasContent
        finalMessage.activeDurationMs = workEntries.length ? null : activeDurationMs
      }
      groupedMessages.push(...visibleMessages)
    }
    for (const message of assistantSection) {
      delete message._sourceIndex
      delete message._timelineId
    }
    assistantSection = []
    sectionRunId = null
    continuedHistoryId = null
  }

  for (const message of transcriptMessages) {
    // Informational host messages stay visible outside the assistant's work history.
    if (message.role === 'assistant' && !(message.origin === 'host' && message.kind === 'message')) {
      const newRun = sectionRunId && message.runId && message.runId !== sectionRunId
      if (newRun || message.sourceType === 'automationRun') {
        flushAssistantSection()
        turnRenderId = message.runId || message.id
        turnStartedAt = message.createdAt || null
      } else if (isWaitReply(assistantSection.at(-1)) && (message.id !== liveMessage?.id || hasMessageText(message))) {
        // A live placeholder still belongs to the wait. Only actual follow-up work starts a new row.
        const previous = assistantSection.at(-1)
        flushAssistantSection(true)
        turnRenderId = `after-${previous.id}`
        turnStartedAt = message.createdAt || null
      }
      sectionRunId ||= message.runId
      assistantSection.push(message)
      continue
    }
    const continuationRunId = message.role === 'user' && message.continuationRunId
    // Commentary is part of work history, not a standalone answer above the direct message.
    const continuesActivityOnly = continuationRunId && assistantSection.some((step) => step.runId === continuationRunId)
      && assistantSection.every((step) => (
        (step.runId === continuationRunId || step.contextSummaryEntry) && !hasNonTextAssistantOutput(step)
      )) && !finalAssistantAnswer(assistantSection)
    if (continuesActivityOnly) {
      continuedHistoryId ||= `work-history-${turnRenderId || (assistantSection.find((step) => step.agentProfileId) || assistantSection[0]).id}`
    } else {
      flushAssistantSection()
    }
    delete message._sourceIndex
    delete message._timelineId
    groupedMessages.push(message)
    if (message.role === 'user') {
      if (!continuationRunId) adaptiveInput = Boolean(message.adaptiveSelection)
      turnStartedAt = message.createdAt || null
      turnRenderId = message.renderId || message.id
    }
  }
  flushAssistantSection()

  const lastMessage = groupedMessages.at(-1)
  if (running && runId && lastMessage?.role === 'user' && lastMessage.continuationRunId === runId) {
    lastMessage.reserveResponseSpace = true
  }

  return {
    messages: groupedMessages,
    unmatchedApprovals: approvals.filter((approval) => !matchedApprovalIds.has(approval.id)),
    unmatchedQuestions: questions.filter((question) => !matchedQuestionIds.has(question.id))
  }
}
