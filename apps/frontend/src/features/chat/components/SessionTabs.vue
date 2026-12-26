<template>
  <div v-if="enabled" class="session-tabs row no-wrap items-center col-auto" :class="{ 'session-tabs--top': position === 'top' }" aria-label="Offene Sessions">
    <q-resize-observer :debounce="0" @resize="barWidth = $event.width" />
    <q-tabs :model-value="activeKey" align="left" :breakpoint="0" no-caps dense inline-label class="col session-tabs__list" aria-label="Session-Tabs" @update:model-value="select">
      <AppClosableTab
        v-for="(tab, index) in visibleTabs"
        :key="tab.key"
        :name="tab.key"
        :label="tab.label"
        :text="tab.title"
        :accessible-label="`${tab.label}${tab.preview ? ', Vorschau' : ''}${tab.highlighted ? `, ${tab.status.label}` : ''}`"
        :close-label="`Tab ${tab.label} schließen`"
        :active="tab.key === activeKey"
        class="session-tabs__tab"
        :class="{
          'session-tabs__preview': tab.preview,
          'session-tabs__highlighted': tab.highlighted,
          'session-tabs__dragging': draggedId === tab.key,
          'session-tabs__drop-before': dropTarget?.id === tab.key && !dropTarget.after,
          'session-tabs__drop-after': dropTarget?.id === tab.key && dropTarget.after
        }"
        :draggable="projectOrder"
        @dragstart="projectOrder && startDrag($event, tab.key)"
        @dragover="dragOver($event, tab)"
        @drop="drop"
        @dragend="endDrag"
        @keydown.alt.left.prevent.stop="move(index, -1)"
        @keydown.alt.right.prevent.stop="move(index, 1)"
        @dblclick="tabs.keep(tab.key)"
        @mousedown.middle.prevent
        @auxclick.middle.prevent="close(tab)"
        @close="close(tab)"
      >
        <template #leading>
          <ProjectIcon v-if="tab.project" class="session-tabs__project-badge" v-bind="projectProps(tab.project)" />
        </template>
        <template #trailing>
          <span v-if="tab.status" class="session-tabs__status">
            <SessionStatusIndicator :status="tab.status" />
          </span>
        </template>
        <template #menu>
          <q-menu touch-position context-menu>
            <q-list dense>
              <SessionCopyItems v-if="tab.sessionId" :session-id="tab.sessionId" :project-id="tab.projectId" />
              <template v-if="projectOrder">
                <q-item clickable v-close-popup :disable="!canMove(index, -1)" @click="move(index, -1)"><q-item-section>Nach links verschieben</q-item-section></q-item>
                <q-item clickable v-close-popup :disable="!canMove(index, 1)" @click="move(index, 1)"><q-item-section>Nach rechts verschieben</q-item-section></q-item>
              </template>
              <q-item clickable v-close-popup :disable="!lastClosed" @click="emit('open', lastClosed)"><q-item-section>Geschlossenen Tab wieder öffnen</q-item-section></q-item>
            </q-list>
          </q-menu>
        </template>
      </AppClosableTab>
    </q-tabs>
    <q-btn v-if="hiddenCount" flat dense no-wrap class="session-tabs__more" :style="{ width: `${moreWidth}px` }"
      :aria-label="`Offene Tabs anzeigen, ${hiddenCount} ausgeblendet${hiddenRequest ? ', offene Anfrage' : ''}`">
      +{{ hiddenCount }}<q-icon name="expand_more" size="16px" />
      <q-badge v-if="hiddenRequest" class="session-tabs__request" floating rounded color="warning" />
      <AppMenu anchor="bottom right" self="top right">
        <q-list dense>
          <q-item v-for="tab in displayTabs" :key="tab.key" clickable v-close-popup :active="tab.key === activeKey" @click="select(tab.key)">
            <q-item-section v-if="tab.project" side><ProjectIcon v-bind="projectProps(tab.project)" /></q-item-section>
            <q-item-section>{{ tab.label }}</q-item-section>
            <q-item-section v-if="tab.status" side><SessionStatusIndicator :status="tab.status" /></q-item-section>
            <q-item-section v-if="tab.key === activeKey" side><q-icon name="check" size="16px" /></q-item-section>
          </q-item>
        </q-list>
      </AppMenu>
    </q-btn>
    <div class="session-tabs__actions relative-position col-auto q-px-xs">
      <q-resize-observer :debounce="0" @resize="actionsWidth = $event.width" />
      <q-btn-dropdown split dense flat no-caps size="12px" icon="add" dropdown-icon="expand_more"
        toggle-aria-label="Projekt für neue Session wählen" :disable-main-btn="!!activeProjectId && !activeProject" :title="newLabel" @click="newTab(activeProjectId)">
        <template #label>
          <span class="app-sr-only">{{ newLabel }}</span>
          <ProjectIcon v-if="activeProject" v-bind="projectProps(activeProject)" />
          <span class="session-tabs__project-name ellipsis q-ml-xs" aria-hidden="true">{{ activeProjectId ? activeProject?.name || 'Projekt' : 'Neuer Chat' }}</span>
        </template>
        <q-list dense>
          <q-item clickable v-close-popup @click="newTab(null)"><q-item-section>Ohne Projekt</q-item-section></q-item>
          <q-item v-for="project in projects.items" :key="project.id" clickable v-close-popup :active="project === activeProject" @click="newTab(project.id)">
            <q-item-section side><ProjectIcon v-bind="projectProps(project)" /></q-item-section>
            <q-item-section>{{ project.name }}</q-item-section>
          </q-item>
          <template v-if="lastClosed">
            <q-separator />
            <q-item clickable v-close-popup @click="emit('open', lastClosed)"><q-item-section>Geschlossenen Tab wieder öffnen</q-item-section></q-item>
          </template>
        </q-list>
      </q-btn-dropdown>
    </div>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ClosePopup, QBadge, QBtn, QBtnDropdown, QIcon, QTabs, QMenu, QList, QItem, QItemSection, QResizeObserver, QSeparator } from 'quasar'
