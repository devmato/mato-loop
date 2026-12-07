<template>
  <div
    v-if="composer ? contextPercentage !== null || cacheLabel || quotaWindows.length : chat.current"
    class="row items-center"
    :class="composer ? 'composer-status q-mt-sm q-px-sm q-pt-xs text-caption app-muted app-surface' : 'q-px-md q-py-xs'"
  >
    <div v-if="composer && (contextPercentage !== null || cacheLabel)" class="row items-center no-wrap">
      <button
        v-if="contextPercentage !== null"
        type="button"
        class="composer-status__context"
        :aria-label="contextDescription"
        @mouseenter="contextHint = true" @mouseleave="contextHint = false"
        @focus="contextHint = true" @blur="contextHint = false" @click="contextHint = true"
        @keydown.esc="contextHint = false"
      >
        <q-linear-progress :value="contextProgress" color="primary" size="3px" rounded aria-hidden="true" />
        <q-tooltip v-model="contextHint" no-parent-event anchor="top middle" self="bottom middle">{{ contextDescription }}</q-tooltip>
      </button>
      <span v-if="cacheLabel" class="row items-center no-wrap text-no-wrap" :class="{ 'q-ml-sm': contextPercentage !== null }">
        <q-separator v-if="contextPercentage !== null" vertical class="q-mr-sm" />
        <q-icon name="storage" size="14px" class="q-mr-xs" aria-hidden="true" />
        <span class="app-sr-only">Cache-Quote des letzten Modellaufrufs: </span>{{ cacheLabel }}
      </span>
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
    <div v-if="quotaWindows.length" class="row items-center q-ml-auto q-pl-sm text-no-wrap" role="group" :aria-label="quotaDescription">
      <q-icon name="speed" size="18px" class="q-mx-xs" aria-hidden="true">
        <q-tooltip>{{ quotaDescription }}</q-tooltip>
      </q-icon>
      <q-icon v-if="quota?.stale" name="schedule" size="14px" aria-hidden="true" />
      <div v-for="(window, index) in quotaWindows" :key="index" class="row items-center no-wrap q-ml-xs" :aria-label="`${window.label} – ${window.remainingPercent} Prozent übrig`" role="group">
        <span>{{ window.label === 'Woche' ? 'W' : window.label }}</span>
        <q-linear-progress
          :value="window.remainingPercent / 100"
          aria-hidden="true"
          color="primary"
          size="4px"
          rounded
          class="control-center__resource-progress composer-status__quota-bar q-mx-xs"
        />
        <span class="composer-status__quota-value" aria-hidden="true">{{ window.remainingPercent }} %</span>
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
const contextHint = ref(false)
const sessionId = computed(() => chat.current?.id)
const modelId = computed(() => chat.selectedSessionModel?.id)
const providerId = computed(() => props.composer ? chat.selectedSessionQuotaProviderId : null)
const running = computed(() => chat.running || Boolean(chat.current?.activeRun))
const context = computed(() => chat.selectedSessionContext)
const contextPercentage = computed(() => modelContextPercentage(context.value))
const contextLabel = computed(() => contextPercentage.value === null ? '–' : `≈ ${contextPercentage.value} %`)
const contextProgress = computed(() => Math.min((contextPercentage.value ?? 0) / 100, 1))
const cacheLabel = computed(() => context.value?.cacheHitPercentage == null ? null : `${context.value.cacheHitPercentage} %`)
const contextDescription = computed(() => contextPercentage.value === null
  ? 'Keine Kontextmessung'
  : `Letzte Kontextmessung: ≈ ${formatMetricInteger(context.value.estimatedInputTokens)} / ${formatMetricInteger(context.value.inputBudgetTokens)} Tokens (${contextPercentage.value} %)`)
const activeQuota = useAccountQuota(providerId, sessionId)
const quota = computed(() => activeQuota.value?.data)
const quotaWindows = computed(() => (quota.value?.windows || [])
  .map(window => ({ ...window, label: quotaWindowLabel(window.windowSeconds) || 'Limit' })))
const quotaDescription = computed(() => {
  const provider = (providers.availableProviders || providers.providers).find(item => item.id === providerId.value)
  return `${provider?.name || 'Provider'}-Kontingent${quota.value?.stale ? ' · Letzter bekannter Stand' : ''}`
})

watch([sessionId, modelId, running, () => chat.current?.latestModelContext], ([id, model], _previous, onCleanup) => {
  if (!id || !model) return
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  void chat.loadSessionModelContext(id, model, controller.signal)
}, { immediate: true })
</script>

<style scoped>
.composer-status {
  padding-block-end: max(4px, env(safe-area-inset-bottom));
  border-radius: 8px 8px 0 0;
  container-type: inline-size;
}

.composer-status__context {
  display: grid;
  align-items: center;
  width: 68px;
  min-height: 20px;
  padding: 0;
  border: 0;
  background: transparent;
  cursor: help;
}

.composer-status__quota-value {
  margin-inline-start: 2px;
}

@container (max-width: 325px) {
  .composer-status__quota-bar {
    display: none;
  }
}

@container (max-width: 245px) {
  .composer-status__context {
    width: 40px;
  }
}
</style>
