import { normalizeModelCapabilities } from 'src/features/providers/models'

export const REASONING_EFFORT_OPTIONS = Object.freeze([
  { label: 'Providerstandard', value: null },
  { label: 'Aus', value: 'none' },
  { label: 'Minimal', value: 'minimal' },
  { label: 'Niedrig', value: 'low' },
  { label: 'Mittel', value: 'medium' },
  { label: 'Hoch', value: 'high' },
  { label: 'Sehr hoch', value: 'xhigh' },
  { label: 'Maximum', value: 'max' },
  { label: 'Ultra', value: 'ultra' }
])

export function reasoningEffortLabel(value) {
  return REASONING_EFFORT_OPTIONS.find((option) => option.value === value)?.label || 'Providerstandard'
}

export function modelReasoningEffortOptions(model) {
  const supported = new Set(Array.isArray(model?.reasoningEfforts) ? model.reasoningEfforts : [])
  if (!supported.size) return []
  return [
    {
      label: `Modellstandard (${reasoningEffortLabel(model?.reasoningEffort)})`,
      value: null
    },
    ...REASONING_EFFORT_OPTIONS.filter((option) => supported.has(option.value))
  ]
}

export const DEFAULT_MODEL_RUNTIME = Object.freeze({
  capabilities: Object.freeze(['chat']),
  inputModalities: Object.freeze(['text']),
  contextWindowTokens: 128000,
  discoveredContextWindowTokens: null,
  recommendedContextWindowTokens: null,
  contextWindowMode: 'custom',
  contextWindowSource: 'override',
  maxOutputTokens: null,
  discoveredMaxOutputTokens: null,
  charactersPerToken: 4,
  supportsTools: true,
  supportsParallelToolCalls: true,
  supportsStreaming: true,
  supportsImageInput: false,
  trustLevel: null,
  pseudonymizationEnabled: null,
  memoryPolicy: 'inherit',
  reasoningSummary: false,
  reasoningFallback: null,
  reasoningEffort: null
})

function modelValue(model, camelKey, snakeKey) {
  if (model?.[camelKey] !== undefined) return model[camelKey]
  if (model?.[snakeKey] !== undefined) return model[snakeKey]
  if (model?.config?.[camelKey] !== undefined) return model.config[camelKey]
  if (model?.config?.[snakeKey] !== undefined) return model.config[snakeKey]
  return DEFAULT_MODEL_RUNTIME[camelKey]
}

const INPUT_MODALITIES = new Set(['text', 'image', 'audio', 'video', 'pdf', 'office'])

function modelInputModalities(model) {
  const value = model?.inputModalities
    ?? model?.config?.inputModalities
    ?? model?.config?.input_modalities
  if (Array.isArray(value)) {
    return [...new Set(value.filter((modality) => INPUT_MODALITIES.has(modality)))]
  }
  return modelValue(model, 'supportsImageInput', 'supports_image_input')
    ? ['text', 'image']
    : ['text']
}

export function modelRuntimeForm(model) {
  const inputModalities = modelInputModalities(model)
  return {
    capabilities: normalizeModelCapabilities(model?.capabilities),
    inputModalities,
    contextWindowTokens: modelValue(model, 'contextWindowTokens', 'context_window_tokens'),
    discoveredContextWindowTokens: modelValue(
      model,
      'discoveredContextWindowTokens',
      'discovered_context_window_tokens'
    ),
    recommendedContextWindowTokens: model?.recommendedContextWindowTokens ?? null,
    contextWindowMode: model?.contextWindowMode ?? model?.context_window_mode
      ?? (modelValue(model, 'useDiscoveredContextWindow', 'use_discovered_context_window') ? 'recommended' : 'custom'),
    contextWindowSource: modelValue(model, 'contextWindowSource', 'context_window_source'),
    maxOutputTokens: modelValue(model, 'maxOutputTokens', 'max_output_tokens'),
    discoveredMaxOutputTokens: model?.discoveredMaxOutputTokens ?? model?.discovered_max_output_tokens ?? null,
    charactersPerToken: modelValue(model, 'charactersPerToken', 'characters_per_token'),
    supportsTools: modelValue(model, 'supportsTools', 'supports_tools'),
    supportsParallelToolCalls: modelValue(model, 'supportsParallelToolCalls', 'supports_parallel_tool_calls'),
    supportsStreaming: modelValue(model, 'supportsStreaming', 'supports_streaming'),
    supportsImageInput: inputModalities.includes('image'),
    trustLevel: modelValue(model, 'trustLevel', 'trust_level'),
    pseudonymizationEnabled: modelValue(model, 'pseudonymizationEnabled', 'pseudonymization_enabled'),
    memoryPolicy: modelValue(model, 'memoryPolicy', 'memory_policy'),
    reasoningSummary: modelValue(model, 'reasoningSummary', 'reasoning_summary'),
    reasoningFallback: model?.reasoningFallback
      ? { efforts: [...model.reasoningFallback.efforts], default: model.reasoningFallback.default ?? null }
      : null,
    reasoningEffort: model && Object.hasOwn(model, 'configuredReasoningEffort')
      ? model.configuredReasoningEffort : modelValue(model, 'reasoningEffort', 'reasoning_effort')
  }
}

export function effectiveContextWindow(form) {
  if (form.contextWindowMode === 'custom') return form.contextWindowTokens
  const maximum = form.discoveredContextWindowTokens
  const recommended = form.recommendedContextWindowTokens
  if (form.contextWindowMode === 'recommended' && recommended != null) {
    return Math.min(recommended, maximum ?? recommended)
  }
  return maximum ?? form.contextWindowTokens
}

export function modelRuntimePayload(form) {
  const privacy = {
    trust_level: form.trustLevel || null,
    pseudonymization_enabled: form.pseudonymizationEnabled ?? null
  }
  if (form.capabilities?.includes('decision')) {
    return {
      ...privacy,
      capabilities: ['decision'],
      supports_tools: false,
      supports_parallel_tool_calls: false,
      supports_streaming: false,
      reasoning_summary: false,
      reasoning_effort: null
    }
  }
  const supportsImageInput = Array.isArray(form.inputModalities)
    ? form.inputModalities.includes('image')
    : Boolean(form.supportsImageInput)
  return {
    capabilities: normalizeModelCapabilities(form.capabilities),
    input_modalities: Array.isArray(form.inputModalities)
      ? [...new Set(form.inputModalities.filter((modality) => INPUT_MODALITIES.has(modality)))]
      : supportsImageInput ? ['text', 'image'] : ['text'],
    context_window_tokens: Number(form.contextWindowTokens),
    context_window_mode: form.contextWindowMode || 'custom',
    max_output_tokens: form.maxOutputTokens == null ? null : Number(form.maxOutputTokens),
    characters_per_token: Number(form.charactersPerToken),
    supports_tools: Boolean(form.supportsTools),
    supports_parallel_tool_calls: Boolean(form.supportsTools && form.supportsParallelToolCalls),
    supports_streaming: Boolean(form.supportsStreaming),
    supports_image_input: supportsImageInput,
    ...privacy,
    memory_policy: form.memoryPolicy || 'inherit',
    reasoning_summary: Boolean(form.reasoningSummary),
    reasoning_fallback: form.capabilities?.includes('chat') ? form.reasoningFallback ?? null : null,
    reasoning_effort: form.reasoningEffort || null
  }
}
