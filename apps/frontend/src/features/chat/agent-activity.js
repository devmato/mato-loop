import { reasoningBlocks, reasoningHistoryPresentation, reasoningStatusLabel } from 'src/features/chat/reasoning-display'
import { toolActivityLabel, toolSummary } from 'src/features/chat/tool-display'

const LABELS = {
  submitting: 'Arbeiten',
  queued: 'Arbeiten',
  preparing_context: 'Arbeiten',
  waiting_model: 'Arbeiten',
  streaming: 'Arbeiten',
  compacting_context: 'Gesprächskontext wird verdichtet',
  waiting_approval: 'Freigabe erforderlich',
  waiting_input: 'Antwort erforderlich',
  finalizing: 'Abschließen',
  reconnecting: 'Neu verbinden'
}

const WARNING_PRESENTATIONS = {
  'agent.toolCallLimitReached': {
    title: 'Tool-Limit erreicht',
    summary: 'Der Lauf wurde ohne weitere Tool-Aufrufe abgeschlossen. Im Abschlussbericht stehen erledigte und offene Aufgaben.'
  },
  'privacy.placeholderRestorationIncomplete': {
    title: 'Geschützter Wert nicht verfügbar',
    summary: 'Ein Datenschutz-Platzhalter konnte nicht wiederhergestellt werden.'
  },
  'privacy.toolCallRepairing': {
    title: 'Tool-Aufruf wird erneut angefragt',
    summary: 'Ein Datenschutz-Platzhalter konnte nicht aufgelöst werden. MatoLoop lässt den Aufruf einmal neu erzeugen.'
  }
}

const ACTIVITY_ICONS = {
  submitting: 'auto_awesome',
  queued: 'auto_awesome',
  preparing_context: 'auto_awesome',
  waiting_model: 'auto_awesome',
  streaming: 'auto_awesome',
  compacting_context: 'compress',
  waiting_approval: 'pending_actions',
  waiting_input: 'help_outline',
  reconnecting: 'sync'
}

export function contextSummaryText(summary) {
  return summary?.content?.trim() ? summary.content : 'Warte auf Zusammenfassung …'
}

export function runWarningEntries(warnings = [], keyPrefix = 'warning', live = false) {
  return warnings.flatMap((warning, index) => {
    const code = typeof warning === 'string' ? warning : warning?.code
    const presentation = WARNING_PRESENTATIONS[code]
    if (!presentation) return []
    return [{
      key: `${keyPrefix}-${warning?.modelRequest ?? index}-${code}`,
      type: 'warning',
      warning: true,
      live,
      presentation
    }]
  })
}

export function agentActivityLabel(activity) {
  if (activity?.phase === 'compacting_context') return LABELS.compacting_context
  const suppliedLabel = typeof activity?.activityLabel === 'string' ? activity.activityLabel.trim() : ''
  if (suppliedLabel) return activity.activityLabel
  if (activity?.phase === 'processing_tool') {
    return toolActivityLabel({ name: activity.tool, toolDisplay: activity.toolDisplay })
  }
  return LABELS[activity?.phase] || 'Agent arbeitet'
}

export function hiddenToolRepair(entry, running = false) {
  if (entry?.approval || entry?.question) return false
  const repair = entry?.result?.toolRepair
  return repair === 'recovered' || repair === 'superseded'
    || (repair === 'pending' ? running && entry.current !== false : entry?.result?.argumentsRejected === true)
}

export function agentActivityDisplayKey(activity) {
  if (activity?.phase === 'waiting_model') {
    return `waiting_model:${activity.modelRequest > 1 ? 'tool_results' : 'request'}`
  }
  if (activity?.phase === 'processing_tool') {
    return `processing_tool:${activity.tool || 'unknown'}:${activity.index ?? ''}:${activity.total ?? ''}`
  }
  return activity?.phase || 'idle'
}

