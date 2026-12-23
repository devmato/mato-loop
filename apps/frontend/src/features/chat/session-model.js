import { useAuthStore } from 'stores/auth'
import { isModelPresent } from '../providers/models'

function modelChoices(session, providers, agentId) {
  const override = session?.sessionProfile?.agentModels?.[agentId] || {}
  const defaults = providers.modelDefaults
  const profileOverride = defaults?.profileModels?.[agentId] || {}
  const models = providers.availableModels || providers.models
  const choices = [override, session || {}, profileOverride, { modelId: defaults?.defaultModelId, reasoningEffort: defaults?.reasoningEffort }]
  const retired = (choice) => Boolean(choice.modelId && !models.some((model) =>
    model.id === choice.modelId && model.enabled && isModelPresent(model)))
  const index = choices.findIndex((choice) => choice.modelId && !retired(choice))
  const modelId = index === -1 ? null : choices[index].modelId
  return { choices, index, modelId, retired, models }
}

export function modelSwitchPolicy(session, providers, agentId = session?.agentProfileId) {
  const auth = useAuthStore()
  const options = providers.selectionOptions(true)
  const trust = (context, profile) => {
    const { modelId } = modelChoices(context, providers, profile)
    return options.find(option => option.value === modelId && !option.disable)?.trustLevel
  }
  const current = trust(session, agentId)
  const privateOnly = auth.modelTrustEnabled && auth.publicModelSwitch === 'block' && (
    session?.trustLevel === 'private' || current === 'private'
    || (agentId !== session?.agentProfileId && trust(session, session?.agentProfileId) === 'private')
  )
  return {
    options: privateOnly ? options.filter(option => option.trustLevel === 'private') : options,
    blocked: (context, profile) => privateOnly && trust(context, profile) === 'public',
    transition(context, profile) {
      const target = trust(context, profile)
      if (!auth.modelTrustEnabled || !current || !target || current === target) return {}
      const adapt = auth.sessionTrustOnSwitch === 'follow' || (auth.sessionTrustOnSwitch === 'private' && target === 'private')
      return {
        warn: target === 'public' && auth.publicModelSwitch === 'warn',
        trustLevel: adapt ? target : null
      }
    }
  }
}

export function sessionModel(session, providers, agentId = session?.agentProfileId) {
  const { choices, index, modelId, retired, models } = modelChoices(session, providers, agentId)
  const option = providers.selectionOptions(true).find((item) => item.value === modelId && !item.disable)
  if (option?.trustLevel === 'public' && useAuthStore().modelTrustEnabled) {
    const fallback = index >= 2 || choices.slice(0, index).some(retired)
    const reselect = session?.sessionProfile?.modelReselectionAgentIds?.includes(agentId)
    const privateOnly = modelSwitchPolicy(session, providers, agentId).blocked(session, agentId)
    if (privateOnly || reselect || (session?.trustLevel === 'private' && fallback)) {
      const modelSelectionError = privateOnly ? 'session.privateModelRequired' : 'session.modelSelectionRequired'
      return { modelId: null, reasoningEffort: null, modelSelectionError }
    }
  }
  const effortIndex = choices.findIndex((choice) => choice.reasoningEffort && !retired(choice))
  let reasoningEffort = effortIndex === -1 ? null : choices[effortIndex].reasoningEffort
  if (effortIndex >= 2 && !models.find((model) => model.id === modelId)?.reasoningEfforts?.includes(reasoningEffort)) reasoningEffort = null
  return { modelId, reasoningEffort }
}
