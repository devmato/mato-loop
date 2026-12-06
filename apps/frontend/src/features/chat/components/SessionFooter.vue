<template>
  <div v-if="chat.current" class="row items-center q-px-md q-py-xs">
    <q-btn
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
    <div v-if="quotaWindows.length" class="row items-center q-px-xs q-my-xs text-caption app-muted" role="group" aria-label="Codex-Kontingent">
      <q-icon name="speed" size="18px" class="q-mx-xs" aria-hidden="true">
        <q-tooltip>Codex-Kontingent</q-tooltip>
      </q-icon>
      <div v-for="(window, index) in quotaWindows" :key="index" class="row items-center no-wrap text-no-wrap q-mr-sm">
        <span>{{ window.label === 'Woche' ? 'W' : window.label }}</span>
        <q-linear-progress
          :value="window.remainingPercent / 100"
          :aria-label="`Codex: ${window.label} – verbleibendes Kontingent`"
          :aria-valuetext="`${window.remainingPercent} Prozent übrig`"
          size="4px"
          rounded
          class="control-center__resource-progress q-mx-xs"
        />
        <span aria-hidden="true">{{ window.remainingPercent }} %</span>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, watch } from 'vue'
import { useAuthStore } from 'stores/auth'
import { useChatStore } from 'src/features/chat/store'
import { codexWindowLabel } from 'src/features/chat/codex-quota'
import { useProviderStore } from 'src/features/providers/store'
import { useControlCenterStore } from 'stores/control-center'
import { formatMetricInteger, modelContextPercentage } from 'src/utils/resource-metrics'

defineOptions({ name: 'SessionFooter' })

const chat = useChatStore()
const controlCenter = useControlCenterStore()
const providers = useProviderStore()
const auth = useAuthStore()
const sessionId = computed(() => chat.current?.id)
const modelId = computed(() => chat.selectedSessionModel?.id)
const providerId = computed(() => chat.selectedSessionCodexProviderId)
const running = computed(() => chat.running || Boolean(chat.current?.activeRun))
const context = computed(() => chat.selectedSessionContext)
const contextPercentage = computed(() => modelContextPercentage(context.value))
const contextLabel = computed(() => contextPercentage.value === null ? '–' : `≈ ${contextPercentage.value} %`)
const contextProgress = computed(() => Math.min((contextPercentage.value ?? 0) / 100, 1))
const contextDescription = computed(() => contextPercentage.value === null
  ? 'Keine Kontextmessung'
  : `Letzte Kontextmessung: ≈ ${formatMetricInteger(context.value.estimatedInputTokens)} / ${formatMetricInteger(context.value.inputBudgetTokens)} Tokens`)
const quotaWindows = computed(() => {
  const quota = providers.codexQuota
  if (!providerId.value || quota?.providerId !== providerId.value || quota.owner !== auth.userId) return []
  return (quota.data?.windows || []).map(window => ({ ...window, label: codexWindowLabel(window.windowSeconds) || 'Limit' }))
})

watch([sessionId, modelId, running, () => chat.current?.latestModelContext], ([id, model], _previous, onCleanup) => {
  if (!id || !model) return
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  void chat.loadSessionModelContext(id, model, controller.signal)
}, { immediate: true })
</script>
