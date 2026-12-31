<template>
  <section id="control-center-panel" class="control-center column full-height no-wrap" aria-label="Control Center">
    <div class="control-center__tabs row items-center justify-end q-px-sm" :class="{ 'control-center__tabs--desktop': maximizable }" @dblclick="toggleFromTabBarBackground">
      <slot name="navigation" />
      <div class="control-center__tab-area row items-center no-wrap relative-position col"
        :style="{ '--tab-menu-width': `${flexibleTabs.length > 1 ? tabMenuWidth : 0}px` }">
        <q-resize-observer :debounce="0" @resize="tabAreaWidth = $event.width" />
        <q-tabs
          :model-value="activeFlexibleTabId"
          class="control-center__tab-strip col"
          content-class="control-center__tab-scroll overflow-hidden"
          aria-label="Control-Center-Tabs"
          dense
          no-caps
          inline-label
          align="left"
          :breakpoint="0"
          @update:model-value="openContent($event, true)"
        >
          <AppClosableTab
            v-for="tab in visibleTabs"
            :key="tab.tabId"
            :tab-id="`control-center-tab-${tab.tabId}`"
            :name="tab.tabId"
            :label="tabLabel(tab)"
            :icon="content(tab.appId).icon"
            :alert-icon="tab.appId === 'terminal' ? 'priority_high' : undefined"
            :active="activeFlexibleTabId === tab.tabId"
            :disable="controlCenter.saving || !controlCenter.ready"
            :close-label="tab.appId === 'browser' ? browserRemovalLabel : undefined"
            :close-tooltip="tab.kind === 'file' ? 'Datei schließen' : tab.appId === 'browser' ? browserRemovalLabel : 'App aus Session entfernen'"
            class="control-center__tab-shell"
            :class="{
              'control-center__tab--dragging': draggedIntegrationId === tab.tabId,
              'control-center__tab--drop-before': dropTarget?.id === tab.tabId && !dropTarget.after,
              'control-center__tab--drop-after': dropTarget?.id === tab.tabId && dropTarget.after
            }"
            :draggable="controlCenter.ready && !controlCenter.saving"
            @dragstart="startDrag($event, tab.tabId)"
            @dragover="updateDropTarget($event, tab.tabId)"
            @drop="dropIntegration"
            @dragend="endDrag"
            @close="closeTab(tab)"
          />
        </q-tabs>
        <q-btn
          v-if="hiddenCount"
          flat
          dense
          no-wrap
          class="control-center__tab-menu col-auto"
          :aria-label="`Geöffnete Tabs anzeigen, ${hiddenCount} ausgeblendet`"
          aria-haspopup="menu"
        >
          {{ hiddenCount }}<q-icon name="expand_more" size="16px" />
          <AppMenu anchor="bottom right" self="top right">
            <q-list padding>
              <q-item
                v-for="tab in flexibleTabs"
                :key="tab.tabId"
                clickable
                role="menuitem"
                v-ripple
                v-close-popup
                :active="activeFlexibleTabId === tab.tabId"
                :aria-current="activeFlexibleTabId === tab.tabId ? 'true' : undefined"
                :disable="controlCenter.saving || !controlCenter.ready"
                @click="openContent(tab.tabId, true)"
              >
                <q-item-section avatar><q-icon :name="content(tab.appId).icon" /></q-item-section>
                <q-item-section class="control-center__tab-name">{{ tabLabel(tab) }}</q-item-section>
                <q-item-section v-if="activeFlexibleTabId === tab.tabId" side><q-icon name="check" color="primary" /></q-item-section>
              </q-item>
            </q-list>
          </AppMenu>
        </q-btn>
      </div>

      <q-btn
        v-if="launcherIntegrations.length"
        flat
        square
        dense
        icon="add"
        class="control-center__tab-add"
        aria-label="App hinzufügen"
        :disable="controlCenter.saving || !controlCenter.ready || (!chat.current && chat.activeQueuedMessages.length > 0)"
      >
        <q-tooltip>App hinzufügen</q-tooltip>
        <AppMenu anchor="bottom right" self="top right">
          <q-list padding>
            <q-item
              v-for="item in launcherIntegrations"
              :key="item.id"
              clickable
              v-ripple
              v-close-popup
              @click="openContent(item.id)"
            >
              <q-item-section avatar><q-icon :name="item.icon" /></q-item-section>
              <q-item-section>{{ item.label }}</q-item-section>
            </q-item>
          </q-list>
        </AppMenu>
      </q-btn>

      <div class="control-center__actions row justify-end">
        <q-btn
          id="control-center-session-button"
          flat
          round
          icon="tune"
          :color="!controlCenter.activeGlobalSectionId && controlCenter.activeAppId === 'session' ? 'primary' : undefined"
          :loading="!controlCenter.ready && controlCenter.requestedAppId === 'session'"
          aria-label="Session öffnen"
          @click="openContent('session')"
        >
          <q-tooltip>Session</q-tooltip>
        </q-btn>

        <q-btn
          v-for="item in controlCenterGlobalSections"
          :key="item.id"
          flat
          round
          :icon="item.icon"
          :color="controlCenter.activeGlobalSectionId === item.id ? 'primary' : undefined"
          :loading="!controlCenter.ready && controlCenter.requestedAppId === item.id"
          :aria-label="item.id === 'notifications' ? `${item.label} öffnen, ${notifications.unreadCount} ungelesen` : `${item.label} öffnen`"
          @click="openContent(item.id)"
        >
          <span v-if="item.id === 'notifications' && notifications.unreadCount > 0" class="app-unread-dot bg-negative" aria-hidden="true" />
          <q-tooltip>{{ item.label }}</q-tooltip>
        </q-btn>

        <q-btn
          v-if="maximizable"
          flat
          round
          class="control-center__resize"
          :icon="maximized ? symOutlinedLeftPanelOpen : symOutlinedLeftPanelClose"
          :aria-label="maximizeLabel"
          @click="emit('toggle-maximized')"
        >
          <q-tooltip>{{ maximizeLabel }}</q-tooltip>
        </q-btn>

        <q-btn
          flat
          round
          class="control-center__close app-surface-tonal"
          icon="close"
          aria-label="Control Center schließen"
          @click="closePanel"
        >
          <q-tooltip>Control Center schließen</q-tooltip>
        </q-btn>
      </div>
    </div>
    <q-separator />

    <div class="control-center__content col relative-position">
      <AppStateMessage v-if="wakeTarget" class="fit q-pa-md" :icon="agentIcon(wakeTarget)"
        :title="agentDisplayName(wakeTarget)" :description="agentStatusLabel(wakeTarget)" role="status">
        <template #actions>
          <q-btn unelevated no-caps color="primary" label="Computer starten" :loading="executionAgents.waking.has(wakeTarget.id)"
            @click="executionAgents.wake(wakeTarget.id)" />
        </template>
      </AppStateMessage>
      <component
        :is="content(tab.appId).component"
        v-for="tab in mountedAppTabs"
        v-show="!wakeTarget && controlCenter.activeContentId === tab.tabId"
        :key="tab.tabId"
        class="fit"
      />
      <component
        :is="content(controlCenter.activeTab.appId).component"
        v-if="!wakeTarget && controlCenter.activeTab?.appId === 'files'"
        v-show="!controlCenter.activeGlobalSectionId"
        :key="controlCenter.activeTab.appId"
        class="fit"
      />
      <component
        :is="content(controlCenter.activeTab.appId).component"
        v-if="!wakeTarget && controlCenter.activeTab?.kind === 'file'"
        v-show="!controlCenter.activeGlobalSectionId"
        :key="`${controlCenter.activeTab.tabId}:${controlCenter.activeTab.fileTarget.path}`"
        :tab="controlCenter.activeTab"
        class="fit"
      />
      <component
        :is="item.component"
        v-for="item in mountedGlobalSections"
        v-show="controlCenter.activeContentId === item.id"
        :key="item.id"
        class="fit"
      />
      <div v-if="!controlCenter.activeContentId" class="fit column no-wrap">
        <AppStateMessage
          class="col q-pa-xl"
          icon="extension_off"
          title="Keine App in dieser Session"
          description="Füge eine App hinzu, um sie hier zu verwenden."
        >
          <template #actions>
            <q-btn
              unelevated
              no-caps
              color="primary"
              icon="add"
              label="App hinzufügen"
              :disable="!launcherIntegrations.length || !controlCenter.ready || (!chat.current && chat.activeQueuedMessages.length > 0)"
            >
              <AppMenu anchor="bottom middle" self="top middle">
                <q-list padding>
                  <q-item v-for="item in launcherIntegrations" :key="item.id" clickable v-ripple v-close-popup @click="openContent(item.id)">
                    <q-item-section avatar><q-icon :name="item.icon" /></q-item-section>
                    <q-item-section>{{ item.label }}</q-item-section>
                  </q-item>
                </q-list>
              </AppMenu>
            </q-btn>
          </template>
        </AppStateMessage>
      </div>
    </div>
    <template v-if="activeFooter">
      <q-separator />
      <footer class="control-center__footer" aria-label="App-Informationen und Steuerelemente">
        <component :is="activeFooter" class="full-width" />
      </footer>
    </template>
  </section>
