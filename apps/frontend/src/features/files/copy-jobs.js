import { defineStore } from 'pinia'
import { computed, reactive, shallowRef } from 'vue'
import { api } from 'src/boot/axios'
import { notifyError } from 'src/utils/notifications'

const endpoint = '/workspace/copy-jobs'
const quiet = { suppressErrorToast: true }

export const useCopyJobsStore = defineStore('copy-jobs', () => {
  const active = reactive(new Map())
  const visible = computed(() => [...active.values()].filter(job => job.visible && !job.dismissed))
  const finished = shallowRef(null)
  let binding, request, timer

  function bind(owner) {
    clearTimeout(timer)
    request = null
    active.clear()
    finished.value = null
    binding = owner ? { owner } : null
    if (binding) void refresh()
  }

  function schedule(delay = 1000) {
    clearTimeout(timer)
    // A list requested before a start/cancel response must not undo that response.
    request = null
    if (active.size) timer = setTimeout(refresh, delay)
  }

  function update(job, origin) {
    const previous = active.get(job.id)
    if (job.status !== 'running' && job.status !== 'cancelling') {
      // The list includes recent history. Only report transitions we witnessed.
      if (!previous && !origin) return
      active.delete(job.id)
      finished.value = { ...job, origin: origin ?? previous.origin }
      return
    }
    const now = performance.now()
    const elapsed = now - previous?.sampledAt
    active.set(job.id, Object.assign(previous ?? {}, {
      ...job, origin: origin ?? previous?.origin,
      // Wait for the first poll before showing a locally started copy.
      visible: !origin,
      sampledAt: now,
      speed: elapsed >= 250 ? (job.bytes - previous.bytes) * 1000 / elapsed : 0
    }))
  }

  async function refresh() {
    if (!binding) return
    clearTimeout(timer)
    const current = request = Symbol()
    try {
      const { data } = await api.get(endpoint, { ...quiet, timeout: 10000 })
      if (request !== current) return
      const missing = new Set(active.keys())
      for (const job of data.jobs) {
        missing.delete(job.id)
        update(job)
      }
      // A disconnected tab can outlive the server's recent history.
      for (const id of missing) update({ ...active.get(id), status: 'unknown' })
    } catch {
      // Connection status is global. Keep tracking known jobs through an outage.
    } finally {
      if (request === current) schedule()
    }
  }

  async function start({ source, entries, owner }, destination, folder, origin) {
    const current = binding
    if (!current || current.owner !== owner) return
    try {
      const { data } = await api.post(endpoint, {
        source_agent_id: source.executionAgentId,
        destination_agent_id: destination.executionAgentId,
        folder, paths: entries.map(entry => entry.path)
      }, quiet)
      if (binding !== current) return
      update(data, origin)
      schedule(500)
    } catch (error) {
      if (binding !== current) return
      notifyError(error, 'Kopieren fehlgeschlagen.')
      void refresh()
    }
  }

  async function cancel(id) {
    const job = active.get(id)
    if (job?.status !== 'running' || job.pending) return
    job.pending = true
    try {
      const { data } = await api.delete(`${endpoint}/${id}`, quiet)
      if (active.get(id) !== job) return
      update(data)
      schedule()
    } catch (error) {
      if (active.get(id) === job) notifyError(error, 'Kopieren konnte nicht abgebrochen werden.')
    } finally {
      job.pending = false
    }
  }

  return { visible, finished, bind, refresh, start, cancel }
})
