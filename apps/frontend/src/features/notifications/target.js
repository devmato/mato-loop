export function notificationTargetRoute(target) {
  if (target?.type === 'memoryApproval' && target.approvalId) {
    if (target.sessionId) return { name: 'chat', query: { session: target.sessionId, approval: target.approvalId } }
    // Older persisted notices need their owner-scoped approval resolved first.
    return { name: 'settings-memory', query: { tab: 'dreaming', approval: target.approvalId } }
  }
  if (target?.type === 'session' && target.sessionId) {
    const query = { session: target.sessionId }
    if (target.approvalId) query.approval = target.approvalId
    else if (target.questionId) query.question = target.questionId
    return { name: 'chat', query }
  }
  if (target?.type === 'automationRun' && target.automationId && target.runId) {
    return {
      name: 'settings-automation-detail',
      params: { automationId: target.automationId },
      query: { run: target.runId }
    }
  }
  return null
}
