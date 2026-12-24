import { defineStore } from 'pinia'
import { api } from 'src/boot/axios'

export const INSTANCE_LIMIT_DEFAULTS = {
  maxUploadMib: 1024,
  maxAttachmentsPerMessage: 8,
  maxMessageUploadMib: 1024,
  userQuotaMib: null,
  maxImagePreviewMib: 5,
  maxEditableTextMib: 1,
  maxIntegrationOverviewCharacters: 4096,
  maxAudioDurationSeconds: 3600,
  maxVideoDurationSeconds: 900,
  maxExtractedCharacters: 5_000_000,
  maxPdfPages: 1000,
  maxWorkbookSheets: 100,
  maxWorkbookCells: 1_000_000,
  maxPresentationSlides: 500,
  maxArchiveEntries: 5000,
  maxArchiveUncompressedMib: 256,
  maxArchiveEntryMib: 64,
  maxArchiveCompressionRatio: 200
}

export const useInstanceLimitsStore = defineStore('instance-limits', {
  state: () => ({
    ...INSTANCE_LIMIT_DEFAULTS,
    loaded: false,
    loading: false,
    loadFailed: false,
    saving: false
  }),
  getters: {
    maxUploadBytes: (state) => state.maxUploadMib * 1024 * 1024,
    maxMessageUploadBytes: (state) => state.maxMessageUploadMib * 1024 * 1024,
    maxImagePreviewBytes: (state) => state.maxImagePreviewMib * 1024 * 1024
  },
  actions: {
    assignSettings(data) {
      for (const key of Object.keys(INSTANCE_LIMIT_DEFAULTS)) {
        if (key === 'userQuotaMib' && data?.[key] === null) {
          this[key] = null
          continue
        }
        if (Number.isFinite(Number(data?.[key]))) this[key] = Number(data[key])
      }
    },
    async fetchSettings() {
      this.loading = true
      this.loadFailed = false
      try {
        const { data } = await api.get('/instance-limits')
        this.assignSettings(data)
        this.loaded = true
        return data
      } catch (error) {
        this.loadFailed = true
        throw error
      } finally {
        this.loading = false
      }
    },
    async saveSettings(settings) {
      this.saving = true
      try {
        const { data } = await api.put('/instance-limits', settings)
        this.assignSettings(data)
        this.loaded = true
        return data
      } finally {
        this.saving = false
      }
    }
  }
})
