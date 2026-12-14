<template>
  <div
    v-if="composer || chat.current"
    class="row items-center"
    :class="composer ? 'composer-status q-mt-sm q-pt-xs text-caption app-muted' : 'q-px-md q-py-xs'"
  >
    <div v-if="composer" class="row items-center no-wrap">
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
        <span class="composer-status__percent" aria-hidden="true">{{ metric.label }}</span>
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
    <div v-if="provider" class="composer-status__quota row items-center justify-end no-wrap text-no-wrap">
      <q-icon v-if="quotaWindows.length" name="speed" size="16px" aria-hidden="true" />
      <div
        v-for="window in quotaWindows" :key="window.hint"
        class="row items-center no-wrap" role="group" :aria-label="window.description"
        :tabindex="window.resetLabel ? 0 : undefined"
        @mouseenter="window.resetLabel && (activeHint = window.hint)" @mouseleave="hideHint(window.hint)"
        @focus="activeHint = window.hint" @blur="hideHint(window.hint)"
        @click="window.resetLabel && (activeHint = window.hint)" @keydown.esc="hideHint(window.hint)"
      >
        <span>{{ window.shortLabel }}</span>
        <q-linear-progress
          :value="(window.remainingPercent ?? 0) / 100"
          aria-hidden="true"
          color="primary"
          size="4px"
          rounded
          class="composer-status__bar composer-status__quota-bar q-mx-xs"
        />
        <span class="composer-status__percent" aria-hidden="true">{{ window.remainingPercent == null ? '–' : `${window.remainingPercent} %` }}</span>
        <q-tooltip v-if="window.resetLabel" :model-value="activeHint === window.hint" no-parent-event anchor="top middle" self="bottom middle">{{ window.resetLabel }}</q-tooltip>
      </div>
      <component
        v-if="sessionUsage" :is="partialUsageHint ? 'button' : 'div'"
        class="row items-center no-wrap" :class="{ 'composer-status__metric': partialUsageHint }"
        :type="partialUsageHint ? 'button' : undefined" :role="partialUsageHint ? undefined : 'group'"
        :aria-label="sessionUsageDescription" :tabindex="creditHint && !partialUsageHint ? 0 : undefined"
        @mouseenter="sessionUsageHint && (activeHint = 'usage')" @mouseleave="hideHint('usage')"
        @focus="activeHint = 'usage'" @blur="hideHint('usage')"
        @click="sessionUsageHint && (activeHint = 'usage')" @keydown.esc="hideHint('usage')"
      >
        <span aria-hidden="true">{{ sessionUsageText }}</span>
        <q-icon v-if="partialUsageHint" name="info_outline" size="14px" aria-hidden="true" />
        <q-tooltip v-if="sessionUsageHint" :model-value="activeHint === 'usage'" no-parent-event anchor="top middle" self="bottom middle">{{ sessionUsageHint }}</q-tooltip>
      </component>
      <span :key="provider.name" class="composer-status__provider ellipsis" @mouseenter="showProviderTitle">{{ provider.name }}</span>
    </div>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { lastAssistantMessage } from 'src/features/chat/state'
import { useChatStore } from 'src/features/chat/store'
import { quotaWindowLabel, useAccountQuota } from 'src/features/providers/account-quota'
import { useProviderStore } from 'src/features/providers/store'
import { formatProviderUsage, formatProviderUsageValue, providerUsageLabel } from 'src/features/settings/token-usage-store'
import { useControlCenterStore } from 'stores/control-center'
import { formatMetricInteger, modelContextPercentage } from 'src/utils/resource-metrics'

defineOptions({ name: 'SessionFooter' })
const props = defineProps({ composer: Boolean, session: Object })

const chat = useChatStore()
const providers = useProviderStore()
const controlCenter = useControlCenterStore()
const activeHint = ref(null)
const resetDateTime = new Intl.DateTimeFormat('de-DE', { dateStyle: 'medium', timeStyle: 'short' })
const sessionId = computed(() => props.composer ? props.session?.id : chat.current?.id)
const model = computed(() => props.composer ? chat.modelForSession(props.session) : chat.selectedSessionModel)
const modelId = computed(() => model.value?.id)
const provider = computed(() => props.composer ? (providers.availableProviders || providers.providers)
  .find(item => item.id === model.value?.providerId) : null)
const quotaProviderId = computed(() => provider.value?.supportsAccountQuota && provider.value.enabled && provider.value.hasCredential
  ? provider.value.id : null)
