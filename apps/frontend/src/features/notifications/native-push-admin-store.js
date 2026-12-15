import { defineStore } from 'pinia'
import { api } from 'src/boot/axios'

const basePath = '/notifications/native-push'

export const useNativePushAdminStore = defineStore('native-push-admin', {
  state: () => ({ status: null, loading: false, loadFailed: false, testing: false, saving: false }),
  actions: {
    async load() {
      this.loading = true
      this.loadFailed = false
      try {
        const { data } = await api.get(`${basePath}/status`)
        this.status = data
      } catch {
        this.status = null
        this.loadFailed = true
      } finally {
        this.loading = false
      }
    },
    async save(settings, file) {
      if (this.loading || this.testing || this.saving) return false
      this.saving = true
      try {
        const body = new FormData()
        body.set('settings', JSON.stringify(settings))
        if (file) body.set('file', file)
        const { data } = await api.put(`${basePath}/settings`, body)
        this.status = data
        this.loadFailed = false
        return true
      } finally {
        this.saving = false
      }
    },
    async sendTest() {
      if (this.loading || this.testing || this.saving || !this.status?.enabled || !this.status.configured
        || this.status.registeredDevices < 1) return null
      this.testing = true
      try {
        const { data } = await api.post(`${basePath}/test`)
        return data
      } finally {
        await this.load()
        this.testing = false
      }
    }
  }
})
