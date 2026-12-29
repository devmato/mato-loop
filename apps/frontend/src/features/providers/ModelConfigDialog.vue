<template>
  <q-dialog
    :transition-duration="0"
    :model-value="modelValue"
    :maximized="$q.screen.lt.sm"
    :persistent="saving"
    @hide="close"
  >
    <q-card class="provider-dialog model-dialog app-surface">
      <q-form class="column full-height" @submit.prevent="save">
        <q-card-section class="row items-start no-wrap q-gutter-md">
          <q-avatar color="primary" text-color="white" icon="smart_toy" />
          <div class="col">
            <div class="text-h6">{{ title }}</div>
            <div v-if="isAdaptive" class="text-body2 app-muted">
              Das Klassifikationsmodell wählt die Stufe. Jede Stufe braucht ein Chatmodell mit Tool-Unterstützung.
            </div>
            <div v-else-if="isInternalRealtime" class="text-body2 app-muted">
              Dieses Chatmodell steuert das Gespräch und antwortet kurz. Es braucht Streaming und Tool-Aufrufe.
              Aufgaben bearbeitet der Agent mit dem Chatmodell der Session.
            </div>
            <div v-else-if="isRealtime" class="text-body2 app-muted">
              Das Realtime-Modell führt das Gespräch. Aufgaben bearbeitet der Agent mit dem Chatmodell der Session.
              <span v-if="isAzureRealtime">Prüfe unter „Erweitert“ den Namen deines Transkriptions-Deployments.</span>
            </div>
            <div v-else-if="isDecision" class="text-body2 app-muted">
              Dieses Modell kann in MatoLoop Adaptive die Stufe einer Anfrage bestimmen. Es antwortet nicht im Chat.
            </div>
            <div v-else class="text-body2 app-muted">
              {{ model ? 'Anzeigename, Status und Laufzeit bearbeiten.' : `Manuelles Modell für ${provider?.name || 'den Provider'} hinzufügen.` }}
            </div>
          </div>
          <q-btn flat round dense icon="close" aria-label="Dialog schließen" :disable="saving" @click="close" />
        </q-card-section>

        <q-separator />

        <q-card-section class="provider-dialog__body col scroll">
          <div class="provider-form-grid">
            <q-input dense
              v-if="!isVirtual"
              v-model="form.modelId"
              outlined
              hide-bottom-space
              :label="isAzureRealtime ? 'Deployment-Name' : 'Modell-ID'"
              lazy-rules
              :readonly="isDiscovered"
              :rules="[requiredRule]"
              :hint="isDiscovered ? 'Die ID eines entdeckten Modells wird vom Provider vorgegeben.' : ''"
            />
            <q-input dense
              v-model="form.name"
              outlined
              hide-bottom-space
              :label="isVirtual ? 'Anzeigename' : 'Anzeigename (optional)'"
              :hint="isVirtual ? undefined : 'Ohne Anzeigename wird die Modell-ID verwendet.'"
              lazy-rules
              :rules="isVirtual ? [requiredRule] : []"
            />
            <q-toggle dense
              v-model="form.enabled"
              :class="{ 'provider-form-section': !isVirtual }"
              color="primary"
              label="Modell aktiv"
              aria-label="Modell aktiv"
              :disable="model?.availability === 'missing'"
            />
            <AppSelect dense
              v-if="!isVirtual"
              :model-value="form.capabilities"
              class="provider-form-section"
              outlined
              hide-bottom-space
              multiple
              use-chips
              emit-value
              map-options
              label="Modellfähigkeiten"
              :options="capabilityOptions"
              :readonly="dedicatedRealtime || capabilitiesAreAuthoritative"
              :hint="capabilityHint"
              lazy-rules
              :rules="[capabilityRule]"
              @update:model-value="selectCapabilities"
            />
            <template v-if="isAdaptive">
              <AdaptiveTargetFields
                v-for="{ key, label } in adaptiveFields"
                :key="key"
                v-model="form.config[key]"
                :label="label"
                :requires-tools="key !== 'classifier'"
              />
            </template>
            <template v-else-if="isInternalRealtime">
              <template v-for="{ key, label } in internalModelFields" :key="key">
                <AppSelect
                  v-model="form.config[key]"
                  outlined emit-value map-options lazy-rules
                  :label="label"
                  :options="internalModelOptions[key]"
                  :display-value="form.config[key] && !hasInternalModelOption(key, form.config[key]) ? 'Modell nicht verfügbar' : undefined"
                  :rules="[value => validateInternalModel(key, value)]"
                />
                <AppSelect
                  v-if="key === 'chatModelId' && reasoningOptions.length > 1"
                  v-model="form.config.reasoningEffort"
                  outlined emit-value map-options label="Reasoning-Stufe"
                  :options="reasoningOptions"
                />
              </template>
              <AppSelect
                v-if="speechVoices.length"
                v-model="form.config.voice"
                outlined label="Stimme" :options="speechVoices"
                lazy-rules :rules="[value => speechVoices.includes(value) || 'Wähle eine verfügbare Stimme.']"
              />
              <q-input
                v-else
                v-model="form.config.voice"
                dense outlined hide-bottom-space label="Stimme" maxlength="100"
                hint="Gib eine vom Sprachausgabemodell unterstützte Stimme an."
                lazy-rules :rules="[requiredRule]"
              />
            </template>
            <ModelPrivacyFields
              v-else-if="isDecision"
              :model-value="form"
              v-bind="privacyProps"
            />
            <ModelRuntimeFields
              v-else-if="supportsChat"
              :model-value="form"
              :generation-options-omitted="provider?.adapterType === 'openai-codex'"
              :reasoning-fallback-available="['openai-compatible', 'lemonade'].includes(provider?.adapterType)"
              :provider-efforts="model?.discoveryMetadata?.reasoning_efforts || []"
              :reasoning-summary-available="reasoningSummaryAvailable"
              :reasoning-summary-forced="provider?.adapterType === 'openai-codex'"
              v-bind="privacyProps"
            />
            <template v-else-if="isRealtime">
              <AppSelect
                v-model="form.realtimeVoice" class="provider-form-section" outlined label="Realtime-Stimme"
                :options="realtimeVoices" use-input new-value-mode="add-unique" maxlength="100"
                hint="Wähle eine Stimme oder bestätige eine eigene Stimmen-ID mit der Eingabetaste." :rules="[requiredRule]"
              />
              <q-expansion-item :duration="0" icon="tune" label="Erweitert" class="provider-form-section model-runtime-expansion">
                <q-card-section class="q-px-none q-pb-none">
                  <q-input v-model="form.realtimeTranscriptionModel" dense outlined label="Transkriptionsmodell"
                    :rules="[requiredRule]" :hint="isAzureRealtime ? 'Name des Transkriptions-Deployments.' : 'Modell-ID, zum Beispiel gpt-4o-mini-transcribe.'" />
                </q-card-section>
              </q-expansion-item>
            </template>
            <q-banner v-else rounded class="provider-form-section app-surface-tonal">
              Die LLM-Laufzeitfelder gelten nur für Chatmodelle. Die ausgewählten Medienfähigkeiten bleiben davon unabhängig.
            </q-banner>
            <VirtualModelPolicy
              v-if="isVirtual"
              :adaptive="isAdaptive"
              :trust-level="provider.trustLevel"
              :config="form.config"
            />
          </div>
        </q-card-section>

        <q-separator />
        <q-card-actions class="q-pa-md">
          <q-btn flat no-caps label="Abbrechen" :disable="saving" @click="close" />
          <q-space />
          <q-btn
            unelevated
            no-caps
            color="primary"
            type="submit"
            :label="model ? 'Änderungen speichern' : 'Modell hinzufügen'"
            :loading="saving"
          />
        </q-card-actions>
      </q-form>
    </q-card>
  </q-dialog>
