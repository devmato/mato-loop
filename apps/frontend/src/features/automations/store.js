import { defineStore } from 'pinia'
import { api } from 'src/boot/axios'
import { useAuthStore } from 'stores/auth'

export const useAutomationStore = defineStore('automations', {
  state: () => ({
    items: [],
    sessionItems: [],
    pendingRemovals: new Set(),
    removeSelectedFromMenu: null,
    sessionItemsRevision: 0,
    loading: false,
    loaded: false,
    loadFailed: false,
    dirty: false,
    listRevision: 0
  }),
  getters: {
    visibleItems: (state) => state.items.filter((item) => !state.pendingRemovals.has(item.id)),
    visibleSessionItems: (state) => state.sessionItems.filter((item) => !state.pendingRemovals.has(item.id))
  },
  actions: {
    async fetchForSession(sessionId) {
      const revision = ++this.sessionItemsRevision
      const { data } = await api.get('/automations', { params: { sessionId } })
      if (revision === this.sessionItemsRevision) this.sessionItems = data.items
      return data.items
    },
    async fetchAutomations({ suppressErrorToast = false } = {}) {
      if (useAuthStore().groupPermissions.automations === false) return
      const revision = ++this.listRevision
      this.loading = true
      const params = { summary: true }
      try {
        const { data } = await (suppressErrorToast
          ? api.get('/automations', { params, suppressErrorToast: true })
          : api.get('/automations', { params }))
        if (revision === this.listRevision) {
          this.items = data.items
          this.loaded = true
          this.loadFailed = false
        }
        return data
      } catch (error) {
        if (revision === this.listRevision) this.loadFailed = true
        throw error
      } finally {
        if (revision === this.listRevision) this.loading = false
      }
    },
    async fetchAutomation(id, { suppressErrorToast = false } = {}) {
      const { data } = await (suppressErrorToast
        ? api.get(`/automations/${id}`, { params: { includeHistory: false }, suppressErrorToast: true })
        : api.get(`/automations/${id}`, { params: { includeHistory: false } }))
      return data
    },
    async fetchWebhook(id) {
      const { data } = await api.get(`/automations/${id}/webhook`)
      return data
    },
    async saveWebhook(id, payload) {
      const { data } = await api.put(`/automations/${id}/webhook`, payload)
      return data
    },
    async testWebhook(id, payload) {
      const { data } = await api.post(`/automations/${id}/webhook/test`, { payload })
      return data
    },
    async deleteWebhook(id) {
      const { data } = await api.delete(`/automations/${id}/webhook`)
      return data
    },
    async createAutomation(payload) {
      const { data } = await api.post('/automations', payload)
      this.listRevision += 1
      this.loading = false
      this.items = [data, ...this.items.filter((item) => item.id !== data.id)]
      this.sessionItemsRevision += 1
      this.sessionItems = [data, ...this.sessionItems.filter((item) => item.id !== data.id)]
      this.loaded = true
      return data
    },
    async updateAutomation(id, payload) {
      const { data } = await api.put(`/automations/${id}`, payload)
      this.listRevision += 1
      this.loading = false
      const index = this.items.findIndex((item) => item.id === id)
      if (index >= 0) this.items[index] = data
      this.sessionItemsRevision += 1
      this.sessionItems = this.sessionItems.map((item) => item.id === id ? data : item)
      return data
    },
    async deleteAutomation(id, expectedRevision) {
      if (this.pendingRemovals.has(id)) return false
      this.pendingRemovals.add(id)
      try {
        await api.delete(`/automations/${id}`, { params: { expectedRevision } })
        this.listRevision += 1
        this.loading = false
        this.items = this.items.filter((item) => item.id !== id)
        this.sessionItemsRevision += 1
        this.sessionItems = this.sessionItems.filter((item) => item.id !== id)
        return true
      } finally {
        this.pendingRemovals.delete(id)
      }
    },
    async fetchRuns(id, page) {
      const { data } = await api.get(`/automations/${id}/runs`, {
        params: { summary: true, page }, suppressErrorToast: true
      })
      return data
    },
    async fetchRun(automationId, runId, { suppressErrorToast = false } = {}) {
      const url = `/automations/${automationId}/runs/${runId}`
      const { data } = await (suppressErrorToast
        ? api.get(url, { suppressErrorToast: true })
        : api.get(url))
      return data
    },
    async runNow(id, expectedRevision) {
      const { data } = await api.post(`/automations/${id}/runs`, { expectedRevision })
      this.listRevision += 1
      this.loading = false
      const { status, startedAt, messageId } = data
      const update = (automation) => {
        if (automation.id !== id || automation.revision !== expectedRevision) return automation
        if (status === 'completed') return { ...automation, lastRun: { status, startedAt, messageId } }
        return { ...automation, effectiveState: { ...automation.effectiveState, activeRunStatus: status, startBlocked: true } }
      }
      this.items = this.items.map(update)
      this.sessionItems = this.sessionItems.map(update)
      return data
    }
  }
})
