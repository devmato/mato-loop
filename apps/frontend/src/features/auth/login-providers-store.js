import { defineStore } from 'pinia'
import { api } from 'src/boot/axios'

export const useLoginProvidersStore = defineStore('login-providers', {
  state: () => ({ providers: [], localEnabled: true, loading: false, loaded: false, saving: false }),
  actions: {
    async fetchProviders() {
      this.loading = true
      try {
        const { data } = await api.get('/login-providers')
        this.providers = data.providers
        this.localEnabled = data.localEnabled
        this.loaded = true
      } finally {
        this.loading = false
      }
    },
    async saveProvider(type, values) {
      this.saving = true
      try {
        const { data } = await api.put(`/login-providers/${encodeURIComponent(type)}`, values)
        this.providers = this.providers.map((provider) => provider.type === type ? data : provider)
        return data
      } finally {
        this.saving = false
      }
    }
  }
})
