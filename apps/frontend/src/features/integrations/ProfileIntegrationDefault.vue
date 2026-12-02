<template>
  <div v-if="failed" class="text-body2 app-muted" role="status">
    Die Integrationsvorgabe konnte nicht geladen werden.
    <q-btn flat dense no-caps color="primary" label="Erneut laden" @click="load" />
  </div>
  <div v-else class="q-gutter-md">
    <AppSelect :model-value="value?.integrationsEnabledByDefault ?? null" outlined emit-value map-options label="Integrationen standardmäßig verfügbar" :options="[{ label: `Vorgabe: ${value?.inheritedIntegrationsEnabledByDefault ? 'Verfügbar' : 'Nicht verfügbar'}`, value: null }, { label: 'Verfügbar', value: true }, { label: 'Nicht verfügbar', value: false }]" :disable="busy || !value" @update:model-value="save('integrationsEnabledByDefault', $event)" />
    <AppSelect :model-value="value?.integrationToolLoading ?? null" outlined emit-value map-options label="Integrations-Tool-Verfügbarkeit" :options="[{ label: `Vorgabe: ${loadingOptions.find(option => option.value === value?.inheritedIntegrationToolLoading)?.label || 'Bei Bedarf'}`, value: null }, ...loadingOptions]" hint="Native sofort lädt native Integrationen direkt und allgemeine MCP-Server bei Bedarf. Eigene Lade-Einstellungen der Integrationen gehen vor; Zugriffsrechte bleiben unverändert." :disable="busy || !value" @update:model-value="save('integrationToolLoading', $event)" />
  </div>
</template>

<script setup>
import { ref, watch } from 'vue'
import { useQuasar } from 'quasar'
import AppSelect from 'src/shared/ui/AppSelect.vue'
import { useIntegrationStore } from 'stores/integrations'

const props = defineProps({ profileId: { type: String, required: true }, scope: { type: String, required: true } })
const integrations = useIntegrationStore()
const $q = useQuasar()
const loadingOptions = [{ label: 'Bei Bedarf', value: 'on_demand' }, { label: 'Native sofort', value: 'native' }, { label: 'Alle', value: 'all' }]
const value = ref(null)
const busy = ref(false)
const failed = ref(false)
let revision = 0
async function load() {
  const token = ++revision
  busy.value = true
  failed.value = false
  value.value = null
  try {
    const data = await integrations.fetchProfileAvailability(props.profileId, props.scope)
    if (token === revision) value.value = data
  } catch { if (token === revision) failed.value = true }
  finally { if (token === revision) busy.value = false }
}
async function save(field, setting) {
  const token = ++revision
  busy.value = true
  try {
    const data = await integrations.saveProfileAvailability(props.profileId, props.scope, { [field]: setting })
    if (token === revision) value.value = data
    $q.notify({ type: 'positive', message: 'Integrationsvorgabe gespeichert' })
  } catch { /* Central API toast. */ }
  finally { if (token === revision) busy.value = false }
}
watch([() => props.profileId, () => props.scope], load, { immediate: true })
</script>
