<template>
  <div
    v-if="composer ? statusMetrics.length || quotaWindows.length : chat.current"
    class="row items-center"
    :class="composer ? 'composer-status q-mt-sm q-pt-xs text-caption app-muted' : 'q-px-md q-py-xs'"
  >
    <div v-if="composer && statusMetrics.length" class="row items-center no-wrap">
      <button
        v-for="metric in statusMetrics"
        :key="metric.icon"
        type="button"
        class="composer-status__metric row items-center no-wrap text-no-wrap"
        :aria-label="metric.description"
        @mouseenter="activeHint = metric.icon" @mouseleave="hideHint(metric.icon)"
        @focus="activeHint = metric.icon" @blur="hideHint(metric.icon)" @click="activeHint = metric.icon"
        @keydown.esc="hideHint(metric.icon)"
      >
        <q-icon :name="metric.icon" size="14px" aria-hidden="true" />
        <q-linear-progress :value="metric.progress" :color="metric.color" size="4px" rounded class="composer-status__bar" aria-hidden="true" />
        <span aria-hidden="true">{{ metric.label }}</span>
        <q-tooltip :model-value="activeHint === metric.icon" no-parent-event anchor="top middle" self="bottom middle">{{ metric.description }}</q-tooltip>
      </button>
    </div>
    <q-btn
      v-if="!composer"
      flat dense no-caps
      class="text-caption app-muted"
      :aria-label="`Kontext ${contextLabel} · Session-Statistik öffnen`"
      @click="controlCenter.sessionSection = 'statistics'"
    >
      <q-icon name="token" size="18px" class="q-mr-xs" aria-hidden="true" />
      <q-linear-progress
        v-if="contextPercentage !== null"
        :value="contextProgress"
        size="4px"
        rounded
        class="control-center__resource-progress q-mr-xs"
        aria-hidden="true"
      />
      <span>{{ contextLabel }}</span>
      <q-tooltip>{{ contextDescription }} · Session-Statistik öffnen</q-tooltip>
    </q-btn>
    <div v-if="quotaWindows.length" class="composer-status__quota row items-center no-wrap text-no-wrap" role="group" :aria-label="quotaDescription">
      <q-icon name="speed" size="16px" aria-hidden="true">
        <q-tooltip>{{ quotaDescription }}</q-tooltip>
      </q-icon>
      <span class="ellipsis" :title="quotaProviderName">{{ quotaProviderName }}</span>
      <q-icon v-if="quota?.stale" name="schedule" size="14px" aria-hidden="true" />
      <div v-for="(window, index) in quotaWindows" :key="index" class="row items-center no-wrap" :aria-label="`${window.label} – ${window.remainingPercent} Prozent übrig`" role="group">
        <span>{{ window.shortLabel }}</span>
        <q-linear-progress
          :value="window.remainingPercent / 100"
          aria-hidden="true"
          color="primary"
          size="4px"
          rounded
          class="composer-status__bar composer-status__quota-bar q-mx-xs"
        />
        <span aria-hidden="true">{{ window.remainingPercent }} %</span>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { useChatStore } from 'src/features/chat/store'
import { quotaWindowLabel, useAccountQuota } from 'src/features/providers/account-quota'
import { useProviderStore } from 'src/features/providers/store'
import { useControlCenterStore } from 'stores/control-center'
import { formatMetricInteger, modelContextPercentage } from 'src/utils/resource-metrics'

defineOptions({ name: 'SessionFooter' })
const props = defineProps({ composer: Boolean })

const chat = useChatStore()
const controlCenter = useControlCenterStore()
const providers = useProviderStore()
const activeHint = ref(null)
const sessionId = computed(() => chat.current?.id)
const modelId = computed(() => chat.selectedSessionModel?.id)
const providerId = computed(() => props.composer ? chat.selectedSessionQuotaProviderId : null)
const running = computed(() => chat.running || Boolean(chat.current?.activeRun))
const context = computed(() => chat.selectedSessionContext)
const contextPercentage = computed(() => modelContextPercentage(context.value))
const contextLabel = computed(() => contextPercentage.value === null ? '–' : `≈ ${contextPercentage.value} %`)
const contextProgress = computed(() => Math.min((contextPercentage.value ?? 0) / 100, 1))
const contextDescription = computed(() => contextPercentage.value === null
  ? 'Keine Kontextmessung'
  : `Letzte Kontextmessung: ≈ ${formatMetricInteger(context.value.estimatedInputTokens)} / ${formatMetricInteger(context.value.inputBudgetTokens)} Tokens (${contextPercentage.value} %)`)
const statusMetrics = computed(() => {
  const cachePercentage = context.value?.cacheHitPercentage
  return [
    ...(contextPercentage.value === null ? [] : [{
      icon: 'article', color: 'primary', label: contextLabel.value, progress: contextProgress.value,
      description: contextDescription.value
    }]),
    ...(cachePercentage == null ? [] : [{
      icon: 'storage', color: 'teal-5', label: `${cachePercentage} %`, progress: cachePercentage / 100,
      description: `Cache-Quote: ${cachePercentage} % der Eingabetokens des letzten Modellaufrufs wurden aus dem Cache gelesen`
    }])
  ]
})
const activeQuota = useAccountQuota(providerId, sessionId)
const quota = computed(() => activeQuota.value?.data)
const quotaWindows = computed(() => (quota.value?.windows || []).map(window => {
  const label = quotaWindowLabel(window.windowSeconds) || 'Limit'
  const shortLabel = label === 'Woche' ? 'W' : label.endsWith(' h') ? label.replace(' h', 'H') : label
  return { ...window, label, shortLabel }
}))
const quotaProviderName = computed(() => (providers.availableProviders || providers.providers)
  .find(item => item.id === providerId.value)?.name || 'Provider')
const quotaDescription = computed(() => `${quotaProviderName.value} · Kontingent${quota.value?.stale ? ' · Letzter bekannter Stand' : ''}`)

function hideHint(icon) {
  if (activeHint.value === icon) activeHint.value = null
}

watch([sessionId, modelId, running, () => chat.current?.latestModelContext], ([id, model], _previous, onCleanup) => {
  if (!id || !model) return
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  void chat.loadSessionModelContext(id, model, controller.signal)
}, { immediate: true })
</script>

<style scoped>
.composer-status {
  border-top: 1px solid var(--app-surface-border);
  container-type: inline-size;
  gap: 4px 16px;
  font-variant-numeric: tabular-nums;
}

.composer-status__metric {
  gap: 6px;
  min-height: 20px;
  padding: 0;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  cursor: help;
}

.composer-status__metric + .composer-status__metric {
  border-inline-start: 1px solid var(--app-surface-border);
  margin-inline-start: 10px;
  padding-inline-start: 10px;
}

.composer-status__quota {
  max-width: 100%;
  min-width: 0;
  margin-inline-start: auto;
  gap: 8px;
}

.composer-status__quota > .q-icon {
  flex: none;
}

.composer-status__bar {
  width: 52px;
  flex: none;
}

@container (max-width: 590px) {
  .composer-status__bar {
    width: 37px;
  }
}

@container (max-width: 440px) {
  .composer-status__quota {
    flex-basis: 100%;
    margin-inline-start: 0;
  }
}

@container (max-width: 275px) {
  .composer-status__quota-bar {
    display: none;
  }
}
</style>
