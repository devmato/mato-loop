<template>
  <div class="q-pa-md">
      <h2 class="text-subtitle2 q-mt-none q-mb-sm">Letzte Kontextmessung</h2>
      <dl v-if="contextPercentage !== null" class="row q-col-gutter-md q-my-none">
        <div class="col-6">
          <dt class="text-caption app-muted">Modell</dt>
          <dd class="q-ml-none session-statistics__model">{{ context.modelName || '–' }}</dd>
        </div>
        <div class="col-6">
          <dt class="text-caption app-muted">Eingabebudget belegt</dt>
          <dd class="q-ml-none">≈ {{ count(context.estimatedInputTokens) }} / {{ count(context.inputBudgetTokens) }} Tokens ({{ contextPercentage }} %)</dd>
        </div>
      </dl>
      <p v-else class="app-muted q-mb-none">Noch keine Kontextmessung verfügbar.</p>
      <q-expansion-item
        v-if="breakdown.length"
        dense :duration="0" class="q-mt-sm" header-class="q-px-none text-weight-medium"
        label="Geschätzte Tokens nach Quelle"
      >
        <dl class="q-ma-none text-caption">
          <div v-for="{ key, tokens, share } in breakdown" :key="key" class="row justify-between q-mt-sm">
            <dt class="q-mr-sm">{{ sourceLabels[key] }}</dt>
            <dd class="q-ml-auto">{{ count(tokens) }} · {{ share < 0.001 ? '< 0,1 %' : percent.format(share) }}</dd>
            <dd class="full-width q-ml-none" aria-hidden="true">
              <q-linear-progress :value="share" rounded />
            </dd>
          </div>
        </dl>
      </q-expansion-item>

      <q-separator class="q-my-md" />
      <div class="row items-center justify-between q-gutter-x-sm q-mb-sm">
        <h2 class="text-subtitle2 q-my-none">Tokenstatistik</h2>
        <AppSelect
          v-model="statisticsScope"
          borderless emit-value map-options
          :options="scopeOptions"
          aria-label="Umfang der Tokenstatistik"
        />
      </div>
      <p v-if="!allModels && modelLabel" class="text-caption app-muted q-mb-sm session-statistics__model">{{ modelLabel }}</p>
      <dl class="row q-col-gutter-md q-my-none" :aria-busy="statistics?.status === 'loading'">
        <div v-for="metric in metrics" :key="metric.label" class="col-6">
          <dt class="text-caption app-muted">{{ metric.label }}</dt>
          <dd class="q-ml-none">{{ metric.value }}</dd>
        </div>
      </dl>
      <p v-if="statistics?.status === 'loading'" class="text-caption app-muted q-mt-md q-mb-none" role="status">Tokenstatistik wird geladen …</p>
      <div v-else-if="statistics?.status === 'error'" class="q-mt-md">
        <div role="alert">Die Tokenstatistik konnte nicht geladen werden.</div>
        <q-btn flat dense no-caps color="primary" label="Erneut versuchen" @click="retryStatistics" />
      </div>
      <p v-else-if="missingUsage || missingCache" class="text-caption app-muted q-mt-md q-mb-none">
        <template v-if="missingUsage">Ein- und Ausgabe gemeldet: {{ count(usage.callsWithUsage) }} von {{ count(usage.modelCalls) }} Aufrufen.</template>
        <template v-if="missingCache">Cache-Daten: {{ count(usage.callsWithCache) }} von {{ count(usage.modelCalls) }} Aufrufen.</template>
      </p>
      <p v-else-if="!usage?.modelCalls" class="text-caption app-muted q-mt-md q-mb-none">
        {{ modelFilter === undefined ? 'Kein Modell ausgewählt.' : 'Keine erfassten Chat-Modellaufrufe für diese Auswahl.' }}
      </p>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { useChatStore } from 'src/features/chat/store'
import { useProviderStore } from 'src/features/providers/store'
import AppSelect from 'src/shared/ui/AppSelect.vue'
import { formatMetricInteger, modelContextPercentage } from 'src/utils/resource-metrics'

defineOptions({ name: 'SessionStatistics' })

