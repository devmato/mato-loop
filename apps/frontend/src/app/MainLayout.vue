<template>
  <q-layout
    view="hHh Lpr fFf"
    class="app-shell"
    :class="{
      'app-shell--chat': route.name === 'chat',
      'app-shell--top-session-tabs': route.name === 'chat' && preferences.sessionTabsEnabled && preferences.sessionTabsPosition === 'top' && !$q.screen.lt.sm,
      'app-shell--navigation-overlay': showFloatingNavigation,
      'app-shell--floating-chat-controls': route.name === 'chat' && showFloatingControls
    }"
    :style="route.name === 'chat' ? { minHeight: 0 } : undefined"
  >
    <AppNavigation ref="navigation" v-model="drawerOpen" :width="drawerWidth" :confirm-discarded-edit="confirmDiscardedEdit" />
    <SessionDialogs />

    <div v-if="showFloatingControls" class="app-floating-controls" aria-label="Schnellaktionen">
      <q-btn
        v-if="showFloatingNavigation"
        id="app-navigation-toggle"
        class="app-floating-control app-floating-control--flat"
        round
        flat
        icon="menu"
        aria-label="Navigation öffnen"
        aria-controls="app-navigation-drawer"
        :aria-expanded="drawerOpen"
        @click="openNavigation"
      />
      <q-space />
      <q-btn
        v-if="showFloatingControlCenter"
        id="control-center-toggle"
        class="app-floating-control"
        round
        unelevated
        icon="apps"
        :aria-label="controlCenterLabel"
        :aria-expanded="controlCenterVisible"
        aria-controls="control-center-panel"
        @click="openControlCenter"
      >
        <span v-if="notifications.unreadCount > 0" class="app-unread-dot bg-negative" aria-hidden="true" />
      </q-btn>
    </div>

    <q-dialog
      :transition-duration="0"
      v-if="route.name === 'chat' && $q.screen.lt.md"
      :model-value="controlCenterVisible"
      aria-label="Control Center"
      maximized
      @update:model-value="setControlCenterOpen"
    >
      <q-card class="app-file-dialog">
        <ControlCenterPanel />
      </q-card>
    </q-dialog>

    <Teleport v-if="inAppOwner" to=".app-notices">
      <NotificationToasts :key="inAppOwner" ref="toasts" />
    </Teleport>
    <q-page-container>
      <router-view />
    </q-page-container>
  </q-layout>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, provide, ref, shallowRef, watch } from 'vue'
import { useQuasar } from 'quasar'
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter } from 'vue-router'
import AppNavigation from 'src/app/AppNavigation.vue'
import ControlCenterPanel from 'src/app/control-center/ControlCenterPanel.vue'
import { useShellSync } from 'src/app/useShellSync'
import { mobile } from 'src/mobile/client'
import NotificationToasts from 'src/features/notifications/NotificationToasts.vue'
import { useAutomationStore } from 'stores/automations'
import { useChatStore } from 'src/features/chat/store'
import { useSidebarSessions } from 'src/features/chat/useSidebarSessions'
import SessionDialogs from 'src/features/chat/components/SessionDialogs.vue'
import { useApprovalStore } from 'stores/approvals'
import { useQuestionStore } from 'stores/questions'
import { useProjectStore } from 'stores/projects'
import { useSessionTabsStore } from 'src/features/chat/session-tabs-store'
import { useUserPreferencesStore } from 'src/features/settings/user-preferences-store'
import { useControlCenterStore } from 'stores/control-center'
import { useInAppNotificationStore } from 'stores/in-app-notifications'
import { useWorkspaceStore } from 'stores/workspace'
import { useConfirm } from 'src/composables/confirm'
import { fileCommentComposerKey } from 'src/features/files/file-comments'

defineOptions({ name: 'MainLayout' })

