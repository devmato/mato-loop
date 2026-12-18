<template>
  <AppSelect dense
    v-if="modelTrustEnabled"
    :model-value="form.trustLevel ?? 'inherit'"
    outlined hide-bottom-space emit-value map-options
    label="Vertrauenslevel"
    :options="trustLevelOptions"
    :hint="`Effektiv: ${effectiveTrustLevel === 'private' ? 'Privat' : 'Öffentlich'}`"
    @update:model-value="selectTrust"
  />
  <AppSelect dense
    :model-value="form.pseudonymizationEnabled ?? 'inherit'"
    outlined hide-bottom-space emit-value map-options
    label="Schutz von Kennungen und Secrets"
    :options="pseudonymizationOptions"
    :hint="`Effektiv: ${effectivePseudonymizationEnabled ? 'Aktiv' : 'Inaktiv'}. Personen und Orte werden nicht erkannt.`"
    @update:model-value="form.pseudonymizationEnabled = $event === 'inherit' ? null : $event"
  />
</template>

<script setup>
import { computed } from 'vue'
import AppSelect from 'src/shared/ui/AppSelect.vue'

const form = defineModel({ type: Object, required: true })
const props = defineProps({
  providerTrustLevel: { type: String, default: 'public' },
  providerPseudonymizationEnabled: { type: Boolean, default: true },
  modelTrustEnabled: { type: Boolean, default: true }
})
const trustLevelOptions = [
  { label: 'Provider übernehmen', value: 'inherit' },
  { label: 'Öffentlich', value: 'public' },
  { label: 'Privat', value: 'private' }
]
const pseudonymizationOptions = [
  { label: 'Provider übernehmen', value: 'inherit' },
  { label: 'Aktiv', value: true },
  { label: 'Inaktiv', value: false }
]
const effectiveTrustLevel = computed(() => form.value.trustLevel ?? props.providerTrustLevel)
const effectivePseudonymizationEnabled = computed(() => (
  form.value.pseudonymizationEnabled ?? props.providerPseudonymizationEnabled
))

function selectTrust(value) {
  form.value.trustLevel = value === 'inherit' ? null : value
  if (value === 'public') form.value.pseudonymizationEnabled = true
}
</script>