</template>

<script setup>
import AppMenu from 'src/shared/ui/AppMenu.vue'
import { agentDisplayName, agentIcon, agentStatusLabel, canWake } from 'src/features/computers/display'
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { useTabReorder } from 'src/shared/ui/useTabReorder'
import { fittingTabs, tabMenuWidth } from 'src/shared/ui/tabLayout'
import AppClosableTab from 'src/shared/ui/AppClosableTab.vue'
import AppStateMessage from 'src/shared/ui/AppStateMessage.vue'
import { useControlCenterStore } from 'stores/control-center'
import { useExecutionAgentStore } from 'stores/execution-agents'
import { useInAppNotificationStore } from 'stores/in-app-notifications'
import { useMailStore } from 'stores/mail'
import { useOneDriveStore } from 'stores/onedrive'
import { useChatStore } from 'src/features/chat/store'
import { useBrowserStore } from 'stores/browser'
import { useProjectStore } from 'stores/projects'
import { useAuthStore } from 'stores/auth'
import { useIntegrationStore } from 'stores/integrations'
import { useWorkspaceStore } from 'stores/workspace'
import { useConfirm } from 'src/composables/confirm'
import {
  controlCenterContentsById,
  controlCenterGlobalSections,
  controlCenterIntegrations
} from 'src/app/control-center/apps'
import {
  codingControlCenterAvailable,
  browserControlCenterAvailable,
  gitLaunchAvailable,
  mailControlCenterAvailable,
  oneDriveControlCenterAvailable,
  tbsDeskControlCenterAvailable,
  terminalLaunchAvailable
} from 'src/app/control-center/manifest'