import AppClosableTab from 'src/shared/ui/AppClosableTab.vue'
import AppMenu from 'src/shared/ui/AppMenu.vue'
import SessionStatusIndicator from './SessionStatusIndicator.vue'
import SessionCopyItems from './SessionCopyItems.vue'
import ProjectIcon from 'src/features/projects/ProjectIcon.vue'
import { useUserPreferencesStore } from 'src/features/settings/user-preferences-store'
import { useTabReorder } from 'src/shared/ui/useTabReorder'
import { useRouter } from 'vue-router'
import { useApprovalStore } from 'stores/approvals'
import { useQuestionStore } from 'stores/questions'
import { useProjectStore } from 'stores/projects'
import { useChatStore } from '../store'
import { sessionDisplayTitle, sessionSidebarStatus } from '../session-groups'
import { sessionTabTarget } from '../session-tabs-store'

const props = defineProps({ enabled: Boolean, tabs: { type: Object, required: true }, activeKey: { type: String, required: true }, position: { type: String, default: 'bottom' } })
const emit = defineEmits(['open'])
const preferences = useUserPreferencesStore()
const projectOrder = computed(() => preferences.sessionTabsOrder === 'project')
const vClosePopup = ClosePopup
const { draggedId, dropTarget, startDrag, updateDropTarget, drop, endDrag } = useTabReorder(
  (source, target, after) => projectOrder.value && props.tabs.reorder(source, target, after)
)
const router = useRouter()
const chat = useChatStore()
const approvals = useApprovalStore()
const questions = useQuestionStore()
const projects = useProjectStore()
const barWidth = ref(Infinity)
const actionsWidth = ref(0)
const minTabWidth = 120
const moreWidth = 56
const projectProps = project => ({ projectId: project.id, name: project.name, iconInitials: project.iconInitials, iconColor: project.iconColor })
const projectDisplay = computed(() => new Map(projects.items.map((project, index) => [project.id, { project, index }])))
const displayTabs = computed(() => props.tabs.items.map(tab => {
  const current = chat.current?.id === tab.sessionId ? chat.current : null
  const summary = chat.findCachedSession(tab.sessionId) || props.tabs.summaries?.[tab.sessionId]
  const session = current || summary
  const title = sessionDisplayTitle(session?.title || tab.title, tab.sessionId, chat.personalChatSessionId)
  const projectId = session && Object.hasOwn(session, 'projectId') ? session.projectId : tab.projectId
  const entry = projectDisplay.value.get(projectId)
  const project = entry?.project
  const projectName = project?.name || ''
  const projectRank = projectId ? (entry?.index ?? projectDisplay.value.size) : -1
  const runStatus = summary ? summary.activeRunStatus : current?.activeRun?.status
  const pending = runStatus === 'waiting_input' ? questions : runStatus === 'waiting_approval' ? approvals : null
  // A loaded pending list wins over a waiting status from an older summary.
  const status = sessionSidebarStatus(
    { activeRunStatus: pending?.loaded && !pending.loadFailed ? 'running' : runStatus },
    approvals.forSession(tab.sessionId).length, questions.forSession(tab.sessionId).length,
    chat.sessionHasPendingSend(tab.sessionId, tab.projectId)
  ) || ((summary || current)?.hasUnreadMessages ? { kind: 'unread', label: 'Ungelesene Antwort' } : null)
  const highlighted = status?.kind === 'unread' || status?.kind === 'approval'
  return { ...tab, projectId, projectRank, project, title, label: projectName ? `${title} · ${projectName}` : title, status, highlighted }
}).sort((a, b) => projectOrder.value
  ? a.projectRank - b.projectRank || (a.projectId || '').localeCompare(b.projectId || '')
  : (a.addedAt ?? 0) - (b.addedAt ?? 0)))