const $q = useQuasar()
const drawerWidth = 288
const navigation = ref(null)
const route = useRoute()
const chat = useChatStore()
provide(fileCommentComposerKey, shallowRef(null))
const sessionTabs = useSessionTabsStore()
const preferences = useUserPreferencesStore()
const controlCenter = useControlCenterStore()
const workspace = useWorkspaceStore()
const { confirm } = useConfirm()
const automations = useAutomationStore()
const notifications = useInAppNotificationStore()
const controlCenterVisible = computed(() => controlCenter.open)
const controlCenterMaximized = ref(false)
const drawerKey = 'matoLoopDesktopDrawerOpen'
const desktopDrawer = ref(true)
try { desktopDrawer.value = localStorage.getItem(drawerKey) !== 'false' } catch { /* Storage is optional. */ }
const mobileDrawer = ref(false)
const crowded = computed(() => {
  if ($q.screen.lt.md || route.name !== 'chat' || !controlCenterVisible.value || controlCenterMaximized.value) return false
  // Use the width with the drawer open so hiding it cannot trigger a resize loop.
  const workspaceWidth = $q.screen.width - drawerWidth
  const chatWidth = workspaceWidth * controlCenter.splitRatio / 100
  return Math.min(chatWidth, workspaceWidth - chatWidth - 16) < 320
})
const temporarilyHidden = ref(crowded.value)
watch(crowded, value => { temporarilyHidden.value = value })
watch([() => $q.screen.lt.md, controlCenterVisible], ([mobile, open]) => {
  if (!mobile || open) mobileDrawer.value = false
})
const drawerOpen = computed({
  get: () => $q.screen.lt.md ? mobileDrawer.value : desktopDrawer.value && !temporarilyHidden.value,
  set(open) {
    if ($q.screen.lt.md) {
      mobileDrawer.value = open
      return
    }
    temporarilyHidden.value = false
    desktopDrawer.value = open
    try { localStorage.setItem(drawerKey, String(open)) } catch { /* Keep the choice in memory. */ }
  }
})
const showControlCenterNavigation = computed(() => (
  route.name === 'chat' && !$q.screen.lt.md && controlCenterVisible.value
  && controlCenterMaximized.value && !drawerOpen.value
))
const showFloatingNavigation = computed(() => !drawerOpen.value && !showControlCenterNavigation.value)
provide('controlCenterLayout', {
  maximized: controlCenterMaximized,
  showNavigation: showControlCenterNavigation,
  openNavigation,
  restoreSplit
})
watch([
  () => route.name,
  () => route.query.session,
  () => route.query.subagent,
  () => route.query.message,
  () => !route.query.session && route.query.project,
  () => Object.hasOwn(route.query, 'new'),
  () => Object.hasOwn(route.query, 'personal')
], ([name, sessionId, subagentId, messageId, project, isNew, isPersonal], previous) => {
  const [previousName, previousSessionId, previousSubagentId, previousMessageId, previousProject, wasNew, wasPersonal] = previous
  // Opening a tool in a draft can create its backing session without navigating to the chat.
  if (name === 'chat' && !previousSessionId && sessionId && sessionId === chat.current?.id
    && !subagentId && !messageId && typeof route.query.controlCenter === 'string') return
  // Tool links can clear a message anchor without requesting the chat.
  if (name !== previousName || sessionId !== previousSessionId || subagentId !== previousSubagentId
    || (messageId && messageId !== previousMessageId) || project !== previousProject
    || isNew !== wasNew || isPersonal !== wasPersonal) restoreSplit()
})
const showFloatingControlCenter = computed(() => route.name === 'chat' && !controlCenterVisible.value)
const showFloatingControls = computed(() => (
  showFloatingNavigation.value || showFloatingControlCenter.value
))
const controlCenterLabel = computed(() => notifications.unreadCount
  ? `Benachrichtigungen im Control Center öffnen, ${notifications.unreadCount} ungelesen`
  : 'Control Center öffnen')
const toasts = ref(null)
const inAppOwner = computed(() => preferences.inAppNotificationsEnabled
  && (preferences.inAppNotificationsMobile || !(mobile || $q.platform.is.mobile)) ? chat.draftOwnerUserId : null)
useShellSync({
  drawerOpen, controlCenterVisible, inAppOwner,
  showPreview: notice => toasts.value?.show(notice)
})
const sessionActions = useSidebarSessions({
  chat, projects: useProjectStore(), approvals: useApprovalStore(), questions: useQuestionStore(),
  workspace, controlCenter, automations, route, router: useRouter(), $q, confirm, drawerOpen, restoreSplit, confirmDiscardedEdit
})
provide('sessionActions', sessionActions)
provide('deleteActions', {
  sessions: (session, options = { permanent: true }) => sessionActions.removeSession(session, options),
  projects: (project, options = { permanent: true }) => navigation.value?.deleteProject(project, options)
})
watch(() => sessionTabs.generation, () => {
  sessionActions.renameDialogOpen.value = sessionActions.moveDialogOpen.value = false
})

function openNavigation() {
  drawerOpen.value = true
}

function restoreSplit() {
  controlCenterMaximized.value = false
}

function revealNotificationChat() {
  restoreSplit()
  mobileDrawer.value = false
  if ($q.screen.lt.md) void setControlCenterOpen(false)
  const sessionId = route.query.session
  delete sessionTabs.readingPositions[sessionId]
  sessionTabs.followLatestRequest = { sessionId }
}
onMounted(() => window.addEventListener('matoloop:reveal-chat', revealNotificationChat))
onBeforeUnmount(() => window.removeEventListener('matoloop:reveal-chat', revealNotificationChat))

async function confirmDiscardedEdit({ discard = true } = {}) {
  if (!workspace.hasDirtyEditors && !automations.dirty) return true
  const accepted = await confirm(
    'Sollen die ungespeicherten Änderungen verworfen werden?',
    'Änderungen verwerfen?',
    { okLabel: 'Verwerfen' }
  )
  if (accepted && discard) {
    workspace.discardAllEdits()
    automations.dirty = false
  }
  return accepted
}

async function openControlCenter() {
  try {
    await controlCenter.openApp(notifications.unreadCount ? 'notifications' : controlCenter.activeContentId || 'files')
  } catch {
    // The central API interceptor displays the error and restores the previous tabs.
  }
}

async function setControlCenterOpen(open) {
  try {
    await controlCenter.setOpen(open)
  } catch {
    // The central API interceptor displays the error and restores the previous state.
  }
}

onBeforeRouteUpdate((to, from) => {
  if (to.name === 'chat' && from.name === 'chat'
    && to.query.session === from.query.session && to.query.project === from.query.project) return true
  if (to.name === 'chat' && from.name === 'chat'
    && to.query.session === from.query.session
    && (to.query.subagent !== from.query.subagent
      || (to.query.project !== from.query.project
        && to.query.session === chat.current?.id
        && !controlCenter.fileTabs.some((tab) => (
          tab.fileTarget.scope === 'session'
          && tab.fileTarget.rootIdentity !== chat.current?.id
          && workspace.fileTabDirty(tab.tabId)
        ))))) return true
  return confirmDiscardedEdit()
})
onBeforeRouteLeave(confirmDiscardedEdit)
</script>
