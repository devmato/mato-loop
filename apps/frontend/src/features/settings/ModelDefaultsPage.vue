<template>
  <section>
    <header class="settings-section-header">
      <div><h2 class="text-h6 text-weight-bold q-my-none">Standardmodelle</h2><p class="text-body2 app-muted q-mb-none q-mt-xs">{{ admin ? 'Globale Modelle für Agenten und Hilfsfunktionen.' : 'Persönliche Abweichungen von den globalen Standardmodellen.' }}</p></div>
      <q-btn v-if="showManagement" color="primary" unelevated no-caps icon="save" label="Speichern" :loading="store.saving" :disable="blocked || !dirty" @click="save" />
    </header>
    <q-tabs v-if="admin" v-model="section" dense no-caps align="left" active-color="primary" class="q-mb-lg"><q-tab name="settings" label="Einstellungen" icon="settings" /><q-tab name="management" label="Verwaltung" icon="stars" /></q-tabs>
    <PersonalSettingsGate v-if="admin && !showManagement" :model-value="store.personalSettingsEnabled" title="Persönliche Standardmodelle erlauben" description="Benutzer können eigene Modellvorgaben festlegen." :disabled="blocked" @update:model-value="setEnabled" />
    <div v-if="failed" class="text-body2 app-muted q-mb-md">
      Standardmodelle konnten nicht geladen werden.
      <q-btn flat no-caps color="primary" label="Erneut laden" @click="load" />
    </div>
    <q-banner v-if="!admin && !auth.isAdmin && !store.personalSettingsEnabled" class="app-surface-tonal q-mb-md">Persönliche Standardmodelle sind deaktiviert. Die gespeicherten Werte bleiben erhalten.</q-banner>
    <AppSelect v-if="showManagement && ready" v-model="profileId" outlined dense emit-value map-options label="Agentenprofil" class="q-mb-md" :options="profileOptions" :disable="store.loading || store.saving" />
    <q-banner v-if="showManagement && ready && profileUnavailable" rounded class="app-surface-tonal q-mb-md">Der angefragte Agent ist in diesem Bereich nicht verfügbar.</q-banner>
    <q-card v-if="showManagement && ready" flat class="app-surface">
      <q-card-section class="q-gutter-md">
        <ChatModelFields :model-value="modelChoice" :inherited="inheritedChoice" :disabled="blocked || profileUnavailable" @update:model-value="setChoice" />
        <template v-if="!profileId">
          <AppSelect v-model="subagentChoice" outlined dense emit-value map-options label="Subagenten" :options="subagentOptions" :disable="blocked" :hint="subagentHint" />
          <template v-for="field in fields" :key="field.key">
            <ChatModelFields v-if="field.key === 'dreamingModelId'" direct-only :model-value="dreamingChoice" :inherited="inheritedDreamingChoice" model-label="Memory / Dreaming" :disabled="blocked" @update:model-value="setDreamingChoice" />
            <AppSelect v-else :model-value="form[field.key] ?? null" outlined dense emit-value map-options :label="field.label" :options="options(field)" :disable="blocked" :hint="form[field.key] ? undefined : effectiveLabel(field)" @update:model-value="form[field.key] = $event" />
            <template v-if="field.key === 'speechGenerationModelId' && azureSpeechModel">
              <AppSelect :model-value="form.speechGenerationVoices?.[azureSpeechModel.id] ?? null" outlined dense emit-value map-options use-input input-debounce="0" label="Standardstimme" :options="speechVoiceOptions" :disable="blocked" :hint="speechVoiceHint" @filter="filterSpeechVoices" @update:model-value="setSpeechVoice" />
              <div v-if="!azureSpeechModel.discoveryMetadata?.speech_voices?.length" class="text-body2 app-muted">Synchronisiere den Azure-Speech-Provider erneut, um die verfügbaren Stimmen zu laden.</div>
            </template>
          </template>
          <AppSelect :model-value="form.titleVisionFallbackEnabled ?? null" outlined dense emit-value map-options label="Titel bei Bildinhalten mit Visionmodell erzeugen" :options="[{ label: 'Automatische Auswahl', value: null }, { label: 'An', value: true }, { label: 'Aus', value: false }]" :hint="form.titleVisionFallbackEnabled == null ? `Effektiv: ${store.inherited.titleVisionFallbackEnabled === false ? 'Aus' : 'An'}` : undefined" :disable="blocked" @update:model-value="form.titleVisionFallbackEnabled = $event" />
        </template>
      </q-card-section>
    </q-card>
  </section>
</template>

