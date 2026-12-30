import { defineStore } from 'pinia'
import { api } from 'src/boot/axios'

const groupsPath = '/users/groups'

export const useUsersStore = defineStore('users', {
  state: () => ({
    items: [], groups: [], resources: { providers: [], profiles: [], integrations: [] },
    loading: false, loaded: false, loadFailed: false, loadVersion: 0
  }),
  getters: {
    groupsWithMembers: (state) => state.groups.map((group) => ({
      ...group,
      members: state.items.filter((user) => user.groupId === group.id)
    }))
  },
  actions: {
    async fetchAll() {
      const version = ++this.loadVersion
      this.loading = true
      this.loadFailed = false
      try {
        const [{ data: users }, { data: catalog }] = await Promise.all([
          api.get('/users'), api.get(groupsPath)
        ])
        if (version !== this.loadVersion) return
        this.items = users.items
        this.groups = catalog.groups
        this.resources = catalog.resources
        this.loaded = true
      } catch (error) {
        if (version !== this.loadVersion) return
        this.loadFailed = true
        throw error
      } finally {
        if (version === this.loadVersion) this.loading = false
      }
    },
    refreshPendingLoad() {
      // A navigation started before the write may still return the old catalog.
      if (this.loading) void this.fetchAll().catch(() => { /* The page offers a retry. */ })
    },
    async create(payload) {
      const { data } = await api.post('/users', payload)
      this.refreshPendingLoad()
      this.items = [...this.items, data].sort((a, b) => a.username.localeCompare(b.username))
      return data
    },
    async update(id, payload) {
      const { data } = await api.patch(`/users/${id}`, payload)
      this.refreshPendingLoad()
      this.items = this.items.map((user) => user.id === id ? data : user)
      return data
    },
    async resetPassword(id, password) {
      await api.put(`/users/${id}/password`, { password })
    },
    async remove(id) {
      await api.delete(`/users/${id}`)
      this.refreshPendingLoad()
      this.items = this.items.filter((user) => user.id !== id)
    },
    async saveGroup(id, payload, original) {
      const { data } = id
        ? await api.put(`${groupsPath}/${id}`, { ...payload, expected: { name: original.name, permissions: original.permissions } })
        : await api.post(groupsPath, payload)
      this.refreshPendingLoad()
      this.groups = id
        ? this.groups.map((group) => group.id === id ? data : group)
        : [...this.groups, data]
      return data
    },
    async removeGroup(id) {
      await api.delete(`${groupsPath}/${id}`)
      this.refreshPendingLoad()
      this.groups = this.groups.filter((group) => group.id !== id)
    }
  }
})
