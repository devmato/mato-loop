<template>
  <q-expansion-item
    :duration="0"
    icon="tune"
    label="Erweiterte Laufzeit"
    caption="Kontext, Ausgabelänge und Modellfähigkeiten"
    class="provider-form-section model-runtime-expansion"
  >
    <q-card-section class="model-runtime-grid q-px-none q-pb-none">
      <div class="model-runtime-context-field">
        <AppSelect
          v-model="contextWindowSelection"
          outlined emit-value map-options
          label="Kontextlimit"
          :options="contextWindowOptions"
        />
        <q-input dense
          v-model.number="contextWindowTokens"
          outlined
          hide-bottom-space
          type="number"
          min="2"
          step="1"
          label="Kontextfenster (Tokens)"
          :hint="contextWindowHint"
          :readonly="contextWindowSelection !== 'custom'"
          lazy-rules
          :rules="[positiveIntegerRule, value => Number(value) >= 2 || 'Das Kontextfenster muss mindestens 2 Tokens umfassen.',
            value => Number(value) <= (form.discoveredContextWindowTokens ?? 10000000) || 'Das Kontextfenster überschreitet das Maximum.']"
        />
      </div>
      <div>
        <q-toggle dense
          :model-value="form.maxOutputTokens == null"
          color="primary"
          label="Ausgabelimit: Auto"
          @update:model-value="form.maxOutputTokens = $event ? null : (form.discoveredMaxOutputTokens ?? contextWindowTokens)"
        />
        <div v-if="generationOptionsOmitted" class="text-caption app-muted q-mb-sm">
          Bei ChatGPT Codex wird kein Ausgabelimit übertragen. Die Einstellung beeinflusst nur die interne Kontextplanung; die Ausgabe begrenzt der Provider.
        </div>
        <div v-else class="text-caption app-muted q-mb-sm">
          Auto verwendet ein gemeldetes Providerlimit oder andernfalls den Serverstandard. Ein manuelles Limit ist eine zusätzliche Obergrenze, keine reservierte Ausgabelänge.
        </div>
        <q-input dense
          v-if="form.maxOutputTokens != null"
          v-model.number="form.maxOutputTokens"
          outlined
          hide-bottom-space
          type="number"
          min="1"
          step="1"
          label="Manuelles Ausgabelimit (Tokens)"
          :hint="generationOptionsOmitted
            ? 'Darf größer als das Kontextfenster sein; dient nur der internen Kontextplanung.'
            : 'Darf größer als das Kontextfenster sein; das Budget wird pro Anfrage begrenzt.'"
          lazy-rules
          :rules="[positiveIntegerRule]"
        />
        <div v-if="!generationOptionsOmitted" class="text-caption app-muted q-mt-sm">{{ outputLimitHint }}</div>
      </div>
      <q-input dense
        v-model.number="form.charactersPerToken"
        outlined
        hide-bottom-space
        type="number"
        min="0.1"
        step="0.1"
        label="Zeichen pro Token"
        hint="Konservativer Schätzwert für unbekannte Tokenizer, meist etwa 4."
        lazy-rules
        :rules="[positiveNumberRule]"
      />
      <ModelPrivacyFields
        :model-value="form"
        :provider-trust-level="providerTrustLevel"
        :provider-pseudonymization-enabled="providerPseudonymizationEnabled"
        :model-trust-enabled="modelTrustEnabled"
      />
      <AppSelect dense
        v-model="form.memoryPolicy"
        outlined
        hide-bottom-space
        emit-value
        map-options
        label="Memory-Policy"
        :options="memoryPolicyOptions"
        hint="Kann Memory für dieses Modell explizit erlauben oder sperren."
      />
      <div class="model-runtime-toggles">
        <q-toggle dense
          v-model="form.supportsTools"
          color="primary"
          label="Tools unterstützt"
        />
        <q-toggle dense
          v-model="form.supportsParallelToolCalls"
          color="primary"
          label="Parallele Tool-Aufrufe"
          :disable="!form.supportsTools"
        />
        <q-toggle dense
          v-model="form.supportsStreaming"
          color="primary"
          label="Streaming unterstützt"
        />
        <AppSelect dense
          v-model="form.inputModalities"
          class="model-runtime-wide"
          outlined
          hide-bottom-space
          multiple
          use-chips
          emit-value
          map-options
          label="Eingabemodalitäten"
          :options="inputModalityOptions"
          hint="Eingabearten, die das Modell nativ verarbeiten kann."
          @update:model-value="form.supportsImageInput = $event.includes('image')"
        />
        <div v-if="reasoningFallbackAvailable" class="model-runtime-wide q-gutter-y-sm">
          <div class="text-caption app-muted">
            {{ providerEfforts.length
              ? `Provider-Vorgabe: ${providerEfforts.map(reasoningEffortLabel).join(', ')}. Deine Ersatzwerte bleiben gespeichert.`
              : 'Der Provider meldet keine Stufen. Trage nur Stufen ein, die das Modell unterstützt.' }}
          </div>
          <AppSelect
            :model-value="form.reasoningFallback?.efforts || []"
            outlined multiple use-chips emit-value map-options
            label="Reasoning-Stufen (Ersatzwerte)"
            :options="effortOptions"
            @update:model-value="setFallbackEfforts"
          />
          <AppSelect
            v-if="form.reasoningFallback"
            v-model="form.reasoningFallback.default"
            outlined emit-value map-options
            label="Standard bei fehlenden Provider-Stufen"
            :options="fallbackDefaults"
          />
        </div>
        <div v-if="reasoningSummaryAvailable" class="model-runtime-wide">
          <q-toggle dense
            :model-value="reasoningSummaryForced || form.reasoningSummary"
            color="primary"
            :disable="reasoningSummaryForced"
            :label="reasoningSummaryForced ? 'Reasoning-Zusammenfassung aktiv' : 'Reasoning-Zusammenfassung anfordern'"
            @update:model-value="form.reasoningSummary = $event"
          />
          <div class="text-caption app-muted q-ml-sm">
            {{ reasoningSummaryForced
              ? 'Codex stellt öffentliche Reasoning-Summaries bereit.'
              : 'Nur aktivieren, wenn das Responses-Modell öffentliche Summaries unterstützt.' }}
          </div>
        </div>
      </div>
    </q-card-section>
  </q-expansion-item>
