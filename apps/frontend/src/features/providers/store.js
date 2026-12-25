import { defineStore } from 'pinia'
import { toRaw } from 'vue'
import { api } from 'src/boot/axios'
import { useAuthStore } from 'stores/auth'
import {
  isModelEffective,
  modelOption,
  modelSupportsCapability
} from 'src/features/providers/models'

function assignProviderPayload(store, payload) {
  if (!payload || !Array.isArray(payload.providers) || !Array.isArray(payload.models)) return
  store.providers = payload.providers
  store.models = payload.models
  store.modelDefaults = payload.modelDefaults || {}
  store.availableProviders = payload.availableProviders ?? payload.providers
  store.availableModels = payload.availableModels ?? payload.models
  if ('personalProvidersEnabled' in payload) {
    store.personalProvidersEnabled = payload.personalProvidersEnabled === true
  }
}

function scopeConfig(scope, config = {}) {
  return { ...config, params: { ...(config.params || {}), scope } }
}

function assignPersonalPolicy(store, policy) {
  store.personalProvidersEnabled = policy?.personalProvidersEnabled === true
  store.personalPolicyLoaded = true
}

function effectiveModelOptions(state, capability = 'chat', requiresTools = false, directOnly = false) {
  const models = state.availableModels || state.models
  const providers = state.availableProviders || state.providers
  return models.flatMap((model) => {
    const provider = providers.find((item) => item.id === model.providerId)
    return isModelEffective(model, provider, state.codex)
      && !(directOnly && provider.adapterType === 'adaptive')
      && modelSupportsCapability(model, capability)
      && (
        capability === 'chat'
        || !Array.isArray(model.executableCapabilities)
        || model.executableCapabilities.includes(capability)
      )
      ? [modelOption(model, provider, requiresTools && (model.supportsTools === false || model.agentAvailable === false))]
      : []
  })
}

function effectiveVisionModelOptions(state) {
  const models = state.availableModels || state.models
  const providers = state.availableProviders || state.providers
  return models.flatMap((model) => {
    const provider = providers.find((item) => item.id === model.providerId)
    return isModelEffective(model, provider, state.codex)
      && modelSupportsCapability(model, 'chat')
      && (Array.isArray(model.inputModalities)
        ? model.inputModalities.includes('image')
        : model.supportsImageInput === true)
      ? [modelOption(model, provider)]
      : []
  })
}

function effectiveVideoModelOptions(state) {
  const models = state.availableModels || state.models
  const providers = state.availableProviders || state.providers
  return models.flatMap((model) => {
    const provider = providers.find((item) => item.id === model.providerId)
    const inputModalities = Array.isArray(model.inputModalities) ? model.inputModalities : []
    const supportsFrames = inputModalities.includes('image') || model.supportsImageInput === true
    const supportsNativeVideo = model.supportsNativeVideoAnalysis ?? (inputModalities.includes('video')
      && provider?.adapterType === 'openai-compatible'
      && (provider.config?.apiType || provider.config?.api_type || 'chat_completions') === 'chat_completions')
    return isModelEffective(model, provider, state.codex)
      && modelSupportsCapability(model, 'chat')
      && (supportsNativeVideo || supportsFrames)
      ? [modelOption(model, provider)]
      : []
  })
}

function effectiveAudioAnalysisModelOptions(state) {
  const models = state.availableModels || state.models
  const providers = state.availableProviders || state.providers
  return models.flatMap((model) => {
    const provider = providers.find((item) => item.id === model.providerId)
    return isModelEffective(model, provider, state.codex)
      && modelSupportsCapability(model, 'chat')
      && model.supportsNativeAudioAnalysis === true
      ? [modelOption(model, provider)]
      : []
  })
}

async function mutateAndRefresh(store, request, scope = store.scope) {
  const response = await request()
  if (store.scope !== scope) return response
  const payload = response?.data
  if (store.scope === 'personal') {
    await store.fetchAll().catch(() => {})
  } else if (payload && Array.isArray(payload.providers) && Array.isArray(payload.models)) {
    store.loadVersion += 1
    store.loading = false
    assignProviderPayload(store, payload)
  } else {
    await store.fetchAll().catch(() => {})
  }
  return response
}

