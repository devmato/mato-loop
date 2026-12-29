<template>
  <AppNotice v-for="job in copies.visible" :key="job.id" icon="file_copy" tone="info"
    :title="job.status === 'cancelling' ? 'Kopieren wird abgebrochen …' : `Kopieren · ${job.index} von ${job.count}`"
    @dismiss="job.dismissed = true">
    <div class="ellipsis">{{ computers(job) }}</div>
    <div class="ellipsis app-muted">{{ job.name }}</div>
    <q-linear-progress :value="job.total ? Math.min(job.bytes / job.total, 1) : 0" :indeterminate="!job.total"
      color="info" rounded size="4px" class="q-my-xs" aria-label="Kopierfortschritt" />
    <div v-if="job.total">{{ Math.min(Math.floor(100 * job.bytes / job.total), 100) }} % · {{ formatByteSize(job.bytes) }} / {{ formatByteSize(job.total) }}</div>
    <div v-else>{{ formatByteSize(job.bytes) }}</div>
    <div v-if="job.speed > 0 && job.status === 'running'" class="app-muted">{{ speedLabel(job) }}</div>
    <template #actions>
      <q-btn v-if="job.status === 'running'" flat dense no-caps color="primary" label="Abbrechen"
        :loading="job.pending" @click="copies.cancel(job.id)" />
    </template>
  </AppNotice>
</template>

<script setup>
import { onBeforeUnmount, watch } from 'vue'
import { Notify } from 'quasar'
import AppNotice from 'src/shared/ui/AppNotice.vue'
import { useExecutionAgentStore } from 'stores/execution-agents'
import { agentDisplayName } from 'src/features/computers/display'
import { apiErrorMessage } from 'src/utils/api-errors'
import { backendUnavailable } from 'src/utils/notifications'
import { formatByteSize } from 'src/utils/resource-metrics'
import { useCopyJobsStore } from '../copy-jobs'

const props = defineProps({ owner: { type: String, required: true } })
const copies = useCopyJobsStore()
const agents = useExecutionAgentStore()

function computers({ sourceAgentId, destinationAgentId }) {
  const name = id => agentDisplayName(agents.byId(id)) || 'Computer'
  return sourceAgentId === destinationAgentId ? name(sourceAgentId) : `${name(sourceAgentId)} → ${name(destinationAgentId)}`
}

function speedLabel({ bytes, total, speed }) {
  const rate = `${formatByteSize(speed)}/s`
  if (!(total > bytes)) return rate
  const seconds = Math.ceil((total - bytes) / speed)
  return `${rate} · noch ca. ${seconds < 60 ? `${seconds} s` : `${Math.ceil(seconds / 60)} min`}`
}

watch(() => copies.finished, job => {
  if (!job) return
  const count = `${job.completed.length} von ${job.count} kopiert.`
  if (job.status === 'completed') {
    Notify.create({ type: 'positive', message: job.count === 1 ? `Als „${job.completed[0].split('/').at(-1)}“ kopiert.` : count })
  } else if (job.status === 'cancelled') {
    Notify.create({ type: 'info', message: `Abgebrochen. ${count}` })
  } else if (job.status === 'failed' && job.error !== 'executionAgent.outcomeUnknown') {
    const reason = apiErrorMessage({ code: job.error, params: {} }, 'Kopieren fehlgeschlagen.')
    Notify.create({ type: 'negative', message: `${count} ${reason}` })
  } else {
    Notify.create({ type: 'warning', message: `Ergebnis unklar. ${job.completed.length} von ${job.count} bestätigt. Prüfe den Zielordner, bevor du erneut kopierst.` })
  }
}, { flush: 'sync' })

watch(() => props.owner, copies.bind, { immediate: true, flush: 'sync' })
watch(backendUnavailable, offline => { if (!offline) void copies.refresh() })
window.addEventListener('matoloop:backend-reconnected', copies.refresh)
onBeforeUnmount(() => {
  window.removeEventListener('matoloop:backend-reconnected', copies.refresh)
  copies.bind(null)
})
</script>
