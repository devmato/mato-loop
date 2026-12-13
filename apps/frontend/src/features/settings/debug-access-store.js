import { defineStore } from 'pinia'
import { api } from 'src/boot/axios'
import { useAuthStore } from 'src/stores/auth'

export const useDebugAccessStore = defineStore('debug-access', {
  state: () => ({
    configured: false,
    createdAt: null,
    loading: false,
    saving: false
  }),
  actions: {
    async fetchStatus() {
      const auth = useAuthStore()
      const owner = auth.userId
      this.loading = true
      try {
        const { data } = await api.get('/auth/debug-token')
        this.configured = data.configured
        this.createdAt = data.createdAt
        if (auth.userId === owner) auth.setPerformanceDiagnosticsEnabled(data.configured === true)
      } finally {
        this.loading = false
      }
    },
    async createToken() {
      const auth = useAuthStore()
      const owner = auth.userId
      this.saving = true
      try {
        const { data } = await api.post('/auth/debug-token')
        this.configured = true
        this.createdAt = data.createdAt
        if (auth.userId === owner) auth.setPerformanceDiagnosticsEnabled(true)
        return data
      } finally {
        this.saving = false
      }
    },
    async revokeToken() {
      const auth = useAuthStore()
      const owner = auth.userId
      this.saving = true
      try {
        await api.delete('/auth/debug-token')
        this.configured = false
        this.createdAt = null
        if (auth.userId === owner) auth.setPerformanceDiagnosticsEnabled(false)
      } finally {
        this.saving = false
      }
    }
  }
})