import { symOutlinedLeftPanelClose, symOutlinedLeftPanelOpen } from '@quasar/extras/material-symbols-outlined'

defineOptions({ name: 'ControlCenterPanel' })

const props = defineProps({ maximizable: Boolean, maximized: Boolean, hideSessionFooter: Boolean })
const emit = defineEmits(['close', 'toggle-maximized'])
const maximizeLabel = computed(() => props.maximized
  ? 'Chat wieder einblenden'
  : 'Chat einklappen')

function toggleFromTabBarBackground({ target, currentTarget }) {
  if (props.maximizable && (target === currentTarget
    || target.matches('.control-center__tab-area, .control-center__tab-strip, .control-center__tab-scroll, .control-center__actions'))) {
    emit('toggle-maximized')
  }
}

const { confirm } = useConfirm()
const browserRemovalLabel = 'Browser aus Session entfernen'
const controlCenter = useControlCenterStore()
const notifications = useInAppNotificationStore()
const mail = useMailStore()
const oneDrive = useOneDriveStore()
const browser = useBrowserStore()
const chat = useChatStore()
const projects = useProjectStore()
const auth = useAuthStore()
const executionAgents = useExecutionAgentStore()
const integrations = useIntegrationStore()
const workspace = useWorkspaceStore()
const { draggedId: draggedIntegrationId, dropTarget, startDrag, updateDropTarget, drop: dropIntegration, endDrag } = useTabReorder(
  (source, target, after) => controlCenter.reorderIntegration(source, target, after)
)
const flexibleTabs = computed(() => controlCenter.tabs.filter((tab) => tab.appId !== 'session'))
// Keep state in apps that were already visited without mounting every saved tab.
const mountedContentIds = ref(new Set())
watch(() => controlCenter.activeContentId, id => {
  if (id) mountedContentIds.value.add(id)
}, { immediate: true })
const mountedAppTabs = computed(() => controlCenter.tabs.filter(tab => (
  tab.kind === 'app' && tab.appId !== 'files' && mountedContentIds.value.has(tab.tabId)
)))
const mountedGlobalSections = computed(() => controlCenterGlobalSections.filter(item => mountedContentIds.value.has(item.id)))
const activeFlexibleTabId = computed(() => (
  controlCenter.activeGlobalSectionId || controlCenter.activeAppId === 'session'
    ? null
    : controlCenter.activeAppId
))
const tabAreaWidth = ref(Infinity)
const visibleTabs = computed(() => fittingTabs(
  flexibleTabs.value, tabAreaWidth.value, tab => tab.tabId === activeFlexibleTabId.value
))
const hiddenCount = computed(() => flexibleTabs.value.length - visibleTabs.value.length)
const wakeTarget = computed(() => {
  const agent = executionAgents.byId(controlCenter.tabComputerId(controlCenter.activeContentId))
  return canWake(agent) ? agent : null
})
const activeFooter = computed(() => {
  if (wakeTarget.value) return null
  const contentId = controlCenter.activeGlobalSectionId || controlCenter.activeTab?.appId
  if (contentId === 'session' && props.hideSessionFooter) return null
  return contentId === 'browser' && !browser.ready ? null : content(contentId)?.footerComponent
})
const closedIntegrations = computed(() => controlCenterIntegrations.filter(
  (item) => !item.fixed && !item.resource && !controlCenter.tabs.some((tab) => tab.appId === item.id)
))
onMounted(() => {
  if (closedIntegrations.value.some(item => item.id === 'mail') && !mail.accountsLoaded && !mail.accountsLoading) {
    void mail.fetchAccounts().catch(() => {})
  }
  if (closedIntegrations.value.some(item => item.id === 'onedrive') && !oneDrive.accountsLoading) {
    void oneDrive.fetchAccounts({ quiet: true }).catch(() => {})
  }
})
const activeProject = computed(() => projects.items.find(
  (project) => project.id === (chat.current ? chat.current.projectId : chat.sessionsProjectId)
))
const launcherIntegrations = computed(() => closedIntegrations.value.filter((item) => (
  (item.id !== 'mail' || mailControlCenterAvailable(mail))
  && (item.id !== 'automation' || auth.groupPermissions?.automations !== false)
  && (item.id !== 'onedrive' || oneDriveControlCenterAvailable(oneDrive))
  && (item.id !== 'tbs-desk' || tbsDeskControlCenterAvailable(integrations))
  && (item.id !== 'coding' || codingControlCenterAvailable(activeProject.value))
  && (item.id !== 'git' || gitLaunchAvailable(chat.activeContext, executionAgents))
  && (item.id !== 'terminal' || terminalLaunchAvailable(chat.activeContext, executionAgents))
  && (item.id !== 'browser' || browserControlCenterAvailable(chat.activeContext, executionAgents, integrations))
)))
function content(contentId) {
  return controlCenterContentsById.get(contentId)
}

