import { defineStore } from 'pinia'
import { api } from 'src/boot/axios'

export const useCommandStore = defineStore('commands', {
  state: () => ({ items: [], loaded: false, loading: false, failed: false, sessionId: null, version: 0 }),
  actions: {
    async load(sessionId, force = false) {
      if (sessionId === this.sessionId && (this.loading || (this.loaded && !force))) return
      const version = ++this.version
      if (sessionId !== this.sessionId) { this.items = []; this.loaded = false }
      this.sessionId = sessionId
      this.loading = true
      this.failed = false
      try {
        const { data } = await api.post('/commands/catalog', { session_id: sessionId }, { suppressErrorToast: true })
        if (version !== this.version) return
        if (!Array.isArray(data.items)) throw new Error('Invalid command catalog')
        if (JSON.stringify(this.items) !== JSON.stringify(data.items)) this.items = data.items
        this.loaded = true
      } catch {
        if (version === this.version) this.failed = true
      } finally {
        if (version === this.version) this.loading = false
      }
    }
  }
})