</template>

<script setup>
import AppSelect from 'src/shared/ui/AppSelect.vue'
import { computed, reactive, ref, watch } from 'vue'
import { useQuasar } from 'quasar'
import AdaptiveTargetFields from './AdaptiveTargetFields.vue'
import VirtualModelPolicy from './VirtualModelPolicy.vue'
import { randomUuid } from 'src/utils/random-id'
import ModelPrivacyFields from './ModelPrivacyFields.vue'
import ModelRuntimeFields from 'src/features/providers/ModelRuntimeFields.vue'
import { modelReasoningEffortOptions, modelRuntimeForm, modelRuntimePayload } from 'src/features/providers/model-runtime'
import { adaptiveFields, internalModelFields, isDedicatedRealtimeProvider, MODEL_CAPABILITY_OPTIONS, modelCanExecuteCapability, modelOption, modelSupportsCapability } from './models'
import { useProviderStore } from 'stores/providers'
import { useAuthStore } from 'stores/auth'

defineOptions({ name: 'ModelConfigDialog' })

const props = defineProps({
  modelValue: { type: Boolean, required: true },
  provider: { type: Object, default: null },
  model: { type: Object, default: null }
})
const emit = defineEmits(['update:modelValue', 'saved'])
const $q = useQuasar()
const providers = useProviderStore()
const auth = useAuthStore()
const saving = ref(false)
const form = reactive(defaultForm())
const isAdaptive = computed(() => props.provider?.adapterType === 'adaptive')
const isInternalRealtime = computed(() => props.provider?.adapterType === 'internal-realtime')
const isVirtual = computed(() => isAdaptive.value || isInternalRealtime.value)
const isAzureRealtime = computed(() => props.provider?.adapterType === 'azure-openai-realtime')
const dedicatedRealtime = computed(() => isDedicatedRealtimeProvider(props.provider))
const isRealtime = computed(() => dedicatedRealtime.value || (props.provider?.supportsRealtime
  && form.capabilities.length === 1 && modelSupportsCapability(form, 'realtime_audio')))