// The native menu has room for the full sorted list, not just the tabs that fit.
const publishTabs = window.matoDesktop?.setSessionTabs
if (publishTabs) {
  watch([displayTabs, () => props.activeKey, () => props.enabled], ([tabs, active, enabled]) => {
    publishTabs(enabled ? tabs.map(({ key, label }) => ({ key, label, active: key === active })) : [], select)
  }, { immediate: true })
  onBeforeUnmount(() => publishTabs([]))
}
const activeProjectId = computed(() => {
  const active = displayTabs.value.find(tab => tab.key === props.activeKey)
  if (active) return active.projectId
  return chat.current?.id === props.activeKey ? chat.current.projectId : router.currentRoute.value.query.project
})
const activeProject = computed(() => projectDisplay.value.get(activeProjectId.value)?.project)
const newLabel = computed(() => activeProjectId.value ? `Neue Session in ${activeProject.value?.name || 'Projekt'}` : 'Neue Session ohne Projekt')
const visibleTabs = computed(() => {
  const list = displayTabs.value
  const available = barWidth.value - actionsWidth.value
  if (!barWidth.value || list.length * minTabWidth <= available) return list
  const count = Math.max(1, Math.floor((available - moreWidth) / minTabWidth))
  const active = list.find(tab => tab.key === props.activeKey)
  const recent = list.filter(tab => tab !== active)
    .sort((a, b) => (b.lastUsedAt ?? 0) - (a.lastUsedAt ?? 0))
  const visible = recent.slice(0, active ? count - 1 : count)
  return list.filter(tab => tab === active || visible.includes(tab))
})
const hiddenCount = computed(() => displayTabs.value.length - visibleTabs.value.length)
const hiddenRequest = computed(() => displayTabs.value.some(tab => tab.status?.kind === 'approval' && !visibleTabs.value.includes(tab)))
const lastClosed = ref(null)
watch(() => props.tabs.generation, () => { lastClosed.value = null })
watch(() => props.tabs.items.map(tab => tab.key), keys => {
  if (keys.includes(lastClosed.value?.key)) lastClosed.value = null
})
function newTab(projectId = null) {
  emit('open', { sessionId: null, projectId })
}
function canMove(index, offset) {
  const list = visibleTabs.value
  return projectOrder.value && list[index + offset] && list[index + offset].projectId === list[index].projectId
}
function move(index, offset) {
  if (!canMove(index, offset)) return
  const list = visibleTabs.value
  props.tabs.reorder(list[index].key, list[index + offset].key, offset > 0)
}
function dragOver(event, tab) {
  if (projectOrder.value && displayTabs.value.find(item => item.key === draggedId.value)?.projectId === tab.projectId) {
    updateDropTarget(event, tab.key)
  } else {
    dropTarget.value = null
  }
}
async function select(key) {
  const tab = props.tabs.items.find(tab => tab.key === key)
  if (tab) await router.push(sessionTabTarget(tab))
}
async function close(tab) {
  if (tab.key === props.activeKey) {
    const list = visibleTabs.value.length > 1 ? visibleTabs.value : displayTabs.value
    const index = list.findIndex(item => item.key === tab.key)
    const neighbor = list[index + 1] || list[index - 1]
    const next = neighbor && props.tabs.items.find(item => item.key === neighbor.key)
    const failure = await router.push(next ? sessionTabTarget(next) : { name: 'chat' })
    if (failure) return
  }
  lastClosed.value = { key: tab.key, sessionId: tab.sessionId, projectId: tab.projectId }
  props.tabs.close(tab.key)
}
</script>

