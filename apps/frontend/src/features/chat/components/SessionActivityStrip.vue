<template>
  <div v-if="todos.length || subagents.length || shellJobs.length || $slots.end" class="session-activity">
    <div class="row no-wrap items-center session-activity__chips">
      <SessionActivityChip
        v-if="todos.length"
        icon="checklist"
        :aria-label="`Aufgaben · ${completedCount} von ${todos.length} erledigt`"
        :expanded="selected === 'todos'"
        :aria-controls="selected === 'todos' ? detailsId : undefined"
        @click="toggle('todos')"
      >
        <span class="session-activity__label">Aufgaben ·</span>
        <span class="session-activity__count session-activity__count--tasks">{{ completedCount }}/{{ todos.length }}</span>
      </SessionActivityChip>
      <SessionActivityChip
        v-if="subagents.length"
        icon="account_tree"
        :aria-label="`Subagenten · ${subagents.length} aktiv`"
        :expanded="selected === 'subagents'"
        :aria-controls="selected === 'subagents' ? detailsId : undefined"
        @click="toggle('subagents')"
      >
        <span class="session-activity__label">Subagenten ·</span>
        <span class="session-activity__count">{{ subagents.length }}</span>
        <span class="session-activity__label">aktiv</span>
      </SessionActivityChip>
      <div v-if="shellJobs.length" class="session-activity__jobs row no-wrap items-center q-py-xs">
        <SessionActivityChip
          v-for="job in shellJobs" :key="job.id"
          icon="terminal"
          :aria-label="`Shell: ${job.command || 'Befehl'} · ${shellJobStatus(job)}`"
          :expanded="job.id === selectedJob?.id"
          :aria-controls="job.id === selectedJob?.id ? detailsId : undefined"
          @click="toggle(job.id)"
        >
          <span class="ellipsis">{{ shellCommandPreview(job.command) || 'Shell-Befehl' }}</span>
          <template #action>
            <q-btn
              v-if="!shellStopDisabled && shellJobHasAction(job, 'stop')"
              dense round flat size="sm"
              class="col-auto q-mr-xs"
              :aria-label="`Shell-Befehl stoppen: ${job.command || 'Befehl'}`"
              :disable="pendingJobs.has(job.id)"
              @click="emit('shell-job-action', job, 'stop')"
            >
              <q-icon name="crop_square" color="negative" aria-hidden="true" />
            </q-btn>
          </template>
        </SessionActivityChip>
      </div>
      <div v-if="$slots.end" class="session-activity__end"><slot name="end" /></div>
    </div>
    <q-card v-if="selected" :id="detailsId" flat class="session-activity__details app-surface overflow-hidden q-mb-xs">
      <div v-if="selectedJob" role="region" aria-label="Shell-Ausgabe">
        <ShellToolOutput
          :key="selectedJob.id"
          class="no-border-radius"
          :session-id="sessionId"
          :job-id="selectedJob.id"
          :command="selectedJob.command || ''"
        />
      </div>
      <template v-else-if="selected === 'todos'">
        <q-linear-progress
          :value="completedCount / todos.length"
          :color="completedCount === todos.length ? 'positive' : 'primary'"
          size="2px"
          aria-label="Aufgabenfortschritt"
        />
        <div class="session-activity__list column no-wrap scroll q-pa-xs" role="list" aria-label="Aufgaben dieser Session" aria-live="polite">
          <div v-for="(todo, index) in todos" :key="index" class="session-activity__todo row no-wrap items-start col-auto q-px-xs" :class="{ 'text-weight-medium': todo.status === 'in_progress' }" role="listitem">
            <q-icon
              :name="statusIcon[todo.status]"
              :color="todo.status === 'completed' ? 'positive' : todo.status === 'in_progress' ? 'primary' : undefined"
              size="18px"
              role="img"
              aria-hidden="false"
              :aria-label="statusLabel[todo.status]"
              class="col-auto"
            />
            <span class="session-activity__todo-text" :class="{ 'text-strike app-muted': ['completed', 'cancelled'].includes(todo.status) }">{{ todo.content }}</span>
          </div>
        </div>
      </template>
      <div v-else class="session-activity__list scroll q-pa-xs">
        <SubagentRows :children="subagents" />
      </div>
    </q-card>
  </div>
</template>

<script setup>
import { computed, ref, useId, watch } from 'vue'
import SessionActivityChip from 'src/features/chat/components/SessionActivityChip.vue'
import ShellToolOutput from 'src/features/chat/components/ShellToolOutput.vue'
import SubagentRows from 'src/features/subagents/SubagentRows.vue'
import { shellJobHasAction, shellJobStatus } from 'src/features/chat/shell-jobs'
import { shellCommandPreview } from 'src/features/chat/tool-display'

const props = defineProps({
  sessionId: { type: String, default: null },
  todos: { type: Array, default: () => [] },
  subagents: { type: Array, default: () => [] },
  shellJobs: { type: Array, default: () => [] },
  pendingJobs: { type: Set, default: () => new Set() },
  shellStopDisabled: Boolean
})
const emit = defineEmits(['shell-job-action'])
const detailsId = useId()
const selected = ref(null)
const selectedJob = computed(() => props.shellJobs.find(job => job.id === selected.value))
function toggle(section) {
  selected.value = selected.value === section ? null : section
}
watch(() => [props.todos.length, props.subagents.length, selectedJob.value], ([todos, subagents, job]) => {
  if (!(selected.value === 'todos' ? todos : selected.value === 'subagents' ? subagents : job)) selected.value = null
})

const statusIcon = {
  pending: 'radio_button_unchecked',
  in_progress: 'pending',
  completed: 'check_circle',
  cancelled: 'remove_circle_outline'
}
const statusLabel = {
  pending: 'Offen',
  in_progress: 'In Bearbeitung',
  completed: 'Erledigt',
  cancelled: 'Abgebrochen'
}
const completedCount = computed(() => props.todos.filter((todo) => todo.status === 'completed').length)
</script>

<style scoped>
.session-activity {
  container-type: inline-size;
  display: flex;
  flex-direction: column-reverse;
}

.session-activity__chips {
  gap: 8px;
}

.session-activity__jobs {
  min-width: 0;
  overflow-x: auto;
  gap: 8px;
  pointer-events: auto;
}

.session-activity__jobs :deep(.session-activity__chip-frame) {
  flex: 0 0 auto;
  max-width: min(14rem, 42cqw);
}

.session-activity__count {
  font-variant-numeric: tabular-nums;
}

.session-activity__count--tasks {
  min-width: 6ch;
  text-align: center;
}

.session-activity__end {
  flex: 0 0 40px;
  min-height: 40px;
  margin-inline-start: auto;
}

.session-activity__details {
  pointer-events: auto;
  border: 1px solid var(--app-surface-border);
}

@container (max-width: 22rem) {
  .session-activity__label {
    display: none;
  }
}

.session-activity__list {
  min-width: 0;
  max-height: min(20dvh, 160px);
}

.session-activity__todo {
  min-width: 0;
  min-height: 24px;
  gap: 8px;
  font-size: 0.75rem;
  line-height: 20px;
}

.session-activity__todo-text {
  min-width: 0;
  overflow-wrap: anywhere;
}
</style>
