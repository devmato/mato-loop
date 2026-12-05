import { defineStore } from 'pinia'
import { markRaw } from 'vue'
import { api } from 'src/boot/axios'
import { queueRefresh } from 'src/utils/queued-refresh'

export const useHomeStore = defineStore('home', {
  state: () => ({ sessions: [], displayed: false, visitReady: false, visit: 0, loading: false, loaded: false, stale: false, loadFailed: false, loadRequest: null, revision: 0, invalidatedRevision: 0 }),
  actions: {
    async beginVisit(config) {
      const visit = ++this.visit
      this.displayed = true
      this.visitReady = false
      await this.load(config)
      while (this.loadRequest) await this.loadRequest
      if (this.displayed && this.visit === visit) this.visitReady = true
    },
    endVisit() {
      this.displayed = false
      this.visitReady = false
      this.visit += 1
    },
    invalidate() {
      this.stale = true
      this.invalidatedRevision = ++this.revision
      this.loading = false
    },
    applyReadStatus(changes) {
      const unread = new Map(changes.filter(change => typeof change.summary?.hasUnreadMessages === 'boolean')
        .map(change => [change.sessionId, change.summary.hasUnreadMessages]))
      if (unread.size) this.sessions = this.sessions.map(session => unread.has(session.id)
        && unread.get(session.id) !== session.hasUnreadMessages
        ? { ...session, hasUnreadMessages: unread.get(session.id) } : session)
    },
    removeSessions({ id, projectId }) {
      this.invalidate()
      this.sessions = this.sessions.filter((session) => id ? session.id !== id : session.projectId !== projectId)
      if (this.displayed) void this.load({ suppressErrorToast: true }).catch(() => {})
    },
    ensureLoaded() {
      if (this.stale) return this.load()
      if (this.loadRequest) return this.loadRequest
      if (!this.loaded) return this.load()
    },
    async load(config = {}) {
      const request = queueRefresh(this, config, async (revision) => {
        this.loading = true
        this.loadFailed = false
        try {
          const visit = this.visit
          const retainOrder = this.displayed && this.visitReady
          const retainedIds = retainOrder ? this.sessions.map((session) => session.id) : []
          const { data } = await api.post('/sessions/home', { retainedIds }, config)
          // A queued refresh should not delay the first list, unless the response was invalidated.
          const firstList = this.displayed && !this.visitReady && visit === this.visit
          if (revision !== this.revision && (!firstList || revision < this.invalidatedRevision)) return
          const incoming = new Map(data.items.map((session) => [session.id, session]))
          const retained = new Set(retainedIds)
          this.sessions = retainOrder
            ? [...retainedIds.filter((id) => incoming.has(id)), ...data.items.map((session) => session.id).filter((id) => !retained.has(id))].map((id) => incoming.get(id))
            : data.items
          this.loaded = true
          this.stale = false
          if (this.displayed) this.visitReady = true
        } catch (error) {
          if (revision === this.revision) this.loadFailed = true
          throw error
        } finally {
          if (revision === this.revision) this.loading = false
        }
      })
      this.loadRequest = markRaw(request)
      try {
        await request
      } finally {
        if (this.loadRequest === request) this.loadRequest = null
      }
    }
  }
})