<style scoped>
.session-tabs {
  container-type: inline-size;
  min-height: 32px;
  --app-tab-active-edge: 2px;
  min-width: 0;
  box-shadow: inset 0 1px var(--app-surface-border);
  background: var(--app-shell-bg);
  color: var(--app-text);
}

.session-tabs--top {
  min-height: var(--app-top-session-tabs-height);
  --app-tab-active-edge: -2px;
  order: -1;
  box-shadow: inset 0 -1px var(--app-surface-border);
}

.session-tabs .session-tabs__tab {
  max-width: 200px;
  flex: 1 1 0;
  min-height: 32px;
  color: var(--app-text);
}

.session-tabs__tab.app-closable-tab--active { background: var(--app-hover); }
.session-tabs__actions, .session-tabs__more { -webkit-app-region: no-drag; }
.session-tabs__more .session-tabs__request { top: 3px; right: 2px; min-height: 7px; padding: 0 3.5px; }
.session-tabs__project-name { max-width: 120px; }
@container (max-width: 450px) {
  .session-tabs__project-name { display: none; }
}
@media (hover: hover) and (pointer: fine) {
  .session-tabs__tab:not(.app-closable-tab--active):not(:hover):not(:focus-within) :deep(.app-closable-tab__close) {
    position: absolute;
    opacity: 0;
    pointer-events: none;
  }
}

.session-tabs__dragging { opacity: .45 !important; }

.session-tabs .session-tabs__tab.session-tabs__drop-before { box-shadow: inset 2px 0 var(--q-primary); }
.session-tabs .session-tabs__tab.session-tabs__drop-after { box-shadow: inset -2px 0 var(--q-primary); }

.session-tabs__status { flex: 0 0 16px; margin-inline-start: auto; padding-inline-start: 5px; box-sizing: content-box; }
.session-tabs__project-badge { margin-right: 5px; }
.session-tabs__list { min-width: 0; }
.session-tabs :deep(.q-tabs__content) {
  flex-wrap: nowrap;
  overflow: hidden;
}
.session-tabs :deep(.app-closable-tab__tab) { min-height: 30px; padding: 0 2px 0 5px; font-size: 13px; opacity: 1; }
.session-tabs :deep(.q-tab__content) { min-width: 0; width: 100%; justify-content: flex-start; padding: 0; }
.session-tabs :deep(.q-tabs__arrow) { display: none; }
.session-tabs__preview :deep(.app-closable-tab__label) { font-style: italic; }
.session-tabs__highlighted :deep(.app-closable-tab__label) { font-weight: 700; }
.session-tabs :deep(.app-closable-tab__close) { min-width: 24px; flex-basis: 24px; }
.session-tabs :deep(.app-closable-tab__close .q-icon) { font-size: 14px; }
</style>
