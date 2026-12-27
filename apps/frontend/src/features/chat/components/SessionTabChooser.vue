<template>
  <q-btn ref="button" dense flat size="12px" icon="add" aria-label="Projekt für neue Session wählen"
    aria-haspopup="dialog" :aria-expanded="open">
    <AppMenu ref="menu" v-model="open" class="column no-wrap overflow-hidden" style="width: 320px"
      role="dialog" aria-label="Neue Session" max-height="60dvh" no-refocus
      :anchor="position === 'top' ? 'bottom right' : 'top right'"
      :self="position === 'top' ? 'top right' : 'bottom right'"
      @before-show="search = ''" @escape-key="refocus">
      <q-input v-model="search" dense outlined autofocus class="col-auto q-pa-sm" placeholder="Projekt suchen"
        aria-label="Projekt suchen" role="combobox" autocomplete="off" aria-autocomplete="list" aria-expanded="true"
        aria-controls="session-tab-projects" :aria-activedescendant="selected ? optionId(selected) : undefined"
        @keydown.up.prevent.stop="move(-1)" @keydown.down.prevent.stop="move(1)"
        @keydown.enter.prevent.stop="!$event.isComposing && choose(selected)" @keydown.esc.prevent.stop="cancel" />
      <div class="session-tab-projects col-shrink overflow-auto">
        <q-list id="session-tab-projects" role="listbox" aria-label="Projekte" dense>
          <q-item v-for="project in matches" :id="optionId(project)" :key="optionId(project)" role="option"
            class="session-tab-projects__option" clickable tabindex="-1" :aria-label="project.name" :aria-selected="project === selected"
            :active="project === selected" active-class="app-menu-item--active" @click="choose(project)">
            <q-item-section v-if="project.id" side>
              <ProjectIcon :project-id="project.id" :name="project.name" :icon-initials="project.iconInitials" :icon-color="project.iconColor" />
            </q-item-section>
            <q-item-section><span class="ellipsis full-width" :title="project.name">{{ project.name }}</span></q-item-section>
          </q-item>
        </q-list>
        <div v-if="!matches.length" role="status" class="app-muted q-pa-md">Kein Projekt gefunden</div>
      </div>
      <template v-if="lastClosed">
        <q-separator class="col-auto" />
        <q-item clickable v-close-popup class="col-auto" @click="emit('open', lastClosed)">
          <q-item-section>Geschlossenen Tab wieder öffnen</q-item-section>
        </q-item>
      </template>
    </AppMenu>
  </q-btn>
</template>

<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import AppMenu from 'src/shared/ui/AppMenu.vue'
import ProjectIcon from 'src/features/projects/ProjectIcon.vue'
import { projectIconInitials } from 'src/features/projects/project-icon-palette'
import { useProjectStore } from 'stores/projects'

const props = defineProps({
  position: { type: String, required: true },
  activeProjectId: String,
  projectUsage: { type: Object, required: true },
  lastClosed: Object
})
const emit = defineEmits(['open'])
const projects = useProjectStore()
const button = ref(null)
const menu = ref(null)
const open = ref(false)
const search = ref('')
const cursor = ref()
const standalone = { id: null, name: 'Ohne Projekt' }
const optionId = project => `session-tab-project-${project.id || 'none'}`

const choices = computed(() => [standalone, ...projects.visibleItems.slice().sort((a, b) =>
  Number(b.id === props.activeProjectId) - Number(a.id === props.activeProjectId)
  || (props.projectUsage[b.id] || 0) - (props.projectUsage[a.id] || 0)
  || a.name.localeCompare(b.name, 'de', { sensitivity: 'base' }))])
const matches = computed(() => {
  if (!open.value) return []
  const query = search.value.trim().toLowerCase()
  return !query ? choices.value : choices.value.filter(project => project.id
    ? project.name.toLowerCase().includes(query) || projectIconInitials(project).toLowerCase().includes(query)
    : standalone.name.toLowerCase().startsWith(query))
})
const selected = computed(() => {
  const id = cursor.value === undefined && !search.value.trim() ? props.activeProjectId : cursor.value
  return matches.value.find(project => project.id === id) || matches.value[0]
})

watch([open, search], () => { cursor.value = undefined }, { flush: 'sync' })
watch(matches, () => { if (open.value) menu.value?.updatePosition() }, { flush: 'post' })
watch(selected, project => {
  if (project) document.getElementById(optionId(project))?.scrollIntoView({ block: 'nearest' })
}, { flush: 'post' })

function move(offset) {
  const index = matches.value.indexOf(selected.value)
  const next = matches.value[index + offset]
  if (next) cursor.value = next.id
}
function choose(project) {
  if (!project || !open.value) return
  open.value = false
  emit('open', { sessionId: null, projectId: project.id })
}
function refocus() {
  nextTick(() => button.value?.$el.focus())
}
function cancel() {
  open.value = false
  refocus()
}
</script>

<style scoped>
.session-tab-projects {
  --project-row-height: 40px;
  max-height: calc(8 * var(--project-row-height));
}
.session-tab-projects .session-tab-projects__option { min-height: var(--project-row-height); }
</style>