</template>

<script setup>
import AppSelect from 'src/shared/ui/AppSelect.vue'
import { computed, ref } from 'vue'
import ModelPrivacyFields from './ModelPrivacyFields.vue'
import { effectiveContextWindow, reasoningEffortLabel, REASONING_EFFORT_OPTIONS } from './model-runtime'

defineOptions({ name: 'ModelRuntimeFields' })

const form = defineModel({ type: Object, required: true })
const memoryPolicyOptions = [
  { label: 'Provider-Einstellung übernehmen', value: 'inherit' },
  { label: 'Erlauben', value: 'allow' },
  { label: 'Sperren', value: 'deny' }
]
const inputModalityOptions = [
  { label: 'Text', value: 'text' },
  { label: 'Bild', value: 'image' },
  { label: 'Audio', value: 'audio' },
  { label: 'Video', value: 'video' },
  { label: 'PDF', value: 'pdf' },
  { label: 'Office (DOCX, XLSX, PPTX)', value: 'office' }
]
defineProps({
  generationOptionsOmitted: { type: Boolean, default: false },
  reasoningFallbackAvailable: Boolean,
  providerEfforts: { type: Array, default: () => [] },
  reasoningSummaryAvailable: Boolean,
  reasoningSummaryForced: Boolean,
  providerTrustLevel: { type: String, default: 'public' },
  providerPseudonymizationEnabled: { type: Boolean, default: true },
  modelTrustEnabled: { type: Boolean, default: true }
})

const effortOptions = REASONING_EFFORT_OPTIONS.filter(({ value }) => value !== null)
const fallbackDefaults = computed(() => REASONING_EFFORT_OPTIONS.filter(
  ({ value }) => value === null || form.value.reasoningFallback?.efforts.includes(value)
))
function setFallbackEfforts(efforts) {
  const previous = form.value.reasoningFallback?.default
  form.value.reasoningFallback = efforts.length
    ? { efforts, default: efforts.includes(previous) ? previous : null } : null
}

const contextWindowPresets = [
  ['1M', 1_000_000],
  ...[512, 256, 128, 64, 32, 16, 8, 4].map(size => [`${size}K`, size * 1024])
]
const contextWindowOptions = computed(() => {
  const { recommendedContextWindowTokens: recommended, discoveredContextWindowTokens: maximum } = form.value
  const options = []
  if (recommended != null && (maximum == null || recommended < maximum)) {
    const label = maximum == null ? 'Standard' : `Standard (${recommended.toLocaleString('de-DE')})`
    options.push({ label, value: 'recommended' })
  }
  if (maximum != null) {
    // The backend uses maximum mode when both provider values are equal.
    const label = recommended === maximum ? 'Standard' : 'Maximal'
    options.push({ label: `${label} (${maximum.toLocaleString('de-DE')})`, value: 'maximum' })
  }
  for (const [label, tokens] of contextWindowPresets) {
    if ((maximum != null && tokens >= maximum) || tokens === recommended) continue
    options.push({ label: `${label} (${tokens.toLocaleString('de-DE')})`, value: tokens })
  }
  options.push({ label: 'Eigener Wert', value: 'custom' })
  return options
})
// Presets are stored as custom limits. Keep manual entry editable even at an exact preset value.
const editingCustomWindow = ref(false)
const contextWindowSelection = computed({
  get() {
    const { contextWindowMode: mode, contextWindowTokens: tokens } = form.value
    if (mode !== 'custom' || editingCustomWindow.value) return mode
    return contextWindowOptions.value.some(option => option.value === tokens) ? tokens : 'custom'
  },
  set(value) {
    editingCustomWindow.value = value === 'custom'
    if (typeof value === 'number') {
      form.value.contextWindowTokens = value
      form.value.contextWindowMode = 'custom'
    } else {
      form.value.contextWindowMode = value
    }
  }
})
const contextWindowTokens = computed({
  get: () => effectiveContextWindow(form.value),
  set(value) {
    editingCustomWindow.value = true
    form.value.contextWindowTokens = value
  }
})
const contextWindowHint = computed(() => form.value.discoveredContextWindowTokens == null
  ? 'Der Provider meldet kein maximales Kontextfenster. Stelle sicher, dass das Modell den gewählten Wert unterstützt.'
  : `Maximum laut Provider: ${form.value.discoveredContextWindowTokens.toLocaleString('de-DE')} Tokens.`)
const outputLimitHint = computed(() => form.value.discoveredMaxOutputTokens == null
  ? 'Provider-Ausgabelimit unbekannt. Auto überträgt kein Limit; die Ausgabe begrenzt der Provider.'
  : `Gemeldetes Provider-Ausgabelimit: ${form.value.discoveredMaxOutputTokens.toLocaleString('de-DE')} Tokens.`)

function positiveIntegerRule(value) {
  return Number.isInteger(Number(value)) && Number(value) > 0 || 'Bitte gib eine positive ganze Zahl ein.'
}

function positiveNumberRule(value) {
  return Number.isFinite(Number(value)) && Number(value) > 0 || 'Bitte gib eine positive Zahl ein.'
}

</script>
