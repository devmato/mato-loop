import { defineStore } from 'pinia'
import { api } from 'src/boot/axios'

function initialState() {
  return {
    projectId: null,
    contextVersion: 0,
    models: [],
    modelLoadVersion: 0,
    analysisModelKey: null,
    analysisModelVariant: null,
    executionModelKey: null,
    executionModelVariant: null,
    currentPath: '.',
    pendingFilePath: null,
    fileLoadVersion: 0,
    files: [],
    content: null,
    statuses: [],
    statusLoadVersion: 0,
    plans: [],
    planLoadVersion: 0,
    executions: [],
    executionLoadVersion: 0,
    refreshVersion: 0,
    queuePauseReason: null,
    pending: 0,
    loaded: false,
    loadFailed: false
  }
}

export const useProjectCodingStore = defineStore('project-coding', {
  state: initialState,
  getters: {
    loading: (state) => state.pending > 0
  },
  actions: {
    selectProject(projectId) {
      if (this.projectId === projectId) return
      this.resetProject(projectId)
    },
    resetProject(projectId = this.projectId) {
      const contextVersion = this.contextVersion + 1
      Object.assign(this, initialState(), { projectId, contextVersion })
    },
    async request(callback, { suppressErrorToast = false } = {}) {
      const projectId = this.projectId
      const contextVersion = this.contextVersion
      if (!projectId) return null
      this.pending += 1
      try {
        const result = await callback(projectId, suppressErrorToast ? { suppressErrorToast: true } : undefined)
        return this.projectId === projectId && this.contextVersion === contextVersion ? result : null
      } finally {
        if (this.projectId === projectId && this.contextVersion === contextVersion) {
          this.pending = Math.max(0, this.pending - 1)
        }
      }
    },
    async loadModels(options) {
      const projectId = this.projectId
      const loadVersion = ++this.modelLoadVersion
      const data = await this.request(async (id, config) => (await api.get(`/projects/${id}/coding/models`, config)).data, options)
      if (data && this.projectId === projectId && this.modelLoadVersion === loadVersion) {
        this.models = data.items
        this.analysisModelKey = data.analysisModelKey
        this.analysisModelVariant = data.analysisModelVariant ?? null
        this.executionModelKey = data.executionModelKey
        this.executionModelVariant = data.executionModelVariant ?? null
      }
      return data
    },
    async saveModels(analysisModelKey, analysisModelVariant, executionModelKey, executionModelVariant) {
      const projectId = this.projectId
      const loadVersion = ++this.modelLoadVersion
      const data = await this.request(async (id) => (await api.put(`/projects/${id}/coding/models`, {
        analysisModelKey,
        analysisModelVariant,
        executionModelKey,
        executionModelVariant
      })).data)
      if (data && this.projectId === projectId && this.modelLoadVersion === loadVersion) {
        this.analysisModelKey = data.analysisModelKey
        this.analysisModelVariant = data.analysisModelVariant ?? null
        this.executionModelKey = data.executionModelKey
        this.executionModelVariant = data.executionModelVariant ?? null
      }
      return data
    },
    async loadFiles(path = '.', options) {
      const projectId = this.projectId
      const contextVersion = this.contextVersion
      const loadVersion = ++this.fileLoadVersion
      this.pendingFilePath = path
      try {
        const data = await this.request(async (id, config) => (await api.get(
          `/projects/${id}/coding/files`,
          { ...(config || {}), params: { path } }
        )).data, options)
        if (data && this.projectId === projectId && this.fileLoadVersion === loadVersion) {
          this.currentPath = data.path
          this.files = data.items
          if (!options?.preserveContent) this.content = null
        }
        return data
      } finally {
        if (this.contextVersion === contextVersion && this.fileLoadVersion === loadVersion) this.pendingFilePath = null
      }
    },
    closeFile() {
      this.content = null
    },
    async readFile(path) {
      const projectId = this.projectId
      const data = await this.request(async (id, config) => (await api.get(
        `/projects/${id}/coding/files/content`,
        { ...(config || {}), params: { path } }
      )).data)
      if (data && this.projectId === projectId) this.content = data
      return data
    },
    async loadStatuses(options) {
      const loadVersion = ++this.statusLoadVersion
      const data = await this.request(async (id, config) => (await api.get(`/projects/${id}/coding/files/status`, config)).data, options)
      if (data && this.statusLoadVersion === loadVersion) this.statuses = data.items
      return data
    },
    refreshFiles(options) {
      const path = this.pendingFilePath ?? this.currentPath
      return Promise.all([
        this.loadFiles(path, { ...options, preserveContent: path === this.currentPath }),
        this.loadStatuses(options)
      ])
    },
    async loadPlans(options) {
      const loadVersion = ++this.planLoadVersion
      const data = await this.request(async (id, config) => (await api.get(`/projects/${id}/coding/plans`, config)).data, options)
      if (data && this.planLoadVersion === loadVersion) this.plans = data.items
      return data
    },
    async enqueue(planIds) {
      const projectId = this.projectId
      const loadVersion = ++this.executionLoadVersion
      const data = await this.request(async (id) => (await api.post(
        `/projects/${id}/coding/plans/enqueue`,
        { planIds }
      )).data)
      if (data && this.projectId === projectId && this.executionLoadVersion === loadVersion) {
        this.executions = [...this.executions, ...data.items]
        this.queuePauseReason = data.queuePauseReason
      }
      return data
    },
    async loadExecutions(options) {
      const projectId = this.projectId
      const loadVersion = ++this.executionLoadVersion
      const data = await this.request(async (id, config) => (await api.get(`/projects/${id}/coding/executions`, config)).data, options)
      if (data && this.projectId === projectId && this.executionLoadVersion === loadVersion) {
        this.executions = data.items
        this.queuePauseReason = data.queuePauseReason
      }
      return data
    },
    async changeQueue(callback) {
      const contextVersion = this.contextVersion
      this.executionLoadVersion += 1
      await this.request(callback)
      if (this.contextVersion === contextVersion) return this.loadExecutions()
    },
    pauseQueue() {
      return this.changeQueue((id) => api.post(`/projects/${id}/coding/queue/pause`))
    },
    resumeQueue() {
      return this.changeQueue((id) => api.post(`/projects/${id}/coding/queue/resume`))
    },
    cancelExecution(executionId) {
      return this.changeQueue((id) => api.post(`/projects/${id}/coding/executions/${executionId}/cancel`))
    },
    replyPermission(executionId, response) {
      return this.changeQueue((id) => api.post(
        `/projects/${id}/coding/executions/${executionId}/permission`,
        { response }
      ))
    },
    async refresh({ quiet = false, includeModels = true, includeFiles = true } = {}) {
      const contextVersion = this.contextVersion
      const refreshVersion = ++this.refreshVersion
      const options = quiet ? { suppressErrorToast: true } : undefined
      this.loadFailed = false
      try {
        await Promise.all([
          includeModels ? this.loadModels(options) : null,
          includeFiles ? this.refreshFiles(options) : null,
          this.loadPlans(options),
          this.loadExecutions(options)
        ])
        if (this.contextVersion === contextVersion && this.refreshVersion === refreshVersion) {
          this.loaded = true
        }
      } catch (error) {
        if (this.contextVersion === contextVersion && this.refreshVersion === refreshVersion) {
          this.loadFailed = true
        }
        throw error
      }
    }
  }
})
