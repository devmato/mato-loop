import { useAuthStore } from 'stores/auth'

export function privateChatOnly(session) {
  if (session?.trustLevel !== 'private') return false
  const auth = useAuthStore()
  return auth.modelTrustEnabled && auth.blockPublicChatInPrivateSessions
}

export function sessionModel(session, providers, agentId = session?.agentProfileId) {
  const override = session?.sessionProfile?.agentModels?.[agentId] || {}
  const defaults = providers.modelDefaults
  const profileOverride = defaults?.profileModels?.[agentId] || {}
  const models = providers.availableModels || providers.models
  const choices = [override, session || {}, profileOverride, { modelId: defaults?.defaultModelId, reasoningEffort: defaults?.reasoningEffort }]
  const retired = (choice) => Boolean(choice.modelId && !models.some((model) =>
    model.id === choice.modelId && model.enabled && model.availability !== 'missing' && model.availability !== 'unavailable'))
  const index = choices.findIndex((choice) => choice.modelId && !retired(choice))
  const modelId = index === -1 ? null : choices[index].modelId
  const option = providers.selectionOptions(true).find((item) => item.value === modelId && !item.disable)
  const privateHistory = session?.trustLevel === 'private'
  const privateOnly = privateChatOnly(session)
  if (option?.trustLevel === 'public' && (session?.sessionProfile?.modelReselectionAgentIds?.includes(agentId)
    || privateOnly || (privateHistory && (index >= 2 || choices.slice(0, index).some(retired))))) {
    const modelSelectionError = privateOnly ? 'session.privateModelRequired' : 'session.modelSelectionRequired'
    return { modelId: null, reasoningEffort: null, modelSelectionError }
  }
  const effortIndex = choices.findIndex((choice) => choice.reasoningEffort && !retired(choice))
  let reasoningEffort = effortIndex === -1 ? null : choices[effortIndex].reasoningEffort
  if (effortIndex >= 2 && !models.find((model) => model.id === modelId)?.reasoningEfforts?.includes(reasoningEffort)) reasoningEffort = null
  return { modelId, reasoningEffort }
}
