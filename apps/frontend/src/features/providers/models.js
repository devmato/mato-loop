const unavailableStates = new Set(['missing', 'unavailable'])

export const OPENAI_API_BASE = 'https://api.openai.com/v1'

export function openAIVoiceKind(provider, modelId) {
  const config = provider?.config
  if (provider?.adapterType !== 'openai-compatible'
    || (config?.baseUrl || config?.base_url || '').replace(/\/+$/, '') !== OPENAI_API_BASE
    || !['chat_completions', 'responses'].includes(config.apiType || config.api_type || 'chat_completions')) return null
  const kind = provider.openaiVoiceKinds?.[modelId?.trim()]
  return kind === 'live' || kind === 'realtime' ? kind : null
}

export const adaptiveFields = [
  { key: 'classifier', label: 'Klassifikationsmodell' },
  { key: 'fast', label: 'Schnell' },
  { key: 'thorough', label: 'Gründlich' },
  { key: 'expert', label: 'Experte' }
]

export const internalModelFields = [
  { key: 'asrModelId', label: 'Transkriptionsmodell', capability: 'audio_transcription' },
  { key: 'chatModelId', label: 'Chatmodell', capability: 'chat' },
  { key: 'ttsModelId', label: 'Sprachausgabemodell', capability: 'speech_generation' }
]

export const MODEL_CAPABILITY_OPTIONS = Object.freeze([
  { label: 'Chat', value: 'chat', icon: 'chat' },
  {
    label: 'Entscheidungsmodell', value: 'decision', icon: 'alt_route',
    description: 'Für Modelle wie SystemOne zur Klassifikation in MatoLoop Adaptive. Ersetzt alle anderen Fähigkeiten.'
  },
  { label: 'Echtzeit-Sprache', value: 'realtime_audio', icon: 'record_voice_over' },
  { label: 'Bildgenerierung', value: 'image_generation', icon: 'image' },
  { label: 'Bildbearbeitung', value: 'image_editing', icon: 'edit' },
  { label: 'Videogenerierung', value: 'video_generation', icon: 'videocam' },
  { label: 'Sprachausgabe', value: 'speech_generation', icon: 'record_voice_over' },
  { label: 'Audio und Musik', value: 'audio_generation', icon: 'music_note' },
  { label: 'Transkription', value: 'audio_transcription', icon: 'graphic_eq' }
])

export function normalizeModelCapabilities(capabilities) {
  if (!Array.isArray(capabilities)) return ['chat']
  return [...new Set(capabilities.filter((capability) => typeof capability === 'string'))]
}

export function modelSupportsCapability(model, capability = 'chat') {
  return normalizeModelCapabilities(model?.capabilities).includes(capability)
}

export function modelCanExecuteCapability(model, capability) {
  return modelSupportsCapability(model, capability)
    && (!Array.isArray(model?.executableCapabilities) || model.executableCapabilities.includes(capability))
}

export function modelCapabilityLabel(capability) {
  return MODEL_CAPABILITY_OPTIONS.find((option) => option.value === capability)?.label || capability
}

export function isModelPresent(model) {
  return Boolean(model) && !unavailableStates.has(model.availability)
}

export function isProviderEffective(provider) {
  if (!provider?.enabled) return false
  if (provider.effectiveEnabled === false) return false
  return !['openai-codex', 'anthropic', 'github-copilot', 'azure-speech', 'azure-openai-realtime', 'openai-realtime'].includes(provider.adapterType)
    || provider.hasCredential === true
}

export function isModelEffective(model, provider) {
  if (!model?.enabled || model.effectiveEnabled === false || !isModelPresent(model)) return false
  return isProviderEffective(provider)
}

export function effectiveTrustLevel(model, provider) {
  const trustLevel = model?.effectiveTrustLevel
    ?? model?.effective_trust_level
    ?? model?.trustLevel
    ?? provider?.trustLevel
  return trustLevel === 'private' ? 'private' : 'public'
}

export function modelOption(model, provider, disable = false) {
  const trustLevel = effectiveTrustLevel(model, provider)
  return {
    label: `${model.name || model.modelId} · ${provider?.name || 'Provider'}`,
    primaryLabel: model.name || model.modelId,
    caption: provider?.name || 'Provider',
    value: model.id,
    trustLevel,
    trustIcon: trustLevel === 'private' ? 'lock' : 'public',
    disable
  }
}

export function discoveryState(provider, syncing = false, failed = false) {
  if (syncing) return 'syncing'
  if (failed) return 'failed'
  return provider?.modelsLastSyncedAt ? 'synced' : 'idle'
}
