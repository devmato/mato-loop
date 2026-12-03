<template>
  <div v-if="todos.length || subagents.length || $slots.end" class="session-activity">
    <div class="row no-wrap items-center session-activity__chips">
      <q-btn
        v-if="todos.length"
        type="button"
        dense no-caps rounded unelevated
        icon="checklist"
        class="session-activity__chip text-caption"
        :aria-label="`Aufgaben · ${completedCount} von ${todos.length} erledigt`"
        :aria-expanded="selected === 'todos'"
        :aria-controls="selected === 'todos' ? detailsId : undefined"
        @click="toggle('todos')"
      >
        <span class="session-activity__label">Aufgaben ·</span>
        <span class="session-activity__count session-activity__count--tasks">{{ completedCount }}/{{ todos.length }}</span>
      </q-btn>
      <q-btn
        v-if="subagents.length"
        type="button"
        dense no-caps rounded unelevated
        icon="account_tree"
        class="session-activity__chip text-caption"
        :aria-label="`Subagenten · ${subagents.length} aktiv`"
        :aria-expanded="selected === 'subagents'"
        :aria-controls="selected === 'subagents' ? detailsId : undefined"
        @click="toggle('subagents')"
      >
        <span class="session-activity__label">Subagenten ·</span>
        <span class="session-activity__count">{{ subagents.length }}</span>
        <span class="session-activity__label">aktiv</span>
      </q-btn>
      <div v-if="$slots.end" class="session-activity__end"><slot name="end" /></div>
    </div>
    <q-card v-if="selected" :id="detailsId" flat class="session-activity__details app-surface overflow-hidden q-mb-xs">
      <template v-if="selected === 'todos'">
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
import SubagentRows from 'src/features/subagents/SubagentRows.vue'

const props = defineProps({
  todos: { type: Array, default: () => [] },
  subagents: { type: Array, default: () => [] }
})
const detailsId = useId()
const selected = ref(null)
function toggle(section) {
  selected.value = selected.value === section ? null : section
}
watch(() => [props.todos.length, props.subagents.length], ([todos, subagents]) => {
  if ((selected.value === 'todos' && !todos) || (selected.value === 'subagents' && !subagents)) selected.value = null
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
  --activity-chip-gap: 6px;
  gap: var(--activity-chip-gap);
}

.session-activity__chip {
  pointer-events: auto;
  min-height: 30px;
  padding-inline: 8px;
  border: 1px solid var(--app-surface-border);
  background: var(--app-surface-tonal);
  color: var(--app-text);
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

.session-activity__chip[aria-expanded='true'] {
  border-color: var(--q-primary);
  background: color-mix(in srgb, var(--q-primary) 14%, var(--app-surface));
}

.session-activity__chip :deep(.q-btn__content) {
  min-width: 0;
  flex-wrap: nowrap;
  gap: 4px;
}

.session-activity__chip :deep(.q-icon.on-left) {
  flex-shrink: 0;
  margin-right: 0;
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
