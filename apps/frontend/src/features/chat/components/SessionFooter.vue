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
    <span v-if="quotaWindows.length" class="text-caption app-muted q-my-xs q-ml-sm">
      Codex: {{ quotaWindows.map(window => `${window.remainingPercent} % übrig${window.label ? ` (${window.label})` : ''}`).join(' · ') }}
    </span>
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
  return (quota.data?.windows || []).map(window => ({ ...window, label: codexWindowLabel(window.windowSeconds) }))
})

watch([sessionId, modelId, running, () => chat.current?.latestModelContext], ([id, model], _previous, onCleanup) => {
  if (!id || !model) return
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  void chat.loadSessionModelContext(id, model, controller.signal)
}, { immediate: true })

watch([providerId, () => auth.userId, () => controlCenter.open, running], ([id, owner, open], _previous, onCleanup) => {
  if (!id || !owner || !open) return
  const controller = new AbortController()
  const refresh = () => {
    if (document.visibilityState === 'visible') void providers.fetchCodexQuota(id, controller.signal)
  }
  refresh()
  const timer = setInterval(refresh, 60_000)
  onCleanup(() => {
    clearInterval(timer)
    controller.abort()
  })
}, { immediate: true })
</script>
