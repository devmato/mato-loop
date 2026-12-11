import { defineStore } from 'pinia'
import { api } from 'src/boot/axios'

export const usagePeriods = [
  { label: 'Letzte 7 Tage', value: '7' },
  { label: 'Letzte 30 Tage', value: '30' },
  { label: 'Letzte 365 Tage', value: '365' },
  { label: 'Gesamter Zeitraum', value: 'all' }
]

const costNumber = new Intl.NumberFormat('de-DE', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
export function formatUsageCost(usd) {
  if (usd == null) return '–'
  const amount = Number(usd)
  return amount > 0 && amount < 0.01 ? '< 0,01' : costNumber.format(amount)
}

export const useTokenUsageStore = defineStore('token-usage', {
  state: () => ({ rows: [], loading: false, loadFailed: false, requestId: 0 }),
  actions: {
    async fetchUsage(admin, period, providerId) {
      const requestId = ++this.requestId
      this.rows = []
      this.loading = true
      this.loadFailed = false
      try {
        const { data } = await api.get(`/token-usage/${admin ? 'users' : 'me'}`, {
          params: providerId ? { period, providerId } : { period }
        })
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
