import { defineStore } from 'pinia'
import { markRaw } from 'vue'
import { api } from 'src/boot/axios'
import { reorderedTabs } from 'src/shared/ui/useTabReorder'
import { queueRefresh } from 'src/utils/queued-refresh'
import { useUserPreferencesStore } from 'src/features/settings/user-preferences-store'
import { equalJson } from 'src/utils/api-snapshot'
import { useAutomationStore } from 'stores/automations'
import { useWorkspaceStore } from 'stores/workspace'
import { mergeSessionSummary } from './state'

export const sessionTabKey = (sessionId, projectId = null) => sessionId || `draft:${projectId || 'standalone'}`
export const sessionTabTarget = (tab) => ({
  name: 'chat',
  query: {
    ...(tab.projectId ? { project: tab.projectId } : {}),
    ...(tab.sessionId ? { session: tab.sessionId } : { new: '1' })
  }
})

const hasDirtyControlCenter = () => useAutomationStore().dirty || useWorkspaceStore().hasDirtyEditors
const usageKey = owner => `matoloop:tab-project-usage:${owner}`

function readProjectUsage(owner) {
  try {
    const usage = JSON.parse(window.localStorage.getItem(usageKey(owner)) || '{}')
    return Object.fromEntries(Object.entries(usage).filter(([, time]) => Number.isSafeInteger(time) && time > 0))
  } catch { return {} }
}

