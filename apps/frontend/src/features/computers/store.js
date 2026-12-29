import { defineStore } from 'pinia'
import { watch } from 'vue'
import { api } from 'src/boot/axios'
import { agentAvailable, canWake } from './display'

let fetchPromise = null
let statusPromise = null
let pairingPolicyPromise = null
// Matches the backend's window for an unconfirmed maintenance result.
export const MAINTENANCE_LIMIT_MS = 65 * 60_000

export function absoluteWebsocketUrl(value, location = globalThis.location) {
  if (typeof value !== 'string' || !value.trim()) return value
  try {
    const url = new URL(value, location?.href)
    if (url.protocol === 'http:') url.protocol = 'ws:'
    else if (url.protocol === 'https:') url.protocol = 'wss:'
    return url.toString()
  } catch {
    return value
  }
}

export const useExecutionAgentStore = defineStore('execution-agents', {
  state: () => ({
    items: [],
    waking: new Map(),
    resetting: false,
    backendVersion: null,
    installationTarget: null,
    autoUpdateDefault: false,
    personalComputersAllowed: true,
    defaultExecutionAgentId: null,
    pairingPolicy: null,
    loading: false,
    loaded: false,
    loadFailed: false
  }),
  getters: {
    byId: (state) => (id) => state.items.find((agent) => agent.id === id) || null,
    workspaceContextFor: (state) => (preferences) => {
      const executionAgentId = preferences?.preferredExecutionAgentId || null
      const agent = state.items.find((item) => item.id === executionAgentId)
      const connected = agentAvailable(agent)
      return {
        executionAgentId,
        connected,
        operations: connected ? agent.operations || [] : []
      }
    }
  },
  actions: {
    async fetchAll(config = null, { reconcile = false } = {}) {
      if (fetchPromise) {
        if (!reconcile) return fetchPromise
        await fetchPromise.catch(() => {})
        return this.fetchAll(config)
      }
      const initialLoad = !this.loaded
      if (initialLoad) this.loading = true
      this.loadFailed = false
      fetchPromise = config
        ? api.get('/execution-agents', config)
        : api.get('/execution-agents')
      try {
        const { data } = await fetchPromise
        this.items = data.items
        this.backendVersion = data.backendVersion || null
        this.installationTarget = data.installationTarget || null
        this.autoUpdateDefault = data.autoUpdateDefault ?? false
        this.personalComputersAllowed = data.personalComputersAllowed ?? true
        this.defaultExecutionAgentId = data.defaultExecutionAgentId || null
        this.loaded = true
      } catch (error) {
        this.loadFailed = true
        throw error
      } finally {
        if (initialLoad) this.loading = false
        fetchPromise = null
      }
    },
    async fetchPairingPolicy() {
      if (this.pairingPolicy) return this.pairingPolicy
      if (!pairingPolicyPromise) pairingPolicyPromise = api.get('/execution-agents/pairing-policy')
      try {
        const { data } = await pairingPolicyPromise
        this.pairingPolicy = data
        return data
      } finally {
        pairingPolicyPromise = null
      }
    },
    async fetchStatus(config) {
      if (statusPromise) return statusPromise
      if (fetchPromise) await fetchPromise.catch(() => {})
      const previous = new Set(this.items)
      statusPromise = api.get('/execution-agents/status', config).then(({ data }) => {
        const byId = new Map(data.items.map(item => [item.id, item]))
        let newlyPaired = false
        this.items = this.items.map((agent) => {
          const status = byId.get(agent.id)
          if (!status || !previous.has(agent)) return agent
          if (agent.pairingState !== 'paired' && status.connected) {
            // The status payload lacks the home directory and pairing details.
            newlyPaired = true
            return agent
          }
          return agent.integrated || agent.pairingState === 'paired' ? { ...agent, ...status } : agent
        })
        if (newlyPaired) return this.fetchAll(config, { reconcile: true })
      }).finally(() => { statusPromise = null })
      return statusPromise
    },
    async wake(id, config) {
      if (this.waking.has(id)) return this.waking.get(id)
      const agent = this.byId(id)
      if (!canWake(agent)) return agentAvailable(agent) ? agent : null
      const request = api.post(`/execution-agents/${id}/wake`, null, config).then(async ({ data }) => {
        // A list request started during boot can still contain the sleeping state.
        if (fetchPromise) await fetchPromise.catch(() => {})
        this.items = this.items.map(item => item.id === id ? data : item)
        return agentAvailable(data) ? this.byId(id) : null
      }).catch(() => {
        void this.fetchStatus({ suppressErrorToast: true }).catch(() => {})
        return null
      }).finally(() => this.waking.delete(id))
      this.waking.set(id, request)
      return request
    },
    async resetIntegrated({ id, revision }, confirmation) {
      const current = this.byId(id)
      if (!current?.integrated || current.resetPending || this.resetting) return
      this.resetting = true
      try {
        const { data } = await api.post(`/execution-agents/${id}/reset`, { confirmation, revision })
        // An older inventory request must not overwrite the accepted reset.
        if (fetchPromise) await fetchPromise.catch(() => {})
        this.items = this.items.map(agent => agent.id === id && agent.revision <= data.revision ? data : agent)
      } catch (error) {
        void this.fetchAll({ suppressErrorToast: true }, { reconcile: true }).catch(() => {})
        throw error
      } finally {
        this.resetting = false
      }
    },
    expirePairingTokens(now) {
      this.items = this.items.map((agent) => {
        if (agent.pairingState !== 'pending' || !(Date.parse(agent.pairingTokenExpiresAt) <= now)) return agent
        return { ...agent, pairingState: 'unpaired', pairingTokenExpiresAt: undefined }
      })
    },
    async create(settings, pairingTokenDurationSeconds) {
      const { data } = await api.post('/execution-agents', { ...settings, pairingTokenDurationSeconds })
      this.items = [...this.items.filter((item) => item.id !== data.agent.id), data.agent]
      this.loaded = true
      return { ...data, websocketUrl: absoluteWebsocketUrl(data.websocketUrl) }
    },
    async update(id, settings) {
      const { data } = await api.patch(`/execution-agents/${id}`, settings)
      const updated = data.agent || data
      this.items = this.items.map((agent) => agent.id === id ? { ...agent, ...updated } : agent)
      return updated
    },
    async setDefault(defaultExecutionAgentId) {
      const { data } = await api.put('/execution-agents/default', { defaultExecutionAgentId })
      this.defaultExecutionAgentId = data.defaultExecutionAgentId || null
      return this.defaultExecutionAgentId
    },
    async createPairingToken(id, pairingTokenDurationSeconds) {
      const { data } = await api.post(`/execution-agents/${id}/pairing-token`, { pairingTokenDurationSeconds })
      this.items = this.items.map((agent) => agent.id === id ? data.agent : agent)
      return { ...data, websocketUrl: absoluteWebsocketUrl(data.websocketUrl) }
    },
    async unpair(id) {
      const { data } = await api.delete(`/execution-agents/${id}/pairing`)
      const updated = data.agent || data
      this.items = this.items.map((agent) => agent.id === id ? updated : agent)
      if (this.defaultExecutionAgentId === id) this.defaultExecutionAgentId = null
      return updated
    },
    async startMaintenance(id, action, sudoPassword = null, config = {}) {
      const { data } = await api.post(`/execution-agents/${id}/maintenance`, {
        action,
        ...(sudoPassword ? { sudoPassword } : {})
      }, config)
      const job = data.maintenance
      this.items = this.items.map((agent) => {
        if (agent.id !== id) return agent
        // A live refresh may have already observed completion before the POST arrives.
        if (job?.status === 'running' && agent.maintenance?.jobId === job.jobId
          && ['succeeded', 'failed'].includes(agent.maintenance?.status)) return agent
        return { ...agent, maintenance: job }
      })
      return job
    },
    waitForUpdate(id, job) {
      if (!job?.jobId) return Promise.resolve({ status: 'unknown' })
      if (job.status !== 'running') return Promise.resolve(job)
      return new Promise((resolve) => {
        const observed = () => {
          const agent = this.byId(id)
          return agent ? agent.maintenance ?? null : undefined
        }
        const finish = (result) => {
          stop()
          clearTimeout(timer)
          resolve(result)
        }
        const inspect = (current) => {
          if (current === undefined || (current?.jobId !== job.jobId && Date.parse(current?.startedAt) > Date.parse(job.startedAt))) {
            finish({ status: 'unknown' })
          } else if (current?.jobId === job.jobId && current.status !== 'running') {
            finish(current)
          }
        }
        const stop = watch(observed, inspect)
        const remaining = Date.parse(job.startedAt) + MAINTENANCE_LIMIT_MS - Date.now()
        const timer = setTimeout(() => finish({ status: 'unknown' }), Number.isFinite(remaining) ? remaining : MAINTENANCE_LIMIT_MS)
        inspect(observed())
      })
    },
    async revoke(id) {
      await api.delete(`/execution-agents/${id}`)
      this.items = this.items.filter((agent) => agent.id !== id)
      if (this.defaultExecutionAgentId === id) this.defaultExecutionAgentId = null
    }
  }
})