export function mergeAgentActivity(current, details) {
  const next = { ...current, revision: current.revision + 1 }
  if (details.phase) {
    const keepTool = ['preparing_context', 'waiting_model'].includes(details.phase)
    for (const key of ['tool', 'toolDisplay', 'toolCallId']) {
      next[key] = details[key] || (keepTool ? current[key] : null)
    }
    for (const key of ['modelRequest', 'providerAttempt', 'providerAttemptTotal', 'index', 'total']) {
      next[key] = Number.isInteger(details[key]) ? details[key] : null
    }
    next.phase = details.phase
    next.providerRetryDelay = details.providerRetryDelay ?? null
    next.activityLabel = typeof details.activityLabel === 'string' ? details.activityLabel.trim() || null : null
    next.reasoningLabel = next.phase === 'waiting_model' && current.phase === 'waiting_model'
      && next.modelRequest === current.modelRequest && next.providerRetryDelay == null ? current.reasoningLabel : null
    next.startedAt = (agentActivityDisplayKey(current) === agentActivityDisplayKey(next)
      && (next.phase !== 'waiting_model' || next.modelRequest === current.modelRequest) && current.startedAt)
      || details.startedAt || new Date().toISOString()
  }
  if (
    Number.isInteger(details.activeTimingRevision) && details.activeTimingRevision >= 0
    && Number.isInteger(details.activeDurationMs) && details.activeDurationMs >= 0
    && typeof details.activeDurationRunning === 'boolean'
    && (current.activeTimingRevision == null || details.activeTimingRevision > current.activeTimingRevision)
  ) {
    next.activeTimingRevision = details.activeTimingRevision
    next.activeDurationMs = details.activeDurationMs
    next.activeDurationRunning = details.activeDurationRunning
    next.activeDurationUpdatedAt = details.activeDurationRunning ? new Date().toISOString() : null
  }
  return next
}

export function withReasoningLabel(activity, label) {
  const reasoningLabel = typeof label === 'string' ? label.trim() : ''
  if (!reasoningLabel || (reasoningLabel === 'Nachdenken' && activity.reasoningLabel)) return activity
  return { ...activity, reasoningLabel }
}

