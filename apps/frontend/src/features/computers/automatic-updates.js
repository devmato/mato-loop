import { readonly, shallowRef } from 'vue'
import { muteAgentUpdateErrors } from 'src/utils/notifications'

const pending = ({ phase }) => phase === 'running' || phase === 'retry'

export function createAutomaticAgentUpdateSummary(maxRunningMs) {
  const summary = shallowRef(null)
  const jobs = new Map()
  const muted = new Map()
  let seen = new Map()
  let dismissed = false
  let expiryTimer
  let successTimer

  function dismiss() {
    dismissed = true
    clearTimeout(successTimer)
    summary.value = null
  }

  function publish() {
    clearTimeout(successTimer)
    const counts = { total: jobs.size, finished: 0, failed: 0, unknown: 0, retry: 0 }
    for (const entry of jobs.values()) {
      if (!pending(entry)) counts.finished++
      if (Object.hasOwn(counts, entry.phase)) counts[entry.phase]++
    }
    summary.value = !dismissed && counts.total ? counts : null
    if (summary.value && counts.finished === counts.total && !counts.failed && !counts.unknown) {
      successTimer = setTimeout(dismiss, 5000)
    }
  }

  function sync(agents, targetRevision) {
    clearTimeout(expiryTimer)
    const now = Date.now()
    const next = new Map()
    const changes = new Map()
    let remaining = Infinity
    for (const { id, maintenance: job } of agents) {
      let phase = job?.automatic ? job.status : null
      if (phase === 'failed' && job.retryAt) {
        phase = job.autoUpdate?.revision === targetRevision ? 'retry' : null
      }
      if (phase === 'running' || phase === 'retry') {
        const timeLeft = Date.parse(job.startedAt) + maxRunningMs - now
        if (timeLeft <= 0) phase = phase === 'running' ? 'unknown' : 'failed'
        else if (Number.isFinite(timeLeft)) remaining = Math.min(remaining, timeLeft)
      }
      if (phase === 'running') {
        if (!muted.has(id)) muted.set(id, muteAgentUpdateErrors(id))
      } else if (muted.has(id)) {
        muted.get(id)()
        muted.delete(id)
      }
      const key = phase ? `${job.jobId}:${phase}` : null
      next.set(id, key)
      // Initial snapshots may contain old results. Track active jobs and newly observed changes only.
      if (phase && key !== seen.get(id) && (phase === 'running' || phase === 'retry' || seen.has(id))) {
        changes.set(id, { jobId: job.jobId, phase })
      } else if (!phase && jobs.has(id) && pending(jobs.get(id))) {
        changes.set(id, { ...jobs.get(id), phase: 'unknown' })
      }
    }
    for (const [id, unmute] of muted) {
      if (next.has(id)) continue
      unmute()
      muted.delete(id)
    }
    if (Number.isFinite(remaining)) expiryTimer = setTimeout(() => sync(agents, targetRevision), remaining)
    if (changes.size && ![...jobs.values()].some(pending)
      && [...changes].some(([id, entry]) => jobs.get(id)?.jobId !== entry.jobId)) {
      jobs.clear()
      dismissed = false
    }
    let changed = changes.size > 0
    for (const id of jobs.keys()) {
      if (!next.has(id)) changed = jobs.delete(id) || changed
    }
    for (const [id, entry] of changes) jobs.set(id, entry)
    seen = next
    if (changed) publish()
  }

  function dispose() {
    clearTimeout(expiryTimer)
    dismiss()
    for (const unmute of muted.values()) unmute()
    muted.clear()
  }

  return { summary: readonly(summary), sync, dismiss, dispose }
}
