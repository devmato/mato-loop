<template>
  <AppSelect
    :model-value="target?.model_id ?? null"
    outlined emit-value map-options lazy-rules
    :label="label"
    :options="options"
    :display-value="target?.model_id && !selected ? 'Modell nicht verfügbar' : undefined"
    :hint="!options.length ? emptyHint : undefined"
    :rules="[() => Boolean(selected) || 'Wähle ein verfügbares Chatmodell aus.']"
    @update:model-value="selectModel"
  />
  <AppSelect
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
import { computed } from 'vue'
import AppSelect from 'src/shared/ui/AppSelect.vue'
import { useProviderStore } from 'stores/providers'
import { modelReasoningEffortOptions } from './model-runtime'

const target = defineModel({ type: Object, default: null })
const props = defineProps({ label: { type: String, required: true }, requiresTools: Boolean })
const providers = useProviderStore()
const options = computed(() => providers.adaptiveOptions(props.requiresTools))
const emptyHint = computed(() => props.requiresTools
  ? 'Aktiviere zuerst ein direktes Chatmodell mit Tool-Unterstützung.'
  : 'Aktiviere zuerst ein direktes Chatmodell.')
const selected = computed(() => options.value.some(option => option.value === target.value?.model_id)
  ? providers.adaptiveTargets.find(model => model.id === target.value.model_id) : null)
const reasoningOptions = computed(() => {
  const choices = modelReasoningEffortOptions(selected.value)
  if (!choices.length && target.value?.reasoning_effort) return [{ label: 'Modellstandard', value: null }]
  return choices
})

function selectModel(id) {
  const model = providers.adaptiveTargets.find(item => item.id === id)
  const effort = target.value?.reasoning_effort
  target.value = { model_id: id, reasoning_effort: model?.reasoningEfforts?.includes(effort) ? effort : null }
}
</script>
