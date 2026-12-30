<template>
  <AppSelect dense v-model="form.executionAgentId" outlined emit-value map-options label="Computer" :options="computerOptions" :loading="computers.loading" :disable="disabled" lazy-rules :rules="[requiredRule]">
    <template #no-option><q-item v-if="computers.loaded"><q-item-section>Kein Computer eingerichtet</q-item-section></q-item></template>
  </AppSelect>
  <div v-if="computers.loadFailed && !computers.loaded" class="text-body2 app-muted" role="status">
    Die Computer konnten nicht geladen werden.
    <q-btn flat no-caps color="primary" label="Erneut laden" :disable="disabled" @click="loadComputers" />
  </div>
  <q-input dense v-model.trim="form.executable" outlined label="Ausführbare Datei" hint="Absoluter Pfad auf dem gewählten Computer; kein Shell-Befehl." persistent-hint :disable="disabled" lazy-rules :rules="[requiredRule, absolutePathRule]" />
  <q-input dense v-model="form.argsText" outlined type="textarea" autogrow label="Argumente (JSON-Array)" hint='Jedes Argument als eigene Zeichenkette, z. B. ["/opt/mcp/server.js"]. Ohne Argumente: []' persistent-hint :disable="disabled" lazy-rules :rules="[argsRule]" />
  <q-input dense v-model.trim="form.workingDirectory" outlined label="Arbeitsverzeichnis" hint="Absoluter Pfad auf dem gewählten Computer." :disable="disabled" lazy-rules :rules="[requiredRule, absolutePathRule]" />
  <q-banner rounded class="app-surface-tonal" role="alert">
    MatoLoop startet das Programm auf diesem Computer. Verwende nur vertrauenswürdige Programme. Jede Chat-Sitzung erhält einen eigenen Prozess, der auch im Leerlauf weiterläuft. Unter „Aktive Sitzungen“ kannst du ihn manuell beenden. Beim Beenden, bei einem Verbindungsabbruch zum Computer oder bei einem Absturz kann nicht gespeicherter Zustand verloren gehen.
  </q-banner>
  <q-input dense v-model="form.environmentText" outlined type="textarea" autogrow label="Umgebungsvariablen (JSON-Objekt, ohne Geheimnisse)" hint='Optional, z. B. {"LANG": "de_DE.UTF-8"}. Zugangsdaten nur unten als Geheimnisse hinterlegen.' persistent-hint :disable="disabled" lazy-rules :rules="[environmentRule]" />
  <div v-if="variables.allowed" class="text-caption app-muted">Verknüpfe vorhandene Einträge aus „Variablen &amp; Secrets“. Gespeichert wird nur die Verknüpfung.</div>
  <q-checkbox v-for="key in secretKeys" :key="key" dense v-model="form.removeEnvironmentSecrets" :val="key" :label="`Bisherigen Wert für ${key} entfernen`" color="negative" :disable="disabled" />
  <div v-for="(secret, index) in form.secrets" :key="index" class="row items-start q-col-gutter-sm">
    <q-input dense v-model.trim="secret.key" outlined label="Variablenname" class="col-12 col-sm-5" :disable="disabled" lazy-rules :rules="[secretNameRule]" />
    <AppSelect dense v-model="secret.variableId" outlined emit-value map-options label="Variable oder Secret"
      class="col" :options="variableOptions" :loading="variables.loading" :disable="disabled"
      :display-value="secret.variableId ? variableOptions.find(option => option.value === secret.variableId)?.label || 'Nicht verfügbar' : undefined"
      lazy-rules :rules="[requiredRule]" />
    <div class="col-auto q-pt-sm"><q-btn flat round dense icon="delete" :aria-label="`Verknüpfung ${index + 1} entfernen`" :disable="disabled" @click="form.secrets.splice(index, 1)" /></div>
  </div>
  <q-btn v-if="variables.loadFailed" flat no-caps label="Variablen &amp; Secrets erneut laden" :disable="disabled" @click="loadVariables" />
  <q-btn v-if="variables.allowed" outline no-caps color="primary" icon="add" label="Variable oder Secret verknüpfen" :disable="disabled || !variableOptions.length" @click="form.secrets.push({ key: '', variableId: null })" />
</template>

<script setup>
import { computed, onMounted } from 'vue'
import AppSelect from 'src/shared/ui/AppSelect.vue'
import { useExecutionAgentStore } from 'stores/execution-agents'
import { agentOption } from 'src/features/computers/display'
import { usePersonalVariableStore } from 'src/features/personal-variables/store'
import { absolutePathRule, argsRule, environmentRule } from './stdio-config'

const form = defineModel({ type: Object, required: true })
defineProps({ disabled: Boolean, secretKeys: { type: Array, default: () => [] } })
const computers = useExecutionAgentStore()
const variables = usePersonalVariableStore()
const variableOptions = computed(() => variables.variables.map(({ id, name, secret }) => ({
  value: id, label: name, caption: secret ? 'Secret' : 'Variable'
})))
const computerOptions = computed(() => {
  const options = computers.items.map((computer) => {
    const option = agentOption(computer)
    if (!computer.integrated && !computer.connected) option.label += ' (offline)'
    return option
  })
  if (form.value.executionAgentId && !computers.byId(form.value.executionAgentId)) {
    options.unshift({ label: 'Nicht verfügbarer Computer', value: form.value.executionAgentId })
  }
  return options
})
const requiredRule = (value) => Boolean(String(value || '').trim()) || 'Dieses Feld ist erforderlich.'
function secretNameRule(value) {
  return (/^[A-Za-z_][A-Za-z0-9_]{0,127}$/.test(value)
    && form.value.secrets.filter((secret) => secret.key.trim() === value).length === 1
    && !(environmentRule(form.value.environmentText) === true && Object.hasOwn(JSON.parse(form.value.environmentText), value)))
    || 'Verwende einen eindeutigen Variablennamen ohne Leerzeichen, der nicht im JSON-Objekt steht.'
}
async function loadComputers() {
  try { await computers.fetchAll() } catch { /* Central API toast. */ }
}
async function loadVariables() {
  try { await variables.fetchVariables() } catch { /* Central API toast. */ }
}
onMounted(() => { void loadComputers(); void loadVariables() })
</script>
