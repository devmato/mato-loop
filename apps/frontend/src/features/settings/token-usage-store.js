import { defineStore } from 'pinia'
import { api } from 'src/boot/axios'

export const useTokenUsageStore = defineStore('token-usage', {
  state: () => ({ rows: [], loading: false, loadFailed: false, requestId: 0 }),
  actions: {
    async fetchUsage(admin, period) {
      const requestId = ++this.requestId
      this.rows = []
      this.loading = true
      this.loadFailed = false
      try {
        const { data } = await api.get(`/token-usage/${admin ? 'users' : 'me'}`, { params: { period } })
        if (requestId === this.requestId) this.rows = data
      } catch (error) {
        if (requestId === this.requestId) this.loadFailed = true
        throw error
      } finally {
        if (requestId === this.requestId) this.loading = false
      }
    }
  }
})