const realtimeVoices = computed(() => [...new Set([...(props.provider?.realtimeVoices || []), form.realtimeVoice])])
const internalModelOptions = computed(() => Object.fromEntries(internalModelFields.map(({ key, capability }) => {
  const targets = capability === 'chat' ? providers.directChatTargets : providers.virtualTargets
  return [key, targets.filter(({ model, provider }) => canUseInternalTarget(model, provider, capability))
    .map(({ model, provider }) => modelOption(model, provider))]
})))
const internalChatModel = computed(() => form.config.chatModelId && providers.directChatTargets
  .find(({ model, provider }) => model.id === form.config.chatModelId && canUseInternalTarget(model, provider, 'chat'))?.model)
const reasoningOptions = computed(() => modelReasoningEffortOptions(internalChatModel.value))
watch(reasoningOptions, options => {
  const effort = form.config.reasoningEffort
  if (internalChatModel.value && effort && !options.some(option => option.value === effort)) form.config.reasoningEffort = null
})
const speechMetadata = computed(() => providers.virtualTargets
  .find(({ model }) => model.id === form.config.ttsModelId)?.model.discoveryMetadata)
const speechVoices = computed(() => speechMetadata.value?.speech_voices || [])
watch(() => form.config?.ttsModelId, (id) => {
  if (!id || !speechVoices.value.length || speechVoices.value.includes(form.config.voice)) return
  const preferred = speechMetadata.value?.default_speech_voice
  form.config.voice = speechVoices.value.includes(preferred) ? preferred : speechVoices.value[0] || ''
})
const isDiscovered = computed(() => props.model?.origin === 'discovered')
const capabilitiesAreAuthoritative = computed(() => (
  isDiscovered.value && (
    ['lemonade', 'azure-speech'].includes(props.provider?.adapterType)
    || props.model?.discoveryMetadata?.capabilities_authoritative === true
  )
))
const supportsChat = computed(() => modelSupportsCapability(form, 'chat'))
const isDecision = computed(() => modelSupportsCapability(form, 'decision'))
const privacyProps = computed(() => ({
  providerTrustLevel: props.provider?.trustLevel,
  providerPseudonymizationEnabled: props.provider?.pseudonymizationEnabled,
  modelTrustEnabled: auth.modelTrustEnabled
}))
const capabilityOptions = computed(() => MODEL_CAPABILITY_OPTIONS.filter(({ value }) => {
  if (value === 'realtime_audio') return dedicatedRealtime.value || props.provider?.supportsRealtime || form.capabilities.includes(value)
  return value !== 'decision' || isDecision.value
    || (props.provider?.adapterType === 'openai-compatible' && props.provider?.config?.apiType !== 'messages')
}))
const capabilityHint = computed(() => {
  if (isRealtime.value) return 'Dieses Modell steht nur für den Echtzeit-Sprachmodus zur Verfügung.'
  if (capabilitiesAreAuthoritative.value) return 'Der Provider gibt diese Fähigkeiten bei der Modellerkennung verbindlich vor.'
  if (isDiscovered.value) return 'Erkannte Fähigkeiten können korrigiert oder ergänzt werden. Eigene Änderungen bleiben bei der Synchronisierung erhalten.'
  return 'Bestimmt, für welche Aufgaben das Modell auswählbar ist.'
})
const title = computed(() => props.model ? `${props.model.name || props.model.modelId} bearbeiten` : 'Modell hinzufügen')
const reasoningSummaryAvailable = computed(() => props.provider?.adapterType === 'openai-codex'
  || ['responses'].includes(props.provider?.config?.apiType || props.provider?.config?.api_type))
function defaultForm() {
  return {
    modelId: '',
    config: {},
    name: '',
    enabled: true,
    realtimeVoice: 'marin',
    realtimeTranscriptionModel: 'gpt-4o-mini-transcribe',
    ...modelRuntimeForm()
  }
}