function tabLabel(tab) {
  if (tab.kind === 'file') return tab.fileTarget.name
    + (tab.fileTarget.revision != null ? ` · Version ${tab.fileTarget.revision}` : '')
  if (['terminal', 'browser'].includes(tab.appId)) {
    const agent = executionAgents.byId(chat.activeContext?.preferredExecutionAgentId)
    return agent ? `${content(tab.appId).label} · ${agentDisplayName(agent)}` : content(tab.appId).label
  }
  return content(tab.appId).label
}

async function closePanel() {
  try {
    await controlCenter.setOpen(false)
  } catch {
    // The central API interceptor displays the error and restores the open panel.
    return
  }
  emit('close')
  await nextTick()
  document.getElementById('control-center-toggle')?.focus()
}

async function closeTab(tab) {
  if (tab.kind === 'file') {
    if (workspace.fileTabDirty(tab.tabId) && !await confirm(
      'Sollen die ungespeicherten Änderungen verworfen werden?',
      'Änderungen verwerfen?',
      { okLabel: 'Verwerfen' }
    )) return
    try {
      await controlCenter.closeFile(tab.tabId)
      workspace.discardFileTab(tab.tabId)
    } catch {
      // The central API interceptor displays the error and keeps the draft available.
      return
    }
  } else {
    const generation = controlCenter.requestGeneration
    const sessionId = controlCenter.sessionId
    const draft = tab.appId === 'onedrive' ? oneDrive.drafts[sessionId] : null
    if (draft && !await confirm(
      'Sollen die ungespeicherten Änderungen verworfen werden?',
      'Änderungen verwerfen?',
      { okLabel: 'Verwerfen' }
    )) return
    if (tab.appId === 'browser' && !await confirm(
      'Die gespeicherten Tabs und Webseiten-Anmeldungen dieses Chats werden dauerhaft gelöscht.',
      `${browserRemovalLabel}?`,
      { okLabel: 'Entfernen' }
    )) return
    if (generation !== controlCenter.requestGeneration || (draft && oneDrive.drafts[sessionId] !== draft)) return
    try {
      await controlCenter.removeIntegration(tab.appId)
    } catch {
      // The central API interceptor displays the error.
      return
    }
    if (draft && oneDrive.drafts[sessionId] === draft) oneDrive.discardDraft(sessionId)
    if (generation !== controlCenter.requestGeneration) return
  }
  await nextTick()
  const activeId = controlCenter.activeAppId === 'session'
    ? 'control-center-session-button'
    : `control-center-tab-${controlCenter.activeAppId}`
  document.getElementById(activeId)?.focus()
}

function openContent(contentId, existing = false) {
  const open = existing ? controlCenter.activate : controlCenter.openApp
  void open(contentId).catch(() => {})
}

</script>
