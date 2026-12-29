<template>
  <div v-if="computers.length">
    <div class="row no-wrap items-center q-gutter-xs scroll" role="group" aria-label="Computer auswählen">
      <q-btn
        v-for="computer in computers" :key="computer.id"
        rounded dense unelevated no-caps no-wrap size="sm"
        class="col-auto q-px-sm text-weight-regular"
        :class="session.preferredExecutionAgentId === computer.id ? 'app-surface-tonal text-primary' : 'computer-choice app-muted'"
        :loading="waking === computer.id"
        :disable="disabled || (computer.updateRequired && session.preferredExecutionAgentId !== computer.id)"
        :aria-pressed="session.preferredExecutionAgentId === computer.id"
        :aria-label="`${agentDisplayName(computer)}: ${agentStatusLabel(computer)}. ${session.preferredExecutionAgentId === computer.id ? 'Computer abwählen' : 'Computer auswählen'}`"
        @click="selectComputer(session.preferredExecutionAgentId === computer.id ? null : computer.id)"
      >
        <q-icon v-if="computer.updateRequired" name="system_update" color="warning" size="16px" class="q-mr-xs" />
        <q-icon v-else :name="computer.integrated ? agentIcon(computer) : computer.connected ? 'computer' : 'desktop_access_disabled'" :color="computer.connected ? 'positive' : undefined" size="16px" class="q-mr-xs" />
        <span class="text-caption">{{ agentChoiceLabel(computer) }}</span>
      </q-btn>
    </div>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import { agentChoiceLabel, agentDisplayName, agentIcon, agentStatusLabel, canWake } from 'src/features/computers/display'
import { useComputerSelection } from '../computer-selection'
import { useExecutionAgentStore } from 'stores/execution-agents'

const props = defineProps({ session: { type: Object, required: true }, disabled: Boolean })
const emit = defineEmits(['update'])
const agents = useExecutionAgentStore()
const { waking, selectComputer } = useComputerSelection(props, emit)
const computers = computed(() => {
  const items = [...agents.items]
  const selectedId = props.session.preferredExecutionAgentId
  if (agents.loaded && selectedId && !agents.byId(selectedId)) {
    items.push({ id: selectedId, alias: 'Nicht verfügbarer Computer', connected: false })
  }
  const rank = item => item.connected ? 2 : canWake(item) ? 1 : 0
  return items.sort((left, right) => rank(right) - rank(left))
})
</script>

<style scoped>
.computer-choice {
  background: var(--app-surface);
}
</style>