function initialize() {
  if (isInternalRealtime.value) {
    const config = props.model?.config
    Object.assign(form, defaultForm(), {
      name: props.model?.name || '',
      enabled: props.model?.enabled ?? true,
      config: {
        asrModelId: config?.asrModelId ?? null,
        chatModelId: config?.chatModelId ?? null,
        reasoningEffort: config?.reasoningEffort ?? null,
        ttsModelId: config?.ttsModelId ?? null,
        voice: config?.voice ?? ''
      }
    })
    return
  }
  if (isAdaptive.value) {
    const model = props.model
    Object.assign(form, {
      modelId: model?.modelId || `adaptive-${randomUuid()}`,
      name: model?.name || '',
      enabled: model?.enabled ?? true,
      config: Object.fromEntries(adaptiveFields.map(({ key }) => [key, model?.config?.[key] ?? null]))
    })
    return
  }
  Object.assign(form, defaultForm(), props.model ? {
    modelId: props.model.modelId,
    name: props.model.name === props.model.modelId ? '' : props.model.name || '',
    enabled: props.model.enabled,
    realtimeVoice: props.model.realtimeVoice || 'marin',
    realtimeTranscriptionModel: props.model.realtimeTranscriptionModel || 'gpt-4o-mini-transcribe',
    ...modelRuntimeForm(props.model)
  } : {})
  if (dedicatedRealtime.value) form.capabilities = ['realtime_audio']
}

function requiredRule(value) {
  return Boolean(String(value || '').trim()) || 'Pflichtfeld'
}

function capabilityRule(value) {
  return Array.isArray(value) && value.length > 0 || 'Wähle mindestens eine Modellfähigkeit aus.'
}

function selectCapabilities(values) {
  const exclusive = ['decision', 'realtime_audio']
  const selected = values.find(value => exclusive.includes(value) && !form.capabilities.includes(value))
  form.capabilities = selected ? [selected] : values.filter(value => !exclusive.includes(value))
}

function canUseInternalTarget(model, provider, capability) {
  if (capability === 'chat') return model.supportsStreaming === true && model.supportsTools === true
    && provider.adapterType !== 'anthropic' && provider.config?.apiType !== 'messages'
  if (capability === 'audio_transcription') {
    return ['lemonade', 'azure-speech'].includes(provider.adapterType) && modelCanExecuteCapability(model, capability)
  }
  // OpenAI-compatible speech can be configured explicitly even if the standalone speech tool does not support it.
  return (provider.adapterType === 'openai-compatible' && modelSupportsCapability(model, capability))
    || (provider.adapterType === 'azure-speech' && modelCanExecuteCapability(model, capability))
}

function hasInternalModelOption(key, value) {
  return internalModelOptions.value[key].some((option) => option.value === value)
}

function validateInternalModel(key, value) {
  return hasInternalModelOption(key, value)
    || (value ? 'Dieses Modell ist nicht verfügbar.' : 'Wähle ein verfügbares Modell.')
}

function modelPayload() {
  if (isInternalRealtime.value) {
    return {
      name: form.name.trim(),
      enabled: form.enabled,
      asr_model_id: form.config.asrModelId,
      chat_model_id: form.config.chatModelId,
      ...(form.config.reasoningEffort != null && { reasoning_effort: form.config.reasoningEffort }),
      tts_model_id: form.config.ttsModelId,
      voice: form.config.voice.trim()
    }
  }
  const payload = {
    model_id: form.modelId.trim(),
    name: form.name.trim() || null,
    enabled: form.enabled
  }
  if (isRealtime.value) {
    payload.capabilities = ['realtime_audio']
    payload.realtime_voice = form.realtimeVoice.trim()
    payload.realtime_transcription_model = form.realtimeTranscriptionModel.trim()
  } else {
    Object.assign(payload, isAdaptive.value ? { config: form.config } : modelRuntimePayload(form))
  }
  if (capabilitiesAreAuthoritative.value) delete payload.capabilities
  return payload
}

async function save() {
  if (!props.provider) return
  saving.value = true
  try {
    const payload = modelPayload()
    if (props.model) await providers.updateModel(props.model.id, payload)
    else await providers.createModel(props.provider.id, payload)
    $q.notify({ type: 'positive', message: props.model ? 'Modell gespeichert' : 'Modell hinzugefügt' })
    emit('saved')
    close()
  } finally {
    saving.value = false
  }
}

function close() {
  emit('update:modelValue', false)
}

watch(() => props.modelValue, (open) => {
  if (open) initialize()
})
</script>