const chat = useChatStore()
const providers = useProviderStore()
const retryAll = ref(0)
const statisticsScope = ref('model')
const scopeOptions = [
  { label: 'Aktuelles Modell', value: 'model' },
  { label: 'Ganze Session', value: 'session' }
]
const allModels = computed(() => statisticsScope.value === 'session')
const sessionId = computed(() => chat.current?.id)
const selectedModelId = computed(() => chat.selectedSessionModel?.id)
const modelLabel = computed(() => {
  const model = chat.selectedSessionModel
  if (!model) return null
  const provider = (providers.availableProviders || providers.providers).find(item => item.id === model.providerId)
  return [model.name, provider?.name].filter(Boolean).join(' · ')
})
const modelFilter = computed(() => allModels.value ? null : selectedModelId.value)
const context = computed(() => chat.selectedSessionContext)
const contextPercentage = computed(() => modelContextPercentage(context.value))
const sourceLabels = {
  system: 'Systemanweisungen',
  tools: 'Tool-Definitionen',
  guidance: 'Laufzeithinweise',
  repository: 'Repository-Anweisungen',
  memory: 'Memory',
  skills: 'Skills',
  user: 'Nutzernachrichten',
  assistant: 'Assistentenantworten',
  files: 'Dateien',
  search: 'Suchergebnisse',
  shell: 'Shell-Ausgaben',
  otherTools: 'Weitere Tool-Ergebnisse',
  other: 'Sonstiges'
}
const percent = new Intl.NumberFormat('de-DE', { style: 'percent', maximumFractionDigits: 1 })
const breakdown = computed(() => {
  const { estimatedInputTokens, breakdown } = context.value || {}
  if (contextPercentage.value === null || !estimatedInputTokens || !breakdown) return []
  return Object.keys(sourceLabels)
    .filter(key => breakdown[key] > 0)
    .map(key => ({ key, tokens: breakdown[key], share: breakdown[key] / estimatedInputTokens }))
    .sort((a, b) => b.tokens - a.tokens)
})
const statistics = computed(() => {
  if (!allModels.value) return chat.selectedSessionModelStatistics
  const entry = chat.sessionStatistics
  return entry && entry.owner === chat.draftOwnerUserId && entry.sessionId === sessionId.value ? entry : null
})
const usage = computed(() => statistics.value?.data)
const missingUsage = computed(() => usage.value?.callsWithUsage < usage.value?.modelCalls)
const missingCache = computed(() => usage.value?.callsWithCache < usage.value?.modelCalls)
const count = (value) => formatMetricInteger(value) ?? '–'
const metrics = computed(() => [
  { label: 'Modellaufrufe', value: count(usage.value?.modelCalls) },
  ...(allModels.value ? [{ label: 'Nutzeranfragen', value: count(chat.current?.userRequestCount) }] : []),
  { label: 'Prompt-Cache-Quote', value: usage.value?.cacheHitPercentage == null ? '–' : `${usage.value.cacheHitPercentage} %` },
  { label: 'Eingabetokens gesamt', value: count(usage.value?.inputTokens) },
  { label: 'Davon aus dem Cache', value: count(usage.value?.cachedInputTokens) },
  { label: 'Eingabetokens ohne Cache-Treffer', value: count(usage.value?.uncachedInputTokens) },
  { label: 'Cache geschrieben (Tokens)', value: count(usage.value?.cacheWriteInputTokens) },
  { label: 'Ausgabetokens', value: count(usage.value?.outputTokens) },
])

function retryStatistics() {
  if (allModels.value) retryAll.value += 1
  else if (sessionId.value && selectedModelId.value) {
    void chat.loadSessionStatistics(sessionId.value, selectedModelId.value)
  }
}

watch([sessionId, allModels, () => chat.draftOwnerUserId, () => chat.currentHistoryRevision,
  () => chat.running || Boolean(chat.current?.activeRun), retryAll], ([id, showAll], _previous, onCleanup) => {
  if (!id || !showAll) return
  const request = new AbortController()
  onCleanup(() => request.abort())
  void chat.loadSessionStatistics(id, null, request.signal)
}, { immediate: true })
</script>

<style scoped>
.session-statistics__model {
  overflow-wrap: anywhere;
}
</style>
