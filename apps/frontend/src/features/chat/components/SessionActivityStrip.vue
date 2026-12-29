<template>
  <div v-if="todos.length || subagents.length || wakeup || shellJobs.length || compacting || $slots.end" class="session-activity">
    <div class="row no-wrap items-center session-activity__controls">
      <div class="col row no-wrap items-center" @wheel="onChipsWheel">
        <q-resize-observer :debounce="0" @resize="updateArrows" />
        <q-btn
          v-if="hasOverflow" dense round unelevated size="sm" icon="chevron_left"
          class="col-auto app-surface all-pointer-events touch-hide" :class="{ invisible: !canScrollLeft }"
          :aria-controls="chipsId" aria-label="Aktivitäten nach links scrollen" @click="scrollChips(-1)"
        />
        <div :id="chipsId" ref="viewport" class="col-shrink scroll-x hide-scrollbar all-pointer-events" @scroll="updateArrows">
          <div class="row no-wrap items-center q-py-xs session-activity__chips">
            <q-resize-observer :debounce="0" @resize="updateArrows" />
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
            <SessionActivityChip
              v-if="wakeup"
              icon="hourglass_empty"
              :aria-label="`Wartet · ${remaining}`"
              :expanded="selected === 'wakeup'"
              :aria-controls="selected === 'wakeup' ? detailsId : undefined"
              @click="toggle('wakeup')"
            >
              <span class="session-activity__label">Wartet ·</span>
              <span class="session-activity__count" role="timer">{{ remaining }}</span>
            </SessionActivityChip>
            <SessionActivityChip
              v-for="job in shellJobs" :key="job.id"
              icon="terminal"
              :aria-label="`Shell: ${job.command || 'Befehl'} · ${shellJobStatus(job)}`"
              :expanded="job.id === selectedJob?.id"
              :aria-controls="job.id === selectedJob?.id ? detailsId : undefined"
              @click="toggle(job.id)"
            >
              <span class="ellipsis session-activity__command">{{ shellCommandPreview(job.command) || 'Shell-Befehl' }}</span>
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
            <SessionActivityChip
              v-if="compacting"
              icon="compress"
              aria-label="Kontextverdichtung läuft"
              :expanded="selected === 'compaction'"
              :aria-controls="selected === 'compaction' ? detailsId : undefined"
              @click="toggle('compaction')"
            >
              <span class="session-activity__label">Kontextverdichtung</span>
            </SessionActivityChip>
          </div>
        </div>
        <q-btn
          v-if="hasOverflow" dense round unelevated size="sm" icon="chevron_right"
          class="col-auto app-surface all-pointer-events touch-hide" :class="{ invisible: !canScrollRight }"
          :aria-controls="chipsId" aria-label="Aktivitäten nach rechts scrollen" @click="scrollChips(1)"
        />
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
      <RunWakeup
        v-else-if="selected === 'wakeup' && wakeup" :key="wakeup.id" :wakeup="wakeup"
        class="session-activity__list scroll q-pa-sm" role="region" aria-label="Automatische Fortsetzung"
      />
      <div v-else-if="selected === 'compaction'" class="session-activity__list scroll work-history__reasoning-detail" role="region" aria-label="Kontextzusammenfassung" tabindex="0">
        <p class="work-history__reasoning-block">{{ contextSummaryText(backgroundCompaction) }}</p>
      </div>
      <div v-else class="session-activity__list scroll q-pa-xs">
        <SubagentRows :children="subagents" />
      </div>
    </q-card>
  </div>
</template>

<script setup>
import { computed, ref, useId, watch } from 'vue'
import { contextSummaryText } from 'src/features/chat/agent-activity'
import RunWakeup from 'src/features/chat/components/RunWakeup.vue'
import SessionActivityChip from 'src/features/chat/components/SessionActivityChip.vue'
import ShellToolOutput from 'src/features/chat/components/ShellToolOutput.vue'
import SubagentRows from 'src/features/subagents/SubagentRows.vue'
import { shellJobHasAction, shellJobStatus } from 'src/features/chat/shell-jobs'
import { shellCommandPreview } from 'src/features/chat/tool-display'

const props = defineProps({
  sessionId: { type: String, default: null },
  todos: { type: Array, default: () => [] },
  subagents: { type: Array, default: () => [] },
  wakeup: { type: Object, default: null },
  shellJobs: { type: Array, default: () => [] },
  backgroundCompaction: { type: Object, default: null },
  pendingJobs: { type: Set, default: () => new Set() },
  shellStopDisabled: Boolean
})
const emit = defineEmits(['shell-job-action'])
const chipsId = useId()
const detailsId = useId()
const viewport = ref(null)
const canScrollLeft = ref(false)
const canScrollRight = ref(false)
const hasOverflow = computed(() => canScrollLeft.value || canScrollRight.value)

function updateArrows() {
  const { scrollLeft, scrollWidth, clientWidth, parentElement } = viewport.value
  // Compare with the full row so the arrows never cause their own overflow.
  const overflow = scrollWidth > parentElement.clientWidth
  canScrollLeft.value = overflow && scrollLeft > 0
  canScrollRight.value = overflow && scrollWidth - clientWidth - scrollLeft > 0.5
}

function scrollChips(direction) {
  viewport.value.scrollBy({ left: direction * viewport.value.clientWidth * 0.8 })
}

function onChipsWheel(event) {
  if (!event.cancelable || event.ctrlKey || event.shiftKey || Math.abs(event.deltaX) >= Math.abs(event.deltaY)) return
  const el = viewport.value
  const before = el.scrollLeft
  const unit = event.deltaMode === WheelEvent.DOM_DELTA_LINE ? 16
    : event.deltaMode === WheelEvent.DOM_DELTA_PAGE ? el.clientWidth : 1
  el.scrollLeft += event.deltaY * unit
  if (el.scrollLeft !== before) event.preventDefault()
}

const remaining = ref('')
watch(() => props.wakeup?.dueAt, (dueAt, _, onCleanup) => {
  if (!dueAt) return
  const deadline = Date.parse(dueAt)
  function tick() {
    const seconds = Math.max(0, Math.ceil((deadline - Date.now()) / 1000))
    remaining.value = `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`
  }
  tick()
  const timer = setInterval(tick, 1000)
  onCleanup(() => clearInterval(timer))
}, { immediate: true })

const selected = ref(null)
const compacting = computed(() => props.backgroundCompaction?.ready === false)
const selectedJob = computed(() => props.shellJobs.find(job => job.id === selected.value))
function toggle(section) {
  selected.value = selected.value === section ? null : section
}
watch(() => {
  if (selected.value === 'todos') return props.todos.length > 0
  if (selected.value === 'subagents') return props.subagents.length > 0
  if (selected.value === 'wakeup') return !!props.wakeup
  if (selected.value === 'compaction') return compacting.value
  return !!selectedJob.value
}, available => {
  if (!available) selected.value = null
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

.session-activity__controls,
.session-activity__chips {
  gap: 8px;
}

.session-activity__chips {
  width: max-content;
}

.session-activity__command {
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
