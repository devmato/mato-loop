<template>
  <q-toolbar class="explorer-path q-px-xs" aria-label="Dateien durchsuchen und verwalten">
    <template v-if="field">
      <q-input
        ref="input"
        class="col"
        dense
        outlined
        :model-value="editing ? draft : filter"
        :aria-label="editing ? 'Absoluter Pfad' : 'Dateien durchsuchen'"
        :placeholder="editing ? 'Absoluter Pfad' : 'Geladene Einträge filtern'"
        autocomplete="off"
        spellcheck="false"
        @update:model-value="editing ? draft = $event : emit('update:filter', $event)"
        @keydown.enter.stop.prevent="submitPath"
        @keydown.esc.stop.prevent="closeField"
      >
        <template #prepend><q-icon :name="editing ? 'folder_open' : 'search'" /></template>
      </q-input>
      <q-btn v-if="editing" flat round dense icon="arrow_forward" aria-label="Pfad öffnen" @click="submitPath" />
      <q-btn flat round dense icon="close" :aria-label="editing ? 'Abbrechen' : 'Suche schließen'" @click="closeField" />
    </template>
    <template v-else>
      <template v-if="!compact">
        <q-btn flat round dense icon="arrow_back" aria-label="Zurück" :disable="blocked || !canBack" @click="emit('back')" />
        <q-btn flat round dense icon="arrow_forward" aria-label="Vorwärts" :disable="blocked || !canForward" @click="emit('forward')" />
      </template>
      <q-btn flat round dense icon="arrow_upward" aria-label="Zum übergeordneten Ordner"
        :disable="!canNavigate || atRoot" @click="emit('up')" />

      <nav class="col row no-wrap items-center" aria-label="Ordnerpfad">
        <q-btn flat dense no-caps no-wrap color="primary" class="root-picker"
          :aria-label="`Speicherort: ${rootLabel}`" aria-haspopup="menu" :disable="blocked">
          <q-icon :name="crumbs[0].icon" />
          <span v-if="showRootLabel" class="ellipsis q-ml-xs">{{ rootLabel }}</span>
          <q-icon name="arrow_drop_down" size="16px" />
          <AppMenu anchor="bottom left" self="top left">
            <q-list padding>
              <q-item v-close-popup clickable v-ripple :disable="!canNavigate || atRoot" @click="emit('navigate', crumbs[0].path)">
                <q-item-section avatar><q-icon name="vertical_align_top" /></q-item-section>
                <q-item-section>Zum Stammordner ({{ crumbs[0].path }})</q-item-section>
              </q-item>
              <q-separator spaced />
              <q-item v-close-popup clickable v-ripple :active="!agentId" @click="switchRoot(null)">
                <q-item-section avatar><q-icon name="folder_open" /></q-item-section>
                <q-item-section>Ablage</q-item-section>
              </q-item>
              <q-item v-for="agent in computers" :key="agent.id" v-close-popup clickable v-ripple
                :active="agent.id === agentId" :disable="!canBrowse(agent)" @click="switchRoot(agent.id)">
                <q-item-section avatar><q-icon :name="agentIcon(agent)" /></q-item-section>
                <q-item-section>
                  <q-item-label>{{ agentDisplayName(agent) }}</q-item-label>
                  <q-item-label v-if="!agentAvailable(agent) || !canBrowse(agent)" caption>
                    {{ agentAvailable(agent) ? 'Kein Dateizugriff verfügbar.' : agentStatusLabel(agent) }}
                  </q-item-label>
                </q-item-section>
              </q-item>
            </q-list>
          </AppMenu>
        </q-btn>

        <q-btn v-if="hidden.length || compactHistory" flat round dense icon="more_horiz" aria-haspopup="menu"
          aria-label="Weitere Ordner und Verlauf" :disable="blocked">
          <AppMenu anchor="bottom left" self="top left">
            <q-list padding>
              <template v-if="compactHistory">
                <q-item v-close-popup clickable v-ripple aria-label="Zurück" :disable="blocked || !canBack" @click="emit('back')">
                  <q-item-section avatar><q-icon name="arrow_back" /></q-item-section>
                  <q-item-section>Zurück</q-item-section>
                </q-item>
                <q-item v-close-popup clickable v-ripple aria-label="Vorwärts" :disable="blocked || !canForward" @click="emit('forward')">
                  <q-item-section avatar><q-icon name="arrow_forward" /></q-item-section>
                  <q-item-section>Vorwärts</q-item-section>
                </q-item>
                <q-separator v-if="hidden.length" spaced />
              </template>
              <q-item v-for="crumb in hidden" :key="crumb.path" v-close-popup clickable v-ripple
                :disable="!canNavigate" @click="emit('navigate', crumb.path)">
                <q-item-section>{{ crumb.label }}</q-item-section>
              </q-item>
            </q-list>
          </AppMenu>
        </q-btn>
        <template v-for="crumb in visible" :key="crumb.path">
          <q-icon name="chevron_right" size="16px" />
          <q-btn flat dense no-caps no-wrap class="ancestor col-shrink" :aria-label="crumb.ariaLabel"
            :disable="!canNavigate" @click="emit('navigate', crumb.path)">
            <span class="ellipsis">{{ crumb.label }}</span>
          </q-btn>
        </template>
        <q-icon v-if="!compact" name="chevron_right" size="16px" />
        <q-btn flat dense no-caps no-wrap align="left" class="col" aria-current="page" aria-keyshortcuts="Control+L"
          :aria-label="`Pfad bearbeiten: ${current}`" :disable="!canNavigate" @click="editPath">
          <span class="ellipsis">{{ current }}</span>
        </q-btn>
      </nav>
      <q-btn flat round dense icon="search" aria-label="Dateien durchsuchen" :color="filter ? 'primary' : undefined"
        :disable="!canNavigate" @click="openField('filter')" />
      <slot />
    </template>
  </q-toolbar>
