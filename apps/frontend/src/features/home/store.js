import { defineStore } from 'pinia'
import { markRaw } from 'vue'
import { api } from 'src/boot/axios'
import { mergeSessionSummary } from 'src/features/chat/state'
import { queueRefresh } from 'src/utils/queued-refresh'

const inFlightPatches = new WeakMap()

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
    applySessionChanges(changes, personalSessionId) {
      const current = new Map(this.sessions.map(session => [session.id, session]))
      const latest = new Map(changes.map(change => [change.sessionId, change]))
      const messageChanges = new Set(changes.filter(change => change.resource === 'messages').map(change => change.sessionId))
      const inFlight = inFlightPatches.get(this)
      let refreshRanking = false
      for (const [id, { resource, summary }] of latest) {
        if (id && id === personalSessionId) continue
        const row = current.get(id)
        if (!id || summary === undefined || (summary && typeof summary.hasUnreadMessages !== 'boolean')) {
          refreshRanking = true
        } else if (summary === null || summary.archived) {
          if (current.delete(id) || inFlight) refreshRanking = true
        } else if (!row) {
          // Scoped summaries don't include Home's activityAt or establish rank.
          refreshRanking ||= resource !== 'session_read' || messageChanges.has(id) || summary.hasUnreadMessages
        } else {
          refreshRanking ||= messageChanges.has(id)
            || (Object.hasOwn(summary, 'updatedAt') && summary.updatedAt !== row.updatedAt)
            || (Object.hasOwn(summary, 'projectId') && summary.projectId !== row.projectId)
            || (Object.hasOwn(summary, 'lastMessageAt') && summary.lastMessageAt !== row.lastMessageAt)
            || (Object.hasOwn(summary, 'lastUserMessageAt') && summary.lastUserMessageAt !== row.lastUserMessageAt)
            // A run can finalize a new response after its last message hint.
            || Boolean(row.activeRunStatus && summary.activeRunStatus === null
              && summary.lastMessageAt > (row.activityAt || '') && summary.lastMessageAt !== summary.lastUserMessageAt)
          const updated = mergeSessionSummary(row, summary)
          if (updated !== row) current.set(id, updated)
        }
        if (summary === null || summary?.archived) inFlight?.set(id, null)
        else if (inFlight && typeof summary?.hasUnreadMessages === 'boolean') {
          // Only overlay status; a ranking response can carry newer metadata.
          const patch = { ...inFlight.get(id), hasUnreadMessages: summary.hasUnreadMessages }
          if (Object.hasOwn(summary, 'activeRunStatus')) patch.activeRunStatus = summary.activeRunStatus
          inFlight.set(id, patch)
        }
      }
      const next = [...current.values()]
      if (next.length !== this.sessions.length || next.some((row, index) => row !== this.sessions[index])) this.sessions = next
      return refreshRanking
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
          const patches = new Map()
          inFlightPatches.set(this, patches)
          const { data } = await api.post('/sessions/home', { retainedIds }, { ...config, params: { view: 'status' } })
          // A queued refresh should not delay the first list, unless the response was invalidated.
          const firstList = this.displayed && !this.visitReady && visit === this.visit
          if (revision !== this.revision && (!firstList || revision < this.invalidatedRevision)) return
          const items = data.items.flatMap(session => {
            const patch = patches.get(session.id)
            return patch === null ? [] : [patch ? mergeSessionSummary(session, patch) : session]
          })
          const incoming = new Map(items.map((session) => [session.id, session]))
          const retained = new Set(retainedIds)
          this.sessions = retainOrder
            ? [...retainedIds.filter((id) => incoming.has(id)), ...items.map((session) => session.id).filter((id) => !retained.has(id))].map((id) => incoming.get(id))
            : items
          this.loaded = true
          this.stale = false
          if (this.displayed) this.visitReady = true
        } catch (error) {
          if (revision === this.revision) this.loadFailed = true
          throw error
        } finally {
          inFlightPatches.delete(this)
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
