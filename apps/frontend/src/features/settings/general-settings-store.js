import { defineStore } from 'pinia'
import { api } from 'src/boot/axios'
import { useAuthStore } from 'stores/auth'

export const useGeneralSettingsStore = defineStore('general-settings', {
  state: () => ({
    publicBaseUrl: null, effectivePublicBaseUrl: '', publicUrlSource: 'automatic',
    modelTrustEnabled: true, publicModelSwitch: 'warn', sessionTrustOnSwitch: 'private', hideSessionTrust: false,
    integratedComputerEnabled: false, integratedComputerStatus: 'missing', integratedComputerIdleMinutes: 30,
    personalComputersAllowed: true,
    agentAutoUpdateEnabled: false, backgroundCompactionEnabled: true, warnChatInteractivePreview: false,
    warnFileHtmlPreview: true, debugStorageBudgetMb: null, loading: false, loaded: false, loadFailed: false, saving: false
  }),
  actions: {
    applySettings(data) {
      Object.assign(this, data, { loaded: true })
      Object.assign(useAuthStore(), {
        modelTrustEnabled: this.modelTrustEnabled,
        publicModelSwitch: this.publicModelSwitch,
        sessionTrustOnSwitch: this.sessionTrustOnSwitch,
        hideSessionTrust: this.hideSessionTrust,
        warnChatInteractivePreview: this.warnChatInteractivePreview,
        warnFileHtmlPreview: this.warnFileHtmlPreview
      })
    },
    async fetchSettings() {
      this.loading = true
      this.loadFailed = false
      try {
        const { data } = await api.get('/general-settings')
        this.applySettings(data)
        return data
      } catch (error) {
        this.loadFailed = true
        throw error
      } finally { this.loading = false }
    },
    async saveSettings(values) {
      this.saving = true
      try {
        const { data } = await api.put('/general-settings', { ...values, ...(Object.hasOwn(values, 'publicBaseUrl') ? { publicBaseUrl: values.publicBaseUrl || null } : {}) })
        this.applySettings(data)
        return data
      } finally { this.saving = false }
    }
  }
})