<script setup>
import AppSelect from 'src/shared/ui/AppSelect.vue'
import { computed, ref, watch } from 'vue'
import { useQuasar } from 'quasar'
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute } from 'vue-router'
import { useAuthStore } from 'stores/auth'
import { useProviderStore } from 'stores/providers'
import { useConfirm } from 'src/composables/confirm'
import { useModelDefaultsStore } from './model-defaults-store'
import ChatModelFields from './ChatModelFields.vue'
import PersonalSettingsGate from './PersonalSettingsGate.vue'

const { admin } = defineProps({ admin: Boolean })
const auth = useAuthStore(), providers = useProviderStore(), store = useModelDefaultsStore(), $q = useQuasar()
const { confirm } = useConfirm()
const route = useRoute()
const section = ref(route.query.profileId ? 'management' : 'settings'), profileId = ref(route.query.profileId || null), form = ref({}), saved = ref(''), failed = ref(false), ready = ref(false)
const scope = computed(() => admin ? 'instance' : 'personal')
const showManagement = computed(() => !admin || section.value === 'management')
const blocked = computed(() => !ready.value || failed.value || store.loading || store.saving || !admin && !auth.isAdmin && !store.personalSettingsEnabled)
const dirty = computed(() => JSON.stringify(form.value) !== saved.value)
const profileOptions = computed(() => [{ label: 'Standard', value: null }, ...store.profiles.map((profile) => ({ label: profile.name, value: profile.id }))])
const profileUnavailable = computed(() => Boolean(profileId.value) && !store.profiles.some((profile) => profile.id === profileId.value))
const modelChoice = computed(() => profileId.value ? form.value.profileModels?.[profileId.value] || {} : { modelId: form.value.defaultModelId, reasoningEffort: form.value.reasoningEffort })
const inheritedChoice = computed(() => {
  const inherited = store.inherited
  if (!profileId.value) return { modelId: inherited.defaultModelId, reasoningEffort: inherited.reasoningEffort }
  const profile = inherited.profileModels?.[profileId.value]
  return { modelId: profile?.modelId || form.value.defaultModelId || inherited.defaultModelId, reasoningEffort: profile?.reasoningEffort || form.value.reasoningEffort || inherited.reasoningEffort }
})
const dreamingChoice = computed(() => ({ modelId: form.value.dreamingModelId, reasoningEffort: form.value.dreamingReasoningEffort }))
const azureSpeechModel = computed(() => {
  const models = providers.availableModels || providers.models
  const inventory = providers.availableProviders || providers.providers
  const availableIds = providers.capabilityOptions('speech_generation').map((option) => option.value)
  const selectedId = form.value.speechGenerationModelId || store.inherited.speechGenerationModelId
  const model = models.find((item) => item.id === (selectedId || availableIds[0]))
  return availableIds.includes(model?.id)
    && inventory.some((provider) => provider.id === model.providerId && provider.adapterType === 'azure-speech')
    ? model : null
})
const speechVoiceFilter = ref('')
const speechVoiceOptions = computed(() => [
  { label: 'Automatische Auswahl', value: null },
  ...(azureSpeechModel.value?.discoveryMetadata?.speech_voices || [])
    .filter((voice) => voice.toLowerCase().includes(speechVoiceFilter.value.toLowerCase()))
    .map((voice) => ({ label: voice, value: voice }))
])
const speechVoiceHint = computed(() => {
  const model = azureSpeechModel.value
  if (!model || form.value.speechGenerationVoices?.[model.id]) return undefined
  return `Effektiv: ${store.inherited.speechGenerationVoices?.[model.id] || model.discoveryMetadata?.default_speech_voice || 'Providerstandard'}`
})
function filterSpeechVoices(value, update) {
  update(() => { speechVoiceFilter.value = value })
}
function setSpeechVoice(voice) {
  const voices = form.value.speechGenerationVoices ||= {}
  if (voice) voices[azureSpeechModel.value.id] = voice
  else delete voices[azureSpeechModel.value.id]
}
const inheritedDreamingChoice = computed(() => ({
  modelId: store.inherited.dreamingModelId || form.value.defaultModelId || store.inherited.defaultModelId,
  reasoningEffort: store.inherited.dreamingReasoningEffort
}))
const subagentOptions = computed(() => [
  ...(!admin ? [{ label: 'Globale Einstellung übernehmen', value: null }] : []),
  { label: 'Sessionmodell übernehmen', value: 'session', caption: 'Adaptive wählt für jeden neuen Auftrag ein Modell.' },
  { label: 'Aktives Modell übernehmen', value: 'active', caption: 'Dasselbe Modell und Reasoning wie beim Hauptagenten verwenden.' },
  ...providers.selectionOptions(true).filter((option) => !option.disable)
])
const subagentChoice = computed({
  get: () => form.value.subagentModelId ?? form.value.subagentInheritance ?? (admin ? 'session' : null),
  set(value) {
    const inherit = value === 'session' || value === 'active'
    form.value.subagentModelId = inherit ? null : value
    form.value.subagentInheritance = inherit ? value : null
  }
})
const subagentHint = computed(() => {
  if (subagentChoice.value != null) return undefined
  const inherited = store.inherited.subagentModelId ?? store.inherited.subagentInheritance ?? 'session'
  return `Effektiv: ${subagentOptions.value.find((option) => option.value === inherited)?.label || 'Modell nicht verfügbar'}`
})
const fields = [
  { key: 'compactionModelId', label: 'Komprimierung' }, { key: 'titleGenerationModelId', label: 'Titel' },
  { key: 'dreamingModelId', label: 'Memory / Dreaming', tools: true },
  { key: 'visionModelId', label: 'Bildanalyse', options: 'visionModelOptions' }, { key: 'videoModelId', label: 'Videoanalyse', options: 'videoModelOptions' },
  { key: 'audioAnalysisModelId', label: 'Audioanalyse', options: 'audioAnalysisModelOptions' },
  { key: 'imageGenerationModelId', label: 'Bilder', capability: 'image_generation' },
  { key: 'imageEditingModelId', label: 'Abweichendes Modell für Bildbearbeitung', capability: 'image_editing' },
  { key: 'videoGenerationModelId', label: 'Videogenerierung', capability: 'video_generation' },
  { key: 'speechGenerationModelId', label: 'Spracherzeugung', capability: 'speech_generation' },
  { key: 'realtimeModelId', label: 'Echtzeit-Sprachmodus', capability: 'realtime_audio' },
  { key: 'audioGenerationModelId', label: 'Audioerzeugung', capability: 'audio_generation' }, { key: 'audioTranscriptionModelId', label: 'Transkription', capability: 'audio_transcription' }
]
function options(field) {
  return [{ label: 'Automatische Auswahl', value: null }, ...(field.options ? providers[field.options] : providers.selectionOptions(field.tools, field.capability || 'chat', true))]
}
const effectiveLabel = (field) => {
  const modelId = form.value[field.key] || store.inherited[field.key]
    || (field.key === 'imageEditingModelId' ? form.value.imageGenerationModelId || store.inherited.imageGenerationModelId : null)
  return `Effektiv: ${options(field).find((item) => item.value && item.value === modelId)?.label || 'Auswahl zur Laufzeit'}`
}
function setChoice(choice) {
  if (!profileId.value) { form.value.defaultModelId = choice.modelId; form.value.reasoningEffort = choice.reasoningEffort; return }
  const overrides = form.value.profileModels ||= {}
  if (choice.modelId || choice.reasoningEffort) overrides[profileId.value] = { modelId: choice.modelId || null, reasoningEffort: choice.reasoningEffort || null }
  else delete overrides[profileId.value]
}
function setDreamingChoice(choice) {
  form.value.dreamingModelId = choice.modelId
  form.value.dreamingReasoningEffort = choice.reasoningEffort
}
function assignForm() {
  form.value = JSON.parse(JSON.stringify(store.configured))
  saved.value = JSON.stringify(form.value)
}
async function load() {
  ready.value = false; failed.value = false
  try {
    if (admin) { providers.selectScope('instance'); await providers.fetchAll() } else await providers.fetchEffective()
    await store.load(scope.value)
    assignForm(); ready.value = true
  } catch { failed.value = true }
}
async function save() {
  try { await store.save(scope.value, form.value); assignForm(); $q.notify({ type: 'positive', message: 'Standardmodelle gespeichert' }) } catch { /* Central API toast. */ }
}
async function setEnabled(enabled) {
  try { await store.setPersonalEnabled(enabled); $q.notify({ type: 'positive', message: 'Einstellung gespeichert' }) } catch { /* Central API toast. */ }
}
const discard = () => !store.saving && (!ready.value || !dirty.value || confirm('Ungespeicherte Änderungen verwerfen?'))
onBeforeRouteLeave(discard)
onBeforeRouteUpdate(discard)
watch(scope, load, { immediate: true })
watch(() => route.query.profileId, (id) => { profileId.value = id || null; if (id) section.value = 'management' })
</script>
