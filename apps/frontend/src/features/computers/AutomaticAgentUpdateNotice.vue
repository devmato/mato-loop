<template>
  <AppNotice
    v-if="summary && !onDevicesPage"
    icon="system_update" :tone="hasIssues ? 'warning' : 'info'" title="Agent-Updates"
    @dismiss="dismiss"
  >
    <div role="status" class="app-muted">
      {{ summary.finished }} von {{ summary.total }} {{ hasIssues ? 'bearbeitet' : 'abgeschlossen' }}
      <template v-if="summary.failed"> · {{ summary.failed }} fehlgeschlagen</template>
      <template v-if="summary.unknown"> · {{ summary.unknown }} unbestätigt</template>
      <template v-if="summary.retry"> · {{ summary.retry }} warten auf erneuten Versuch</template>
    </div>
    <q-linear-progress
      :value="summary.finished / summary.total" :color="hasIssues ? 'warning' : 'info'"
      rounded size="4px" class="q-my-xs" aria-hidden="true"
    />
    <template #actions>
      <q-btn flat dense no-caps color="primary" label="Zu den Geräten" :to="devicesRoute" />
    </template>
  </AppNotice>
</template>

<script setup>
import { computed, onBeforeUnmount, watch } from 'vue'
import { useRoute } from 'vue-router'
import AppNotice from 'src/shared/ui/AppNotice.vue'
import { createAutomaticAgentUpdateSummary } from './automatic-updates'
import { MAINTENANCE_LIMIT_MS, useExecutionAgentStore } from './store'

defineOptions({ name: 'AutomaticAgentUpdateNotice' })

const route = useRoute()
const devicesRoute = { name: 'settings-execution-agents', query: { tab: 'devices' } }
const onDevicesPage = computed(() => route.name === devicesRoute.name && route.query.tab === devicesRoute.query.tab)
const agents = useExecutionAgentStore()
const { summary, sync, dismiss, dispose } = createAutomaticAgentUpdateSummary(MAINTENANCE_LIMIT_MS)
const hasIssues = computed(() => Boolean(summary.value?.failed || summary.value?.unknown))

watch([() => agents.items, () => agents.installationTarget?.revision],
  ([items, revision]) => sync(items, revision), { immediate: true, flush: 'sync' })
onBeforeUnmount(dispose)
</script>
