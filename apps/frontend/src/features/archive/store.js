import { defineStore } from 'pinia'
import { api } from 'src/boot/axios'
import { useProjectStore } from 'stores/projects'

const loadState = () => ({ loading: false, loaded: false, failed: false, revision: 0 })

export const useArchiveStore = defineStore('archive', {
  state: () => ({
    projects: [], sessionLists: {}, trashSessionLists: {}, trash: { projects: [], sessions: [] },
    loads: { archive: loadState(), trash: loadState() }
  }),
  actions: {
    removeEntry(mode, kind, id) {
      this.loads[mode].revision += 1
      this.loads[mode].loading = false
      const trash = mode === 'trash'
      const lists = trash ? this.trashSessionLists : this.sessionLists
      if (kind === 'projects') {
        if (trash) this.trash.projects = this.trash.projects.filter((item) => item.id !== id)
        else this.projects = this.projects.filter((item) => item.id !== id)
        delete lists[id]
      } else {
        if (trash) this.trash.sessions = this.trash.sessions.filter((item) => item.id !== id)
        for (const list of Object.values(lists)) list.items = list.items.filter((item) => item.id !== id)
      }
    },
    async load(mode = 'archive', { refreshProjects = false, ...config } = {}) {
      const state = this.loads[mode]
      const revision = ++state.revision
      state.loading = true
      state.failed = false
      try {
        let projects
        if (mode === 'trash') {
          const { data } = await api.get('/trash', config)
          if (revision !== state.revision) return
          this.trash = data
          projects = data.projects
        } else {
          const [{ data }] = await Promise.all([
            useProjectStore().allowed ? api.get('/projects', { ...config, params: { archived: true } }) : { data: { items: [] } },
            this.loadSessions(null, false, config)
          ])
          if (revision !== state.revision) return
          projects = this.projects = data.items
        }
        state.loaded = true
        if (!refreshProjects) return
        const trash = mode === 'trash'
        const lists = trash ? this.trashSessionLists : this.sessionLists
        const results = await Promise.allSettled(projects.filter(({ id }) => lists[id]).map(({ id }) => (
          trash ? this.loadTrashSessions(id, false, config) : this.loadSessions(id, false, config)
        )))
        if (revision === state.revision) state.failed = results.some(({ status }) => status === 'rejected')
      } catch {
        if (revision === state.revision) state.failed = true
      } finally { if (revision === state.revision) state.loading = false }
    },
    async restoreTrash(kind, id) {
      const { data } = await api.post(`/trash/${kind}/${id}/restore`)
      return data
    },
    async loadTrashSessions(projectId, more = false, config = {}) {
      const revision = this.loads.trash.revision
      const list = this.trashSessionLists[projectId]
      const { data } = await api.get(`/trash/projects/${projectId}/sessions`, { ...config, params: {
        ...(more && list?.nextCursor ? { cursor: list.nextCursor } : {})
      } })
      if (revision === this.loads.trash.revision) this.trashSessionLists[projectId] = { ...data, items: more ? [...(list?.items || []), ...data.items] : data.items }
    },
    async loadSessions(projectId = null, more = false, config = {}) {
      const revision = this.loads.archive.revision
      const key = projectId || 'sessions'
      const list = this.sessionLists[key] || { items: [], nextCursor: null }
      const { data } = await api.get('/sessions', { ...config, params: {
        archived: true, pageSize: 20, ...(projectId ? { projectId } : {}),
        ...(more && list.nextCursor ? { cursor: list.nextCursor } : {})
      } })
      if (revision === this.loads.archive.revision) this.sessionLists[key] = { items: more ? [...list.items, ...data.items] : data.items, nextCursor: data.nextCursor }
    }
  }
})
