import { Notify } from 'quasar'
import { readonly, ref } from 'vue'
import { apiErrorMessage, errorDescriptor } from 'src/utils/api-errors'

const unavailable = ref(false)
export const backendUnavailable = readonly(unavailable)
let checkTimer = null
let outage = null
const pendingErrors = new Set()
const updatingAgents = new Map()
const updateInterruptionCodes = new Set([
  'executionAgent.protocolError', 'executionAgent.unavailable', 'executionAgent.replaced',
  'executionAgent.timeout', 'maintenance.busy',
  'browser.notConnected', 'browser.unavailable', 'browser.accessUnavailable', 'terminal.unavailable'
])

export function notifyBackendUnavailable(probe, error = null) {
  if (error && !unavailable.value) pendingErrors.add(apiErrorMessage(error))
  if (outage) return
  const attempt = new AbortController()
  outage = attempt
  async function check() {
    const reachable = await probe(attempt.signal).catch(() => false)
    if (outage !== attempt) return
    if (reachable) {
      notifyBackendReachable()
      return
    }
    // A confirmed outage has its own status notice, not one toast per failed request.
    pendingErrors.clear()
    unavailable.value = true
    checkTimer = setTimeout(check, 5000)
  }
  checkTimer = setTimeout(check, 1500)
}

export function notifyBackendReachable() {
  if (!outage) return
  clearTimeout(checkTimer)
  outage.abort()
  outage = null
  unavailable.value = false
  // If the app remained reachable, report the failed foreground requests instead.
  for (const message of pendingErrors) Notify.create({ type: 'negative', message })
  pendingErrors.clear()
}

export function muteAgentUpdateErrors(agentId) {
  const tokens = updatingAgents.get(agentId) || new Set()
  const token = Symbol()
  tokens.add(token)
  updatingAgents.set(agentId, tokens)
  return () => {
    if (tokens.delete(token) && !tokens.size) updatingAgents.delete(agentId)
  }
}

export function notifyError(error, fallback, agentId) {
  const config = error?.config
  const id = agentId ?? config?.params?.execution_agent_id ?? config?.params?.executionAgentId
    ?? config?.url?.match(/^\/execution-agents\/([^/?]+)(?:[/?]|$)/)?.[1]
  if (updatingAgents.has(id) && updateInterruptionCodes.has(errorDescriptor(error)?.code)) return
  Notify.create({
    type: 'negative',
    message: apiErrorMessage(error, fallback)
  })
}

export async function withRemovalNotice(operation, { pending = 'Wird entfernt …', success } = {}) {
  const result = await withProgressNotice(operation, pending)
  if (result !== false && success) Notify.create({ type: 'positive', message: success })
  return result
}

function progressNotice(message) {
  let dismiss
  const timer = setTimeout(() => {
    dismiss = Notify.create({ message, spinner: true, timeout: 0, group: false })
  }, 400)
  return () => {
    clearTimeout(timer)
    dismiss?.()
  }
}

export async function withProgressNotice(operation, message) {
  const close = progressNotice(message)
  try {
    return await operation()
  } finally {
    close()
  }
}