export function agentRunPresentation({
  running = false,
  stopping = false,
  runId = null,
  activity = null,
  streamReasoning = null,
  streamContextSummary = null,
  textPaused = false,
  modelWaitSeconds = 0,
  transcript = null
} = {}) {
  const hidden = { showActivity: false, label: '', summary: '', announcement: '', entry: null }
  if (!running) return hidden

  const entries = (transcript?.messages || []).flatMap((message) => (
    message.workHistory?.entries || message.toolCalls || []
  ))
  const toolItems = entries.filter((entry) => entry.tool && (!runId || !entry.runId || entry.runId === runId))
  const belongsToRun = (request) => request && (!runId || request.runId === runId)
  const approval = toolItems.find((item) => belongsToRun(item.approval))?.approval
    || transcript?.unmatchedApprovals?.find(belongsToRun)
  const question = toolItems.find((item) => belongsToRun(item.question))?.question
    || transcript?.unmatchedQuestions?.find(belongsToRun)
  if (!stopping && !approval && !question && activity?.wakeup && activity.phase === 'processing_tool'
    && (activity.tool === 'schedule_wakeup' || (activity.tool === 'task' && !activity.toolCallId))) {
    // The countdown carries the wait label instead of a second, synthetic tool row.
    const label = activity.activityLabel || 'Agent wartet'
    return { ...hidden, showActivity: true, label, announcement: label, wakeupLabel: label }
  }
  if (
    !stopping
    && !approval
    && !question
    && (activity?.phase === 'finalizing' || (activity?.phase === 'streaming' && !textPaused))
  ) {
    return { ...hidden, announcement: 'Antwort' }
  }
  streamReasoning ||= entries.findLast((entry) => entry.type === 'reasoning' && entry.live)?.reasoning
  if (!stopping && !approval && !question && modelWaitSeconds && ['waiting_model', 'streaming'].includes(activity?.phase)) {
    const duration = `${Math.floor(modelWaitSeconds / 60)}:${String(modelWaitSeconds % 60).padStart(2, '0')} min`
    const attempt = activity.providerAttempt > 1 ? ` · Versuch ${activity.providerAttempt}/${activity.providerAttemptTotal}` : ''
    const label = `Warte auf Modellantwort … ${duration}${attempt}`
    return { showActivity: true, label, summary: '', announcement: `Warte auf Modellantwort${attempt}`, entry: {
      key: 'activity-status', type: 'reasoning', active: true, presentation: { title: label, summary: '', icon: 'sync' }
    } }
  }
  const suppliedReasoningLabel = typeof activity?.reasoningLabel === 'string'
    ? activity.reasoningLabel.trim()
    : ''
  const reasoningSummary = activity?.phase === 'waiting_model'
    && (streamReasoning || suppliedReasoningLabel)
    ? suppliedReasoningLabel || reasoningStatusLabel(streamReasoning) || 'Nachdenken'
    : ''
  const keepTool = ['preparing_context', 'waiting_model'].includes(activity?.phase)
    && !reasoningSummary && !streamContextSummary?.content
  const selectedTool = activity?.phase === 'processing_tool'
    ? toolItems.find((item) => activity.toolCallId ? item.tool.id === activity.toolCallId : item.active)
    : keepTool
      ? activity.toolCallId
        ? toolItems.find((item) => item.tool.id === activity.toolCallId)
        : toolItems.findLast((item) => item.current !== false && (item.result || item.completed))
      : null
  const argumentsRejected = hiddenToolRepair(selectedTool, running)
  const presentationTool = argumentsRejected ? null : selectedTool?.tool || (
    (activity?.phase === 'processing_tool' || keepTool) && activity.tool
      ? { id: activity.toolCallId, name: activity.tool, arguments: {}, toolDisplay: activity.toolDisplay }
      : null
  )
  const label = stopping
    ? 'Anfrage abbrechen'
    : approval
      ? 'Freigabe erforderlich'
      : question
        ? 'Antwort erforderlich'
        : reasoningSummary ? 'Nachdenken'
          : presentationTool ? toolActivityLabel(presentationTool, selectedTool?.result?.resultSummary)
            : argumentsRejected ? LABELS.preparing_context : agentActivityLabel(activity)
  const summary = activity?.phase === 'compacting_context'
    ? ''
    : approval?.title
      || question?.questions?.[0]?.question
      || (reasoningSummary && reasoningSummary !== 'Nachdenken' ? reasoningSummary : '')
      || (presentationTool ? toolSummary(presentationTool) : '')
      || ''
  let announcement = label
  if (approval) {
    announcement = approval.title
      ? `Freigabe erforderlich: ${approval.title}`
      : 'Freigabe erforderlich'
  } else if (question) {
    announcement = 'Antwort erforderlich'
  } else if (reasoningSummary) {
    announcement = 'Nachdenken'
  }
  const active = !stopping && !approval && !question && !['waiting_approval', 'waiting_input'].includes(activity?.phase)
  let entry = toolItems.find((item) => (approval && item.approval === approval) || (question && item.question === question))
  if (!entry && !stopping) {
    if (presentationTool) entry = selectedTool || { key: `activity-tool-${activity.toolCallId}`, type: 'tool', tool: presentationTool, runId }
    else if (activity?.phase === 'waiting_model' && streamReasoning) entry = {
      key: `live-reasoning-${activity.modelRequest ?? 0}`, type: 'reasoning', blocks: reasoningBlocks(streamReasoning),
      presentation: { ...reasoningHistoryPresentation(streamReasoning), title: label, summary }
    }
    else if (activity?.phase === 'compacting_context' && !approval && !question) entry = {
      key: `live-context-summary-${activity.startedAt ?? 0}`, type: 'context-summary',
      text: contextSummaryText(streamContextSummary),
      warning: streamContextSummary?.isFallback,
      presentation: { title: label, icon: ACTIVITY_ICONS.compacting_context }
    }
  }
  entry ||= {
    key: 'activity-status', type: 'reasoning',
    presentation: {
      title: label,
      summary,
      icon: reasoningSummary ? 'psychology' : ACTIVITY_ICONS[activity?.phase] || 'smart_toy'
    }
  }
  return {
    showActivity: true, label, summary, announcement, entry: { ...entry, active },
    ...(presentationTool ? { tool: presentationTool } : {})
  }
}

export function activityDurationMs(history, running, now = Date.now()) {
  if (!Number.isInteger(history?.activeDurationMs) || history.activeDurationMs < 0) return null
  const activeDurationUpdatedAt = Date.parse(history.activeDurationUpdatedAt || '')
  return Math.max(0, history.activeDurationMs + (
    running && Number.isFinite(activeDurationUpdatedAt) ? now - activeDurationUpdatedAt : 0
  ))
}

export function formatActivityDuration(milliseconds) {
  const seconds = Math.max(0, Math.floor(milliseconds / 1000))
  if (seconds < 60) return `${seconds} s`
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ${seconds % 60} s`
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h ${Math.floor((seconds % 3600) / 60)} min`
  return `${Math.floor(seconds / 86400)} T ${Math.floor((seconds % 86400) / 3600)} h`
}