export const useSessionTabsStore = defineStore('session-tabs', {
  state: () => ({ items: [], summaries: {}, summaryVersions: {}, summaryRevision: 0, readingPositions: {}, owner: null, loaded: false, loading: false, loadRequest: null, queuedWorkspaceRefresh: null,
    projectUsage: {},
    followLatestRequest: null, lastVisitedKey: null, visitClock: 0, controlCenterOpen: false, deferredControlCenterClose: false, confirmed: { sessionTabs: [], controlCenterOpen: false }, pending: null, saving: null, revision: 0, generation: 0 }),
  actions: {
    async setOwner(owner) {
      if (this.owner === owner) return
      const generation = this.generation + 1, summaryRevision = this.summaryRevision + 1
      this.$reset()
      this.generation = generation
      this.summaryRevision = summaryRevision
      this.owner = owner
      if (owner) {
        this.projectUsage = readProjectUsage(owner)
        await this.fetchWorkspace()
      }
    },
    rememberProjects(tabs) {
      // The server only retains usage for open tabs. Keep timestamps, never titles or drafts.
      let changed = false
      for (const { projectId, lastUsedAt } of tabs) {
        if (!projectId || !lastUsedAt || lastUsedAt <= (this.projectUsage[projectId] || 0)) continue
        this.projectUsage[projectId] = lastUsedAt
        changed = true
      }
      if (!changed || !this.owner) return
      try {
        window.localStorage.setItem(usageKey(this.owner), JSON.stringify(this.projectUsage))
      } catch { /* The in-memory order still works without browser storage. */ }
    },
    fetchWorkspace(config) {
      if (!this.owner) return Promise.resolve()
      if (this.saving) return this.refreshWorkspace(config)
      if (this.loadRequest) return this.loadRequest
      const generation = this.generation, revision = this.revision
      this.loading = true
      const request = (async () => { try {
        const { data } = await (config ? api.get('/users/me/workspace-state', config) : api.get('/users/me/workspace-state'))
        if (generation !== this.generation || revision !== this.revision) return
        this.applyWorkspace(data)
        this.confirmed = data
        this.loaded = true
      } finally { if (generation === this.generation) { this.loading = false; this.loadRequest = null } }
      })()
      this.loadRequest = markRaw(request)
      return request
    },
    refreshWorkspace(config) {
      if (!this.owner) return Promise.resolve()
      if (this.queuedWorkspaceRefresh) return this.queuedWorkspaceRefresh
      if (!this.saving && !this.loadRequest) return this.fetchWorkspace(config)
      const generation = this.generation
      const request = (async () => {
        // An in-flight response may have been taken before the invalidation.
        while (generation === this.generation && (this.saving || this.loadRequest)) {
          await (this.saving || this.loadRequest).catch(() => {})
        }
        if (generation !== this.generation) return
        this.queuedWorkspaceRefresh = null
        return this.fetchWorkspace(config)
      })()
      this.queuedWorkspaceRefresh = markRaw(request)
      return request
    },
    applyWorkspace(data) {
      const localUsage = new Map(this.items.map(tab => [tab.key, tab.lastUsedAt ?? 0]))
      const items = (data.sessionTabs || []).map((tab, index) => {
        const key = sessionTabKey(tab.sessionId, tab.projectId)
        // Older workspaces only have their saved list order.
        return { ...tab, key, addedAt: tab.addedAt || index + 1, lastUsedAt: Math.max(tab.lastUsedAt ?? 0, localUsage.get(key) ?? 0) }
      })
      if (!equalJson(this.items, items)) this.items = items
      this.rememberProjects(items)
      const open = data.controlCenterOpen === true
      this.deferredControlCenterClose = !open && this.controlCenterOpen && hasDirtyControlCenter()
      if (!this.deferredControlCenterClose) this.controlCenterOpen = open
    },
    applyDeferredControlCenterClose() {
      if (!this.deferredControlCenterClose || hasDirtyControlCenter()) return
      this.deferredControlCenterClose = false
      this.controlCenterOpen = false
    },
    updateSessionMetadata(id, patch) {
      // Background tabs can be absent from every sidebar list.
      const tab = this.items.find(tab => tab.sessionId === id)
      if (!tab) return
      if (patch.title) tab.title = patch.title
      if (Object.hasOwn(patch, 'projectId')) tab.projectId = patch.projectId
      const metadata = this.summaries[id] ? patch : { id, title: tab.title, projectId: tab.projectId, ...patch }
      this.applySummaryUpdates([id], { [id]: metadata })
    },
    applySummaryUpdates(ids, summaries) {
      let next = this.summaries
      for (const id of ids) {
        // An equal targeted response must still supersede an older in-flight refresh.
        this.summaryVersions[id] = (this.summaryVersions[id] || 0) + 1
        const previous = next[id]
        const summary = previous && summaries[id] ? mergeSessionSummary(previous, summaries[id]) : summaries[id]
        if (previous === summary) continue
        if (next === this.summaries) next = { ...next }
        if (summary) next[id] = summary
        else delete next[id]
      }
      if (next !== this.summaries) this.summaries = next
    },
    refreshSummaries(onStatus) {
      return queueRefresh(this, {}, async revision => {
        const ids = this.items.map(tab => tab.sessionId).filter(Boolean)
        if (!this.owner || !ids.length) { this.summaries = {}; return }
        const params = new URLSearchParams({ pageSize: '100', includeArchived: 'true', view: 'status' })
        const versions = { ...this.summaryVersions }
        const unchanged = id => (versions[id] || 0) === (this.summaryVersions[id] || 0)
        ids.forEach(id => params.append('sessionIds', id))
        let data
        try {
          ({ data } = await api.get('/sessions', { params }))
        } catch (error) {
          if (revision === this.summaryRevision) onStatus?.(ids.filter(unchanged), error)
          throw error
        }
        if (revision === this.summaryRevision) {
          const next = Object.fromEntries((data.items || []).map(item => {
            const previous = this.summaries[item.id]
            return [item.id, previous ? mergeSessionSummary(previous, item) : item]
          }))
          for (const id of ids) {
            if (unchanged(id)) continue
            if (this.summaries[id]) next[id] = this.summaries[id]
            else delete next[id]
          }
          if (!equalJson(this.summaries, next)) this.summaries = next
          onStatus?.(ids.filter(id => unchanged(id) && !next[id]))
        }
      }, 'summaryRevision')
    },
    saveWorkspace(patch) {
      if (!this.owner || !this.loaded) return Promise.resolve()
      this.revision += 1
      const pending = { ...this.pending, ...patch }
      if (patch.sessionTabs) {
        // A structural save already includes the latest local usage.
        delete pending.sessionTabUsage
      } else if (patch.sessionTabUsage) {
        const usage = new Map((this.pending?.sessionTabUsage || []).map(tab => [sessionTabKey(tab.sessionId, tab.projectId), tab]))
        for (const tab of patch.sessionTabUsage) usage.set(sessionTabKey(tab.sessionId, tab.projectId), tab)
        pending.sessionTabUsage = [...usage.values()]
      }
      this.pending = pending
      if (this.saving) return this.saving
      const generation = this.generation
      const request = Promise.resolve().then(async () => {
        try {
          while (this.generation === generation && this.pending) {
            const next = this.pending
            this.pending = null
            const { data } = await api.put('/users/me/workspace-state', next)
            if (this.generation !== generation) return
            this.confirmed = data
          }
          if (this.generation === generation) this.applyWorkspace(this.confirmed)
        } catch (error) {
          if (this.generation === generation) { this.pending = null; this.applyWorkspace(this.confirmed) }
          throw error
        } finally { if (this.generation === generation) this.saving = null }
      })
      this.saving = markRaw(request)
      return request
    },
    persistTabs() {
      const sessionTabs = this.items.map(({ sessionId, projectId, title, preview, addedAt, lastUsedAt }) => ({ sessionId, projectId, title, preview, addedAt, lastUsedAt }))
      void this.saveWorkspace({ sessionTabs }).catch(() => {})
    },
    async setControlCenterOpen(open) {
      const generation = this.generation
      if (this.owner && !this.loaded) await this.fetchWorkspace()
      if (generation !== this.generation) return
      if (open === this.controlCenterOpen && !this.deferredControlCenterClose) return
      this.deferredControlCenterClose = false
      this.controlCenterOpen = open
      return this.saveWorkspace({ controlCenterOpen: open })
    },
    visit(context, { keep = false } = {}) {
      const key = sessionTabKey(context.id, context.projectId)
      const limit = useUserPreferencesStore().sessionTabsLimit
      const existing = this.items.find(tab => tab.key === key)
      const markUsed = key !== this.lastVisitedKey || !existing
      if (markUsed) {
        this.lastVisitedKey = key
        this.visitClock = Math.max(Date.now(), this.visitClock + 1)
      }
      if (existing) {
        const title = context.title || 'Neue Session'
        const projectId = context.projectId || null
        const promoted = keep && existing.preview
        Object.assign(existing, { title, projectId, preview: existing.preview && !keep })
        if (markUsed) existing.lastUsedAt = Math.max(existing.lastUsedAt ?? 0, this.visitClock)
        this.rememberProjects([existing])
        if (promoted) this.persistTabs()
        else if (markUsed) {
          const { sessionId, projectId, lastUsedAt } = existing
          void this.saveWorkspace({ sessionTabUsage: [{ sessionId, projectId, lastUsedAt }] }).catch(() => {})
        }
        return existing
      }
      const tab = {
        key, sessionId: context.id || null, projectId: context.projectId || null,
        title: context.title || 'Neue Session', preview: !keep, addedAt: this.visitClock, lastUsedAt: this.visitClock
      }
      const preview = this.items.findIndex(item => item.preview)
      this.rememberProjects([tab])
      if (preview >= 0 && !keep) {
        delete this.readingPositions[this.items[preview].key]
        this.items.splice(preview, 1, tab)
      } else this.items.push(tab)
      if (this.items.length > limit) {
        const removed = new Set(this.items.filter(item => item.key !== key)
          .sort((a, b) => (a.lastUsedAt ?? 0) - (b.lastUsedAt ?? 0))
          .slice(0, this.items.length - limit).map(item => item.key))
        this.items = this.items.filter(item => !removed.has(item.key))
        for (const key of removed) delete this.readingPositions[key]
      }
      this.persistTabs()
      return tab
    },
    keep(key) {
      const tab = this.items.find(tab => tab.key === key)
      if (tab?.preview) { tab.preview = false; this.persistTabs() }
    },
    attachDraft(sessionId, projectId = null) {
      const draft = this.items.find(tab => tab.key === sessionTabKey(null, projectId))
      if (!draft) return
      if (this.items.some(tab => tab.key === sessionId)) this.close(draft.key)
      else Object.assign(draft, { key: sessionId, sessionId, preview: false })
      this.persistTabs()
    },
    close(key) {
      if (!this.items.some(tab => tab.key === key)) return
      this.items = this.items.filter(tab => tab.key !== key)
      delete this.readingPositions[key]
      this.persistTabs()
    },
    removeProject(projectId, sessionIds = []) {
      const ids = new Set(sessionIds)
      const removed = this.items.filter(tab => tab.projectId === projectId || ids.has(tab.sessionId))
      if (!removed.length) return
      this.items = this.items.filter(tab => !removed.includes(tab))
      for (const tab of removed) delete this.readingPositions[tab.key]
      this.persistTabs()
    },
    reorder(source, target, after = false) {
      const next = reorderedTabs(this.items, source, target, after, tab => tab.key)
      if (next === this.items) return
      this.items = next
      const moved = this.items.find(tab => tab.key === source)
      if (moved) moved.preview = false
      this.persistTabs()
    },
    move(key, offset) {
      const index = this.items.findIndex(tab => tab.key === key)
      const target = this.items[index + offset]
      if (index >= 0 && target) this.reorder(key, target.key, offset > 0)
    }
  }
})
