import { defineStore } from 'pinia'
import { api } from 'src/boot/axios'
import { useControlCenterStore } from 'src/stores/control-center'

export const useOneDriveStore = defineStore('onedrive', {
  state: () => ({
    accounts: [],
    accountsLoaded: false,
    accountsLoading: false,
    accountsLoadFailed: false,
    changeVersion: 0,
    activeFile: null,
    drafts: {}
  }),
  actions: {
    hasDirtyDraft(sessionId) {
      return Boolean(sessionId && this.drafts[sessionId])
    },
    discardDraft(sessionId) {
      delete this.drafts[sessionId]
    },
    activeFileSnapshot(sessionId) {
      const controlCenter = useControlCenterStore()
      if (!controlCenter.open || controlCenter.activeContentId !== 'onedrive'
        || controlCenter.sessionId !== sessionId || this.activeFile?.sessionId !== sessionId) return null
      return this.activeFile.value
    },
    noteChange() {
      this.changeVersion += 1
    },
    async fetchAccounts({ quiet = false } = {}) {
      this.accountsLoading = true
      this.accountsLoadFailed = false
      try {
        const { data } = await api.get('/integrations/microsoft365', {
          params: { scope: 'personal' },
          suppressErrorToast: quiet
        })
        this.accounts = (data.accounts || []).filter((account) => (
          account.enabled
          && account.authStatus === 'authorized'
          && account.config?.read_files
        ))
        this.accountsLoaded = true
        return this.accounts
      } catch (error) {
        this.accountsLoadFailed = true
        throw error
      } finally {
        this.accountsLoading = false
      }
    },
    async fetchRoots(accountId) {
      const { data } = await api.get(
        `/integrations/microsoft365/${accountId}/onedrive/roots`
      )
      return data.items || []
    },
    async fetchFolders(accountId, path) {
      const { data } = await api.get(
        `/integrations/microsoft365/${accountId}/onedrive/folders`,
        { params: { path }, suppressErrorToast: true }
      )
      return data
    },
    async fetchItems(accountId, parentId, cursor = null) {
      const { data } = await api.get(
        `/integrations/microsoft365/${accountId}/onedrive/items`,
        { params: { parentId, ...(cursor ? { cursor } : {}) } }
      )
      return data
    },
    async fetchContent(accountId, itemId, { pdf = false, quiet = false } = {}) {
      return api.get(
        `/integrations/microsoft365/${accountId}/onedrive/items/${encodeURIComponent(itemId)}/content`,
        { responseType: 'blob', suppressErrorToast: quiet, ...(pdf ? { params: { format: 'pdf' } } : {}) }
      )
    },
    async replace(accountId, item, content, contentType) {
      const data = new FormData()
      data.append('file', new File([content], item.name, { type: contentType }))
      const response = await api.put(
        `/integrations/microsoft365/${accountId}/onedrive/items/${encodeURIComponent(item.id)}/content`,
        data,
        { headers: { 'If-Match': item.etag || '' } }
      )
      return response.data.item
    },
    async upload(accountId, parentId, file) {
      const data = new FormData()
      data.append('parent_id', parentId)
      data.append('file', file, file.name)
      const response = await api.post(
        `/integrations/microsoft365/${accountId}/onedrive/items`,
        data
      )
      return response.data.item
    }
  }
})
