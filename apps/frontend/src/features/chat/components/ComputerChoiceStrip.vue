<template>
  <div v-if="computers.length">
    <div class="row no-wrap items-center q-gutter-xs scroll" role="group" aria-label="Computer auswählen">
      <q-btn
        v-for="computer in computers" :key="computer.id"
        rounded dense unelevated no-caps no-wrap size="sm"
        class="col-auto q-px-sm text-weight-regular"
        :class="session.preferredExecutionAgentId === computer.id ? 'app-surface-tonal text-primary' : 'computer-choice app-muted'"
        :disable="disabled || (computer.updateRequired && session.preferredExecutionAgentId !== computer.id)"
        :aria-pressed="session.preferredExecutionAgentId === computer.id"
        :aria-label="`${agentDisplayName(computer)}: ${computer.updateRequired ? UPDATE_REQUIRED : computer.connected ? 'Online' : 'Offline'}. ${session.preferredExecutionAgentId === computer.id ? 'Computer abwählen' : 'Computer auswählen'}`"
        @click="selectComputer(computer)"
      >
        <q-icon v-if="computer.updateRequired" name="system_update" color="warning" size="16px" class="q-mr-xs" />
        <q-icon v-else :name="computer.connected ? 'computer' : 'desktop_access_disabled'" :color="computer.connected ? 'positive' : undefined" size="16px" class="q-mr-xs" />
        <span class="text-caption">{{ agentChoiceLabel(computer) }}</span>
      </q-btn>
    </div>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import { agentChoiceLabel, agentDisplayName, UPDATE_REQUIRED } from 'src/features/computers/display'
import { useExecutionAgentStore } from 'stores/execution-agents'

const props = defineProps({ session: { type: Object, required: true }, disabled: Boolean })
const emit = defineEmits(['update'])
const agents = useExecutionAgentStore()
const computers = computed(() => {
  const items = [...agents.items]
  const selectedId = props.session.preferredExecutionAgentId
  if (agents.loaded && selectedId && !agents.byId(selectedId)) {
    items.push({ id: selectedId, alias: 'Nicht verfügbarer Computer', connected: false })
  }
  return items.sort((left, right) => Number(Boolean(right.connected)) - Number(Boolean(left.connected)))
})

function selectComputer(computer) {
  if (props.disabled) return
  const selected = props.session.preferredExecutionAgentId !== computer.id
  emit('update', {
    preferred_execution_agent_id: selected ? computer.id : null,
    current_directory: selected ? computer.homeDirectory || null : null
  })
}
</script>

<style scoped>
.computer-choice {
  background: var(--app-surface);
}
</style>