</template>

<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import { agentAvailable, agentDisplayName, agentIcon, agentStatusLabel, canLaunch } from 'src/features/computers/display'
import AppMenu from 'src/shared/ui/AppMenu.vue'

const props = defineProps({
  width: { type: Number, required: true },
  crumbs: { type: Array, required: true },
  path: { type: String, required: true },
  agentId: { type: String, default: null },
  computers: { type: Array, required: true },
  filter: { type: String, default: '' },
  available: Boolean,
  blocked: Boolean,
  canBack: Boolean,
  canForward: Boolean,
  atRoot: Boolean
})
const emit = defineEmits(['back', 'forward', 'up', 'root', 'navigate', 'path', 'update:filter'])
const canNavigate = computed(() => props.available && !props.blocked)
const rootLabel = computed(() => props.agentId
  ? agentDisplayName(props.computers.find(agent => agent.id === props.agentId)) || 'Computer'
  : 'Ablage')
const current = computed(() => props.crumbs.at(-1).label || props.path)

function canBrowse(agent) {
  return canLaunch(agent, 'filesystem.list')
}

function switchRoot(id) {
  if (!props.blocked) emit('root', id)
}

// Match the normal dense buttons and the larger touch targets in the file styles.
const buttonWidth = window.matchMedia?.('(any-pointer: coarse)').matches ? 48 : 34
const compact = computed(() => props.width < 456)
const compactHistory = computed(() => compact.value && (props.canBack || props.canForward))
const trailWidth = computed(() => props.width - 8 - buttonWidth * ((props.width > 600 ? 4 : 2) + (compact.value ? 2 : 4)))
const showRootLabel = computed(() => trailWidth.value >= 272)
const ancestors = computed(() => props.crumbs.slice(1, -1))
const hiddenCount = computed(() => {
  // Keep the nearest parents that fit, reserving the last segment and, if needed, the overflow menu.
  const currentWidth = Math.min(160, Math.max(80, current.value.length * 8 + 24))
  let room = trailWidth.value - (showRootLabel.value ? 128 : 48) - currentWidth
  for (let i = ancestors.value.length - 1; i >= 0; i--) {
    const crumbWidth = Math.min(120, Math.max(48, ancestors.value[i].label.length * 8 + 8))
    room -= crumbWidth + 16
    const overflowWidth = i > 0 || compactHistory.value ? buttonWidth : 0
    if (room < overflowWidth) return i + 1
  }
  return 0
})
const hidden = computed(() => ancestors.value.slice(0, hiddenCount.value))
const visible = computed(() => ancestors.value.slice(hiddenCount.value))

const field = ref(null)
const editing = computed(() => field.value === 'path')
const input = ref(null)
const draft = ref('')

async function openField(name) {
  if (!canNavigate.value) return
  field.value = name
  await nextTick()
  input.value?.focus()
  input.value?.select()
}

function editPath() {
  draft.value = props.path
  return openField('path')
}

function submitPath() {
  if (!editing.value || !canNavigate.value) return
  field.value = null
  emit('path', draft.value)
}

function closeField() {
  if (!editing.value) emit('update:filter', '')
  field.value = null
}

watch([() => props.agentId, () => props.path, canNavigate], () => { field.value = null })
defineExpose({ editPath })
</script>

<style scoped>
.explorer-path {
  padding-top: var(--app-panel-top-inset, env(safe-area-inset-top));
}

.root-picker {
  max-width: 128px;
}

.ancestor {
  max-width: 120px;
}

@container (max-width: 343px) {
  .explorer-path button {
    min-width: 40px;
  }
}
</style>