const running = computed(() => chat.running || Boolean(chat.current?.activeRun))
const context = computed(() => chat.modelContextFor(sessionId.value, modelId.value))
const contextPercentage = computed(() => modelContextPercentage(context.value))
const contextLabel = computed(() => contextPercentage.value === null ? '–' : `≈ ${contextPercentage.value} %`)
const contextProgress = computed(() => Math.min((contextPercentage.value ?? 0) / 100, 1))
const contextDescription = computed(() => contextPercentage.value === null
  ? 'Keine Kontextmessung'
  : `Letzte Kontextmessung: ≈ ${formatMetricInteger(context.value.estimatedInputTokens)} / ${formatMetricInteger(context.value.inputBudgetTokens)} Tokens (${contextPercentage.value} %)`)
const modelStatistics = computed(() => chat.modelStatisticsFor(sessionId.value, modelId.value)?.data)
const sessionUsage = computed(() => modelStatistics.value?.providerUsage)
const creditHint = computed(() => sessionUsage.value?.unit === 'github_ai_credit' && sessionUsage.value.amount != null
  ? `${formatProviderUsage(sessionUsage.value)} · Verbrauchswert, kein Rechnungsbetrag` : null)
const partialUsageHint = computed(() => {
  const total = sessionUsage.value
  if (total?.amount == null || !total.missingAttempts) return null
  const data = total.source === 'estimated' ? 'Kostendaten' : 'Verbrauchsdaten'
  return `Für einige Aufrufe fehlen ${data}. Der Betrag enthält nur die erfassten Aufrufe.`
})
const sessionUsageHint = computed(() => [creditHint.value, partialUsageHint.value].filter(Boolean).join(' · '))
const sessionUsageText = computed(() => {
  const total = sessionUsage.value
  if (!total || total.amount == null) return '–'
  return `${total.source === 'estimated' ? '≈ ' : ''}${formatProviderUsageValue(total)}`
})
const sessionUsageDescription = computed(() => sessionUsage.value &&
  `${providerUsageLabel(sessionUsage.value)} dieser Session: ${sessionUsage.value.amount == null ? 'nicht verfügbar' : sessionUsageText.value}${sessionUsageHint.value ? ` · ${sessionUsageHint.value}` : ''}`)
const statusMetrics = computed(() => {
  const cachePercentage = modelStatistics.value?.cacheHitPercentage
  return [
    {
      icon: 'article', color: 'primary', label: contextPercentage.value === null ? '0 %' : contextLabel.value, progress: contextProgress.value,
      description: contextDescription.value
    },
    {
      icon: 'storage', color: 'teal-5', label: `${cachePercentage ?? 0} %`, progress: (cachePercentage ?? 0) / 100,
      description: cachePercentage == null ? 'Keine Cache-Messung'
        : `Cache-Quote: ${cachePercentage} % der gemessenen Eingabetokens dieses Modells in der Session kamen aus dem Cache`
    }
  ]
})
const activeQuota = useAccountQuota(quotaProviderId, sessionId, { keepExpiredWindows: true })
const quotaWindows = computed(() => {
  if (!quotaProviderId.value) return []
  const windows = activeQuota.value?.data?.windows
  return (windows?.length ? windows : [{}]).map((window, index) => {
    const label = quotaWindowLabel(window.windowSeconds)
    const shortLabel = label === 'Woche' ? 'W' : label?.endsWith(' h') ? label.replace(' h', 'H') : label
    const reset = window.resetAt * 1000
    const resetLabel = reset > Date.now() ? `Nächster Reset: ${resetDateTime.format(reset)}` : null
    const remaining = window.remainingPercent == null ? 'kein Wert verfügbar' : `${window.remainingPercent} Prozent übrig`
    return { ...window, shortLabel, hint: `quota-${index}`, resetLabel,
      description: `${label || 'Kontingent'} – ${remaining}${resetLabel ? ` · ${resetLabel}` : ''}` }
  })
})

function showProviderTitle({ currentTarget }) {
  currentTarget.title = currentTarget.scrollWidth > currentTarget.clientWidth ? provider.value.name : ''
}

function hideHint(icon) {
  if (activeHint.value === icon) activeHint.value = null
}

const loadedSessionId = computed(() => sessionId.value === chat.current?.id ? sessionId.value : null)
const latestContextMessageId = computed(() => running.value && controlCenter.open
  && controlCenter.activeContentId === 'session' && controlCenter.sessionSection === 'statistics'
  ? lastAssistantMessage(chat.current?.messages)?.id : null)
watch([loadedSessionId, modelId, running, () => chat.current?.latestModelContext, latestContextMessageId], ([id, model], _previous, onCleanup) => {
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

.composer-status__provider {
  max-inline-size: 15ch;
  min-inline-size: 0;
}

.composer-status__percent {
  min-inline-size: 5ch;
  text-align: end;
}

.composer-status__metric:first-child .composer-status__percent {
  min-inline-size: 7ch;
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
