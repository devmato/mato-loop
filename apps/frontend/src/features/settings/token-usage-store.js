import { defineStore } from 'pinia'
import { api } from 'src/boot/axios'

const costNumber = new Intl.NumberFormat('de-DE', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
const creditNumber = new Intl.NumberFormat('de-DE', { minimumFractionDigits: 2, maximumFractionDigits: 9 })
export function formatProviderUsage({ amount, unit }) {
  if (amount == null) return '–'
  const value = Number(amount)
  if (unit === 'github_ai_credit') return `${creditNumber.format(value)} AI Credits`
  const label = unit === 'USD' ? 'US‑$' : unit
  return `${value > 0 && value < 0.01 ? '< 0,01' : costNumber.format(value)} ${label}`
}

export function formatProviderUsageValue(usage) {
  if (usage.unit === 'github_ai_credit' && usage.amount != null) {
    return formatProviderUsage({ amount: Number(usage.amount) / 100, unit: 'USD' })
  }
  return formatProviderUsage(usage)
}

export function providerUsageLabel({ source }) {
  return source === 'estimated' ? 'Geschätzte API-Kosten' : 'Gemeldeter Verbrauch'
}

export const useTokenUsageStore = defineStore('token-usage', {
  state: () => ({ rows: [], loading: false, loadFailed: false, requestId: 0 }),
  actions: {
    async fetchUsage(admin, selection, providerId) {
      const requestId = ++this.requestId
      this.rows = []
      this.loading = true
      this.loadFailed = false
      try {
        const params = { ...selection }
        if (providerId) params.providerId = providerId
        if (params.period === 'today' || params.period === 'day') {
          params.timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
        }
        const { data } = await api.get(`/token-usage/${admin ? 'users' : 'me'}`, { params })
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
