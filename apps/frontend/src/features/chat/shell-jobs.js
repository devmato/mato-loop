import { defineStore } from 'pinia'
import { computed, ref, shallowRef } from 'vue'
import { api } from 'src/boot/axios'

const jobStatuses = {
  running: 'Läuft', stopping: 'Wird gestoppt', completed: 'Abgeschlossen', failed: 'Fehlgeschlagen',
  cancelled: 'Gestoppt', timed_out: 'Zeitlimit erreicht', unknown: 'Status unbekannt'
}

export const shellJobContextKey = Symbol('shellJobContext')
export const emptyShellJobOutput = Object.freeze({})
export const shellJobStatus = (job) => Object.hasOwn(jobStatuses, job?.status) ? jobStatuses[job.status] : jobStatuses.unknown
export const shellJobIsActive = (job) => ['running', 'stopping'].includes(job?.status)
export const shellJobHasAction = (job, action) => shellJobIsActive(job) && Array.isArray(job.actions) && job.actions.includes(action)

function shellJobsPath(sessionId) {
  return `/sessions/${encodeURIComponent(sessionId)}/shell-jobs`
}

export function openShellJobOutput(sessionId, jobId, onOutput, onError) {
  const store = useShellJobsStore()
  const connection = new EventSource(`/api${shellJobsPath(sessionId)}/${encodeURIComponent(jobId)}/events`)
  let closed = false
  function close() {
    closed = true
    connection.close()
  }
  connection.addEventListener('shell.job', (event) => {
    if (closed) return
    const { job, output } = JSON.parse(event.data)
    if (job?.id !== jobId) return
    store.applySummary(sessionId, job)
    onOutput(output || emptyShellJobOutput)
    if (!shellJobIsActive(job)) close()
  })
  connection.onerror = () => {
    if (!closed) onError(connection.readyState === EventSource.CLOSED ? 'unavailable' : 'reconnecting')
  }
  return close
}

function mergeSummary(previous, next) {
  // A delayed response must not revive, reattach, or unstop a job.
  if (previous && ((!shellJobIsActive(previous) && shellJobIsActive(next))
    || (previous.background && !next.background)
    || (previous.status === 'stopping' && next.status === 'running'))) return previous
  return next
}

export const useShellJobsStore = defineStore('shell-jobs', () => {
  const sessionId = ref(null)
  const jobs = shallowRef(new Map())
  const pending = ref(new Set())
  let context = null
  let requestVersion = 0

  const activeJobs = computed(() => [...jobs.value.values()].filter(job => job.background && shellJobIsActive(job))
    .sort((a, b) => (b.startedAt || '').localeCompare(a.startedAt || '')))

  function setSession(id, ownerId) {
    if (context?.id === id && context.ownerId === ownerId) return
    context?.controller.abort()
    context = id ? { id, ownerId, controller: new AbortController() } : null
    jobs.value = new Map()
    pending.value = new Set()
    sessionId.value = id
  }

  function applySummary(id, job) {
    if (!id || id !== sessionId.value || !job?.id) return
    const previous = jobs.value.get(job.id)
    const next = mergeSummary(previous, job)
    if (next !== previous) jobs.value = new Map(jobs.value).set(job.id, next)
  }

  async function refresh(id, config = { suppressErrorToast: true }) {
    if (!id || id !== sessionId.value) return
    const requestContext = context
    const version = ++requestVersion
    const { data } = await api.get(shellJobsPath(id), { signal: requestContext.controller.signal, ...config })
      .catch(error => {
        if (requestContext === context) throw error
        return {}
      })
    if (requestContext !== context || version !== requestVersion) return
    const next = new Map(data.map((job) => [job.id, mergeSummary(jobs.value.get(job.id), job)]))
    jobs.value = next
  }

  function findForCall(runId, toolCallId, jobId) {
    if (jobId) return jobs.value.get(jobId)
    if (runId && toolCallId) return [...jobs.value.values()].find((job) => job.runId === runId && job.toolCallId === toolCallId)
  }

  async function performAction(id, jobId, action) {
    if (action !== 'background' && action !== 'stop') return null
    if (!id || id !== sessionId.value || pending.value.has(jobId) || !shellJobHasAction(jobs.value.get(jobId), action)) return null
    const actionContext = context
    pending.value.add(jobId)
    try {
      const { data } = await api.post(`${shellJobsPath(id)}/${encodeURIComponent(jobId)}/${action}`)
      if (context !== actionContext) return null
      applySummary(id, data)
      return data
    } finally {
      if (context === actionContext) pending.value.delete(jobId)
    }
  }

  return {
    sessionId, activeJobs, pending, setSession, applySummary, refresh, findForCall, performAction
  }
})
