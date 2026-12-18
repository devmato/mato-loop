<template>
  <AppSelect
    :model-value="target?.model_id ?? null"
    :class="{ 'provider-form-section': isDecision }"
    outlined emit-value map-options lazy-rules
    :label="label"
    :options="options"
    :display-value="target?.model_id && !selected ? 'Modell nicht verfügbar' : undefined"
    :hint="!options.length ? emptyHint : undefined"
    :rules="[() => Boolean(selected) || selectionHint]"
    @update:model-value="selectModel"
  />
  <AppSelect
    v-if="!isDecision"
    :model-value="target?.reasoning_effort ?? null"
    outlined emit-value map-options lazy-rules
    :label="requiresTools ? `Reasoning-Stufe · ${label}` : 'Reasoning-Stufe'"
    :options="reasoningOptions"
    :disable="!selected || !reasoningOptions.length"
    :rules="[value => !value || selected?.reasoningEfforts?.includes(value) || 'Wähle eine unterstützte Stufe aus.']"
    @update:model-value="target = { ...target, reasoning_effort: $event }"
  />
</template>

<script setup>
import { computed, watch } from 'vue'
import AppSelect from 'src/shared/ui/AppSelect.vue'
import { useProviderStore } from 'stores/providers'
import { modelReasoningEffortOptions } from './model-runtime'
import { modelCapabilityLabel, modelOption, modelSupportsCapability } from './models'

const target = defineModel({ type: Object, default: null })
const props = defineProps({ label: { type: String, required: true }, requiresTools: Boolean })
const providers = useProviderStore()
const targets = computed(() => props.requiresTools
  ? providers.directChatTargets.filter(({ model }) => model.supportsTools === true)
  : providers.adaptiveTargets)
const options = computed(() => targets.value.map(({ model, provider }) => {
  const option = modelOption(model, provider)
  if (modelSupportsCapability(model, 'decision')) option.description = modelCapabilityLabel('decision')
  return option
}))
const selectionHint = computed(() => props.requiresTools
  ? 'Wähle ein verfügbares Chatmodell aus.'
  : 'Wähle ein verfügbares Chat- oder Entscheidungsmodell aus.')
const emptyHint = computed(() => props.requiresTools
  ? 'Aktiviere zuerst ein direktes Chatmodell mit Tool-Unterstützung.'
  : 'Aktiviere zuerst ein direktes Chat- oder Entscheidungsmodell.')
const selected = computed(() => targetModel(target.value?.model_id))
const isDecision = computed(() => modelSupportsCapability(selected.value, 'decision'))
watch(isDecision, (decision) => {
  if (decision && target.value.reasoning_effort) target.value = { ...target.value, reasoning_effort: null }
}, { immediate: true })
const reasoningOptions = computed(() => {
  const choices = modelReasoningEffortOptions(selected.value)
  if (!choices.length && target.value?.reasoning_effort) return [{ label: 'Modellstandard', value: null }]
  return choices
})

function targetModel(id) {
  return targets.value.find(({ model }) => model.id === id)?.model
}

function selectModel(id) {
  const model = targetModel(id)
  const effort = target.value?.reasoning_effort
  target.value = { model_id: id, reasoning_effort: model?.reasoningEfforts?.includes(effort) ? effort : null }
}
</script>