export const useProviderStore = defineStore('providers', {
  state: () => ({
    providers: [],
    models: [],
    modelDefaults: {},
    availableProviders: null,
    availableModels: null,
    scope: 'instance',
    personalProvidersEnabled: false,
    personalPolicyLoaded: false,
    accountQuotas: {},
    loading: false,
    loadVersion: 0,
    lastLoadComplete: false
  }),
  getters: {
    accountQuota: (state) => (providerId) => {
      const entry = state.accountQuotas[providerId]
      return entry && entry.owner === useAuthStore().userId ? entry : null
    },
    modelOptions: (state) => effectiveModelOptions(state),
    virtualTargets: (state) => {
      const personal = state.scope === 'personal'
      const providers = personal ? state.availableProviders || state.providers : state.providers
      const models = personal ? state.availableModels || state.models : state.models
      const byId = new Map(providers.map(provider => [provider.id, provider]))
      return models.flatMap(model => {
        const provider = byId.get(model.providerId)
        return isModelEffective(model, provider) ? [{ model, provider }] : []
      })
    },
    adaptiveTargets: (state) => state.virtualTargets
      .filter(({ model, provider }) => model.adaptiveTarget && provider.adapterType !== 'adaptive'),
    directChatTargets: (state) => state.adaptiveTargets
      .filter(({ model }) => modelSupportsCapability(model, 'chat')),
    capabilityOptions: (state) => (capability) => effectiveModelOptions(state, capability),
    visionModelOptions: (state) => effectiveVisionModelOptions(state),
    videoModelOptions: (state) => effectiveVideoModelOptions(state),
    audioAnalysisModelOptions: (state) => effectiveAudioAnalysisModelOptions(state),
    selectionOptions: (state) => (requiresTools = false, capability = 'chat', directOnly = false) => effectiveModelOptions(state, capability, requiresTools, directOnly)
  },
  actions: {
    async fetchAccountQuota(providerId, { refresh = false } = {}) {
      const owner = useAuthStore().userId
      if (!providerId || !owner) return
      const previous = this.accountQuota(providerId)
      const request = {
        owner, loading: true, data: previous?.data ?? null
      }
      this.accountQuotas[providerId] = request
      let data = null
      try {
        ({ data } = await api.get(`/providers/${providerId}/quota`, { params: { refresh }, suppressErrorToast: true }))
      } catch (error) {
        if (request.data && (!error.response || error.response.status >= 500)) data = { ...request.data, stale: true }
      }
      if (useAuthStore().userId === owner && toRaw(this.accountQuotas[providerId]) === request) {
        this.accountQuotas[providerId] = { owner, data }
      }
    },
    invalidateAccountQuota(providerId) {
      if (providerId) delete this.accountQuotas[providerId]
      else this.accountQuotas = {}
    },
    async fetchPersonalPolicy() {
      try {
        const { data } = await api.get('/providers/personal-policy')
        assignPersonalPolicy(this, data)
        return data
      } catch (error) {
        this.personalPolicyLoaded = false
        throw error
      }
    },
    selectScope(scope) {
      const next = scope === 'personal' ? 'personal' : 'instance'
      if (next === this.scope) return
      this.scope = next
      this.loadVersion += 1
      this.loading = false
      this.lastLoadComplete = false
    },
    async fetchAll() {
      this.loadVersion += 1
      const loadVersion = this.loadVersion
      const scope = this.scope
      this.loading = true
      this.lastLoadComplete = false
      try {
        const policy = scope === 'personal'
          ? (await api.get('/providers/personal-policy')).data
          : null
        if (this.loadVersion !== loadVersion || this.scope !== scope) return
        if (policy) assignPersonalPolicy(this, policy)
        if (scope === 'personal' && !this.personalProvidersEnabled && !useAuthStore().isAdmin) {
          assignProviderPayload(this, { providers: [], models: [] })
          assignPersonalPolicy(this, policy)
          this.lastLoadComplete = true
          return
        }
        const { data } = await api.get('/providers', scopeConfig(scope))
        if (this.loadVersion !== loadVersion || this.scope !== scope) return
        assignProviderPayload(this, data)
        if (policy) assignPersonalPolicy(this, policy)
        this.lastLoadComplete = true
      } finally {
        if (this.loadVersion === loadVersion && this.scope === scope) this.loading = false
      }
    },
    async fetchEffective() {
      this.loadVersion += 1
      const loadVersion = this.loadVersion
      this.loading = true
      this.lastLoadComplete = false
      try {
        const effective = (await api.get('/providers')).data
        if (this.loadVersion !== loadVersion) return
        assignProviderPayload(this, effective)
        this.lastLoadComplete = true
      } finally {
        if (this.loadVersion === loadVersion) this.loading = false
      }
    },
    async createProvider(type, payload) {
      const previousIds = new Set(this.providers.map((provider) => provider.id))
      const { data } = await api.post(`/providers/${type}`, payload, scopeConfig(this.scope))
      assignProviderPayload(this, data)
      await this.fetchAll()
      return data?.providerId
        || data?.provider?.id
        || (data?.id && !Array.isArray(data.providers) ? data.id : null)
        || this.providers.find((provider) => !previousIds.has(provider.id))?.id
        || this.providers.find((provider) => (
          provider.adapterType === type && provider.name === payload.name
          && (provider.config?.baseUrl || provider.config?.base_url) === payload.base_url?.replace(/\/$/, '')
        ))?.id
        || null
    },
    async updateProvider(id, payload) {
      const provider = this.providers.find((item) => item.id === id)
      const type = provider?.adapterType
      const path = ['adaptive', 'internal-realtime'].includes(type) ? `/providers/${id}/${type}` : `/providers/configuration/${id}`
      await api.put(path, payload, scopeConfig(this.scope))
      await this.fetchAll()
    },
    async setProviderEnabled(id, enabled) {
      await mutateAndRefresh(this, () => api.patch(`/providers/configuration/${id}/enabled`, { enabled }, scopeConfig(this.scope)))
    },
    async setProviderPolicy(id, payload) {
      await mutateAndRefresh(this, () => api.patch(
        `/providers/configuration/${id}/policy`, payload, scopeConfig(this.scope)
      ))
    },
    async setPersonalProvidersEnabled(enabled) {
      await api.patch('/providers/personal-enabled', { enabled }, scopeConfig('instance'))
      this.personalProvidersEnabled = enabled
      this.personalPolicyLoaded = true
    },
    async syncModels(id, scope = this.scope, { suppressErrorToast = false } = {}) {
      return (await mutateAndRefresh(this, () => api.post(`/providers/configuration/${id}/models/sync`, null,
        scopeConfig(scope, suppressErrorToast ? { suppressErrorToast: true } : {})), scope))?.data
    },
    async createModel(id, payload) {
      return (await mutateAndRefresh(
        this,
        () => api.post(`/providers/configuration/${id}/models`, payload, scopeConfig(this.scope))
      ))?.data
    },
    async updateModel(id, payload) {
      return (await mutateAndRefresh(
        this,
        () => api.put(`/providers/models/${id}`, payload, scopeConfig(this.scope))
      ))?.data
    },
    async setModelEnabled(id, enabled) {
      await mutateAndRefresh(this, () => api.patch(`/providers/models/${id}/enabled`, { enabled }, scopeConfig(this.scope)))
    },
    async removeModel(id, scope = this.scope) {
      await api.delete(`/providers/models/${id}`, scopeConfig(scope))
      this.models = this.models.filter((model) => model.id !== id)
      if (this.availableModels) this.availableModels = this.availableModels.filter((model) => model.id !== id)
    },
    async testModel(id) {
      return (await api.post(`/providers/models/${id}/test`, null, scopeConfig(this.scope))).data
    },
    async removeProvider(id, scope = this.scope) {
      await api.delete(`/providers/configuration/${id}`, scopeConfig(scope))
      this.invalidateAccountQuota(id)
      this.providers = this.providers.filter((provider) => provider.id !== id)
      this.models = this.models.filter((model) => model.providerId !== id)
      if (this.availableProviders) this.availableProviders = this.availableProviders.filter((provider) => provider.id !== id)
      if (this.availableModels) this.availableModels = this.availableModels.filter((model) => model.providerId !== id)
    },
    async testProvider(id) {
      const provider = this.providers.find((item) => item.id === id)
      const model = this.models.find((item) => (
        item.providerId === id && isModelEffective(item, provider)
        && modelSupportsCapability(item, 'chat')
      ))
      if (!model) return null
      return this.testModel(model.id)
    },
    async startCodexLogin(payload, scope = this.scope) {
      return (await api.post('/providers/codex/login', payload, scopeConfig(scope))).data
    },
    async fetchCodexLogin(loginId, scope = this.scope) {
      return (await api.get(`/providers/codex/login/${loginId}`, scopeConfig(scope))).data
    },
    async refreshAfterCodexLogin(providerId, scope = this.scope) {
      this.invalidateAccountQuota(providerId)
      if (this.scope === scope) await this.fetchAll()
    },
    async logoutCodex(id, scope = this.scope) {
      await api.delete(`/providers/codex/${id}/logout`, scopeConfig(scope))
      this.invalidateAccountQuota(id)
      if (this.scope === scope) {
        this.loadVersion += 1
        this.loading = false
      }
      const disconnect = (provider) => provider.id === id ? { ...provider, hasCredential: false } : provider
      this.providers = this.providers.map(disconnect)
      if (this.availableProviders) this.availableProviders = this.availableProviders.map(disconnect)
    }
  }
})
