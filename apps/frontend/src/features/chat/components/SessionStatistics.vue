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

      <template v-if="quotaWindows.length">
        <q-separator class="q-my-md" />
        <h2 class="text-subtitle2 q-mt-none q-mb-sm">Codex-Kontoquote</h2>
        <dl class="row q-col-gutter-md q-my-none">
          <div v-for="(window, index) in quotaWindows" :key="index" class="col-6">
            <dt class="text-caption app-muted">{{ codexWindowLabel(window.windowSeconds) || 'Limitfenster' }}</dt>
            <dd class="q-ml-none">
              {{ window.remainingPercent }} % übrig
              <div v-if="window.resetAt" class="text-caption app-muted">Reset: {{ resetTime(window.resetAt) }}</div>
            </dd>
          </div>
        </dl>
      </template>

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
        <q-btn flat dense no-caps color="primary" label="Erneut versuchen" @click="retry += 1" />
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
import { useAuthStore } from 'stores/auth'
import { useChatStore } from 'src/features/chat/store'
import { codexWindowLabel } from 'src/features/chat/codex-quota'
import { useProviderStore } from 'src/features/providers/store'
import AppSelect from 'src/shared/ui/AppSelect.vue'
import { formatMetricInteger, modelContextPercentage } from 'src/utils/resource-metrics'

defineOptions({ name: 'SessionStatistics' })

const chat = useChatStore()
const providers = useProviderStore()
const auth = useAuthStore()
const retry = ref(0)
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
const statistics = computed(() => {
  const entry = chat.sessionStatistics
  return entry && entry.sessionId === sessionId.value && entry.modelId === modelFilter.value ? entry : null
})
const quotaWindows = computed(() => {
  const quota = providers.codexQuota
  return chat.selectedSessionCodexProviderId && quota?.providerId === chat.selectedSessionCodexProviderId
    && quota.owner === auth.userId ? quota.data?.windows || [] : []
})
const resetTime = (seconds) => new Date(seconds * 1000).toLocaleString('de-DE', { dateStyle: 'short', timeStyle: 'short' })
const usage = computed(() => statistics.value?.data)
const missingUsage = computed(() => usage.value?.callsWithUsage < usage.value?.modelCalls)
const missingCache = computed(() => usage.value?.callsWithCache < usage.value?.modelCalls)
const count = (value) => formatMetricInteger(value) ?? '–'
const metrics = computed(() => [
  { label: 'Modellaufrufe', value: count(usage.value?.modelCalls) },
  ...(allModels.value ? [{ label: 'Nutzeranfragen', value: count(chat.current?.userRequestCount) }] : []),
  { label: 'Prompt-Cache-Quote', value: usage.value?.cacheHitPercentage == null ? '–' : `${usage.value.cacheHitPercentage} %` },
  { label: 'Eingabetokens', value: count(usage.value?.inputTokens) },
  { label: 'Ausgabetokens', value: count(usage.value?.outputTokens) },
  { label: 'Cache gelesen (Tokens)', value: count(usage.value?.cachedInputTokens) },
  { label: 'Cache geschrieben (Tokens)', value: count(usage.value?.cacheWriteInputTokens) }
])

watch([sessionId, modelFilter, () => chat.currentHistoryRevision, () => chat.running || Boolean(chat.current?.activeRun), retry], ([id, modelId], _previous, onCleanup) => {
  if (!id || modelId === undefined) return
  const request = new AbortController()
  onCleanup(() => request.abort())
  void chat.loadSessionStatistics(id, modelId, request.signal)
}, { immediate: true })
</script>

<style scoped>
.session-statistics__model {
  overflow-wrap: anywhere;
}
</style>
