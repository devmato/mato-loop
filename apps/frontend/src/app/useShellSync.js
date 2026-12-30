import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useQuasar } from 'quasar'
import { useRoute, useRouter } from 'vue-router'
import { useAgentIdentityStore } from 'stores/agent-identity'
import { useApprovalStore } from 'stores/approvals'
import { useAuthStore } from 'stores/auth'
import { useAutomationStore } from 'stores/automations'
import { useBrowserStore } from 'stores/browser'
import { useChatStore } from 'src/features/chat/store'
import { useShellJobsStore } from 'src/features/chat/shell-jobs'
import { useSessionTabsStore } from 'src/features/chat/session-tabs-store'
import { useControlCenterStore } from 'stores/control-center'
import { useExecutionAgentStore } from 'stores/execution-agents'
import { agentAvailable } from 'src/features/computers/display'
import { useInAppNotificationStore } from 'stores/in-app-notifications'
import { useIntegrationStore } from 'stores/integrations'
import { useOneDriveStore } from 'stores/onedrive'
import { useProjectStore } from 'stores/projects'
import { useQuestionStore } from 'stores/questions'
import { useSearchStore } from 'stores/search'
import { useTerminalStore } from 'stores/terminal'
import { useWorkspaceStore } from 'stores/workspace'
import { useHomeStore } from 'src/features/home/store'
import { useUserProfileStore } from 'stores/user-profile'
import { useProviderStore } from 'src/features/providers/store'
import { applyBranding, useAppearanceStore } from 'src/features/settings/appearance-store'
import { terminalControlCenterState } from 'src/app/control-center/manifest'
import { dispatchResourceChanges } from 'src/app/resource-changes'
import { isPwaUpdateReload, receiveUpdateTarget, updateComponent } from 'src/app/pwa-update'
import { searchShortcutAction } from 'src/features/search/shortcut'
import { randomUuid } from 'src/utils/random-id'
import { mobile } from 'src/mobile/client'
import { listenForDesktopPush } from 'src/features/notifications/desktop'
import { handleWebPushClick } from 'src/features/notifications/native-navigation'
import { NOTIFICATION_SOUND_KEY, readNotificationSoundSetting, unlockNotificationSound } from 'src/features/notifications/sound'

const PRESENCE_REFRESH_MS = 5000
const IDLE_AFTER_MS = 300_000
const ACTIVITY_EVENTS = ['keydown', 'pointerdown', 'wheel']

export function useShellSync({ drawerOpen, controlCenterVisible, inAppOwner, showPreview }) {
  const $q = useQuasar()
  const route = useRoute()
  const router = useRouter()
  const identity = useAgentIdentityStore()
  const approvals = useApprovalStore()
  const auth = useAuthStore()
  const automations = useAutomationStore()
  const browser = useBrowserStore()
  const chat = useChatStore()
  const shellJobs = useShellJobsStore()
  const sessionTabs = useSessionTabsStore()
  const home = useHomeStore()
  const profile = useUserProfileStore()
  const controlCenter = useControlCenterStore()
  const executionAgents = useExecutionAgentStore()
  const notifications = useInAppNotificationStore()
  const appearance = useAppearanceStore()
  const integrations = useIntegrationStore()
  const oneDrive = useOneDriveStore()
  const projects = useProjectStore()
  const providers = useProviderStore()
  const questions = useQuestionStore()
  const search = useSearchStore()
  const terminal = useTerminalStore()
  const workspace = useWorkspaceStore()
  const routeSessionId = computed(() => (
    typeof route.query.session === 'string' ? route.query.session : null
  ))
  const terminalContextState = computed(() => terminalControlCenterState(chat.current, executionAgents))
  let presenceTimer = null
  let changeSource = null
  let previouslyConnected = false
  let desktopPush = null
  let changeCursor = ''
  let heartbeatTimer = null
  let homeRefreshTimer = null
  let refreshTimer = null
  let retryDelay = 1000
  let retryWaiting = false
  let refreshing = false
  let disposed = false
  const pendingChanges = new Map()
  // The native host can release this exact lease even if the renderer freezes first.
  const presenceClientId = (mobile ? window.matoLoopPresenceClientId : window.matoDesktop?.presenceClientId)
    || randomUuid(window.crypto)
  let suspended = false
  let nativeSuspended = window.matoDesktop?.isSuspended?.() ?? false
  const activeView = ref(appIsFocused())
  const displayedSessionId = computed(() => (
    !chat.loading && route.name === 'chat' && !route.query.subagent
    && routeSessionId.value === chat.current?.id
    && routeSessionId.value === chat.liveTranscriptSessionId
    && !(controlCenterVisible.value && $q.screen.lt.md)
    && !(drawerOpen.value && $q.screen.lt.md)
      ? chat.current.id : null
  ))
  const visibleSessionId = computed(() => activeView.value ? displayedSessionId.value : null)
  let presenceRequest = Promise.resolve()
  let lastPresence = null
  let lastInteraction = activeView.value ? Date.now() : -Infinity

  function handleSearchShortcut(event) {
    const action = searchShortcutAction(event, search.dialogOpen)
    if (action === 'app') {
      event.preventDefault()
      search.openDialog()
    } else if (action === 'browser') {
      search.dialogOpen = false
    }
  }

  function appIsFocused() {
    return !suspended && !nativeSuspended && document.visibilityState === 'visible' && (mobile || document.hasFocus())
  }

  function pushPauseSeconds(active) {
    if (suspended || nativeSuspended) return 0
    if (mobile) return active ? 2 * PRESENCE_REFRESH_MS / 1000 : 0
    const remaining = IDLE_AFTER_MS + lastInteraction - Date.now()
    return Math.ceil(Math.min(IDLE_AFTER_MS, Math.max(0, remaining)) / 1000)
  }

  function refreshAppPresence(event) {
    if (disposed) return
    const active = appIsFocused() && (mobile || Date.now() - lastInteraction < IDLE_AFTER_MS)
    activeView.value = active
    const presence = { clientId: presenceClientId, sessionId: visibleSessionId.value, active }
    const leaving = event === 'leave'
    if (!leaving && lastPresence?.active === active && lastPresence.sessionId === presence.sessionId
      && !(event === 'heartbeat' && active)) return
    lastPresence = presence
    presenceRequest = presenceRequest.then(() => {
      if (lastPresence !== presence) return
      const report = { ...presence, pushSeconds: pushPauseSeconds(active) }
      return leaving ? notifications.markPresent(report, true) : notifications.markPresent(report)
    }).catch(() => {
      if (lastPresence === presence) lastPresence = null
    })
  }

  function recordInteraction(event) {
    if (!event.isTrusted) return
    lastInteraction = Date.now()
    refreshAppPresence()
  }

  function focusApp() {
    // On desktop, returning to the window counts once; remaining focused does not.
    if (appIsFocused()) lastInteraction = Date.now()
    refreshAppPresence()
  }

  function leavePage() {
    suspended = true
    refreshAppPresence('leave')
    chat.flushDraftWrite()
  }

  function resumePage() {
    suspended = false
    focusApp()
  }

  function nativePresenceChanged({ detail }) {
    nativeSuspended = detail
    if (mobile) {
      // The native release may have succeeded while WebKit was frozen.
      refreshAppPresence('heartbeat')
    } else if (nativeSuspended) {
      lastInteraction = -Infinity
      refreshAppPresence('leave')
    } else focusApp()
  }

  function refreshSessionsWhenVisible() {
    refreshAppPresence()
    if (document.visibilityState !== 'visible') {
      chat.flushDraftWrite()
      return
    }
    scheduleChangeRefresh()
  }

  watch(() => chat.draftOwnerUserId, (owner, previous) => {
    if (previous !== undefined && owner !== previous) {
      oneDrive.activeFile = null
      oneDrive.drafts = {}
    }
    void sessionTabs.setOwner(owner).catch(() => {})
  }, { immediate: true })
  watch(() => sessionTabs.items.map(tab => tab.sessionId).filter(Boolean).join(','), () => {
    void chat.refreshTabSummaries().catch(() => {})
  })
  watch(() => sessionTabs.summaries, (summaries, previous) => {
    const changed = Object.values(summaries).filter(summary => summary !== previous[summary.id])
    if (changed.length) chat.updateCachedSessions(changed)
  })
  watch(() => $q.screen.lt.md, mobile => {
    if (mobile) controlCenter.mobileOpen = false
  }, { flush: 'sync' })
  watch([() => automations.dirty, () => workspace.hasDirtyEditors], () => sessionTabs.applyDeferredControlCenterClose())

  function refreshPushState() {
    void notifications.reconcilePush({ suppressErrorToast: true }).catch(() => {})
  }

  function handlePushMessage(event) {
    if (event.data?.type === 'matoloop:notificationclick') return handleWebPushClick(event, router)
    if (event.data?.type !== 'matoloop:push' || event.data.version !== 1) return
    queueChanges([{ resource: 'notifications' }, { resource: 'projects' }, { resource: 'approvals' }, { resource: 'questions' }])
  }

  function unlockSoundAfterInteraction() {
    if (notifications.soundEnabled) void unlockNotificationSound()
  }

  function syncSoundSetting(event) {
    if (event.key === NOTIFICATION_SOUND_KEY || event.key === null) {
      notifications.soundEnabled = readNotificationSoundSetting()
    }
  }

  function queueChanges(changes) {
    if (disposed) return
    if (!changes.length) return
    for (const change of changes) {
      if (change.backgroundCompactions) {
        if (change.resource === 'all') chat.backgroundCompactions.clear()
        for (const [id, preview] of Object.entries(change.backgroundCompactions)) {
          if (preview) chat.backgroundCompactions.set(id, preview)
          else chat.backgroundCompactions.delete(id)
        }
      }
      if (change.resource === 'background_compaction') continue
      if (change.resource === 'all') {
        providers.invalidateAccountQuota()
        profile.stale = true
      } else if (change.resource === 'provider_quota_connection') providers.invalidateAccountQuota(change.providerId)
      // Only a confirmed insert can leave the old window visible during REST verification.
      // Never clear a prior invalidation, even when hints are batched or replayed.
      const { resource, sessionId, summary } = change
      if (resource === 'all') chat.invalidateSessionHistory()
      else if (resource === 'messages') {
        if (change.insertOnly !== true || !sessionId || summary?.id !== sessionId
          || summary.archived !== false || summary.readOnly !== false) chat.invalidateSessionHistory(sessionId)
      } else if (sessionId && (resource === 'sessions' || resource === 'session_read')
        && (summary === null || summary?.archived || summary?.readOnly)) chat.invalidateSessionHistory(sessionId)
      if (pendingChanges.has('all:') && change.resource !== 'notifications') continue
      const key = `${change.resource}:${change.sessionId || change.projectId || change.providerId || ''}`
      // Keep delivery order when different resources describe the same session.
      pendingChanges.delete(key)
      pendingChanges.set(key, change)
    }
    if (pendingChanges.size > 4096 || changes.some(change => change.resource === 'all')) {
      if (pendingChanges.size > 4096) chat.invalidateSessionHistory()
      pendingChanges.clear()
      pendingChanges.set('all:', { resource: 'all' })
      pendingChanges.set('notifications:', { resource: 'notifications' })
    }
    if (retryWaiting && changes.some(change => canRefreshChange(change) || change.resource === 'all')) {
      window.clearTimeout(refreshTimer)
      refreshTimer = null
      retryWaiting = false
    }
    scheduleChangeRefresh()
  }

  function canRefreshChange(change) {
    return document.visibilityState === 'visible' || change.resource === 'notifications'
  }

  function refreshHomeRanking(config) {
    if (!home.loaded && !home.loadRequest) return
    if (!home.displayed || document.visibilityState !== 'visible') {
      if (!home.stale || home.loadRequest) home.invalidate()
      return
    }
    // Keep ranking off the critical path for transcript and status updates.
    homeRefreshTimer ??= window.setTimeout(() => {
      homeRefreshTimer = null
      if (home.displayed && document.visibilityState === 'visible') void home.load(config).catch(() => {})
      else if (!home.stale || home.loadRequest) home.invalidate()
    }, 500)
  }

  function scheduleChangeRefresh(delay = 50) {
    if (!refreshing && refreshTimer === null && pendingChanges.size
      && (document.visibilityState === 'visible' || pendingChanges.has('notifications:'))) {
      refreshTimer = window.setTimeout(refreshChanges, delay)
    }
  }

  async function refreshChanges() {
    refreshTimer = null
    if (disposed) return
    const changes = []
    for (const [key, change] of pendingChanges) {
      if (!canRefreshChange(change)) continue
      pendingChanges.delete(key)
      changes.push(change)
    }
    if (!changes.length) return
    const resources = new Set(changes.map((change) => change.resource))
    const all = resources.has('all')
    const sessionsChanged = all || resources.has('sessions') || resources.has('messages')
    const sessionIds = new Set(changes.map((change) => change.sessionId).filter(Boolean))
    const listChanges = changes.filter((change) => ['sessions', 'messages', 'session_read'].includes(change.resource))
    const refreshAllLists = all || listChanges.some((change) => !change.sessionId)
    const latestSessionChanges = new Map(listChanges.filter(change => change.sessionId).map(change => [change.sessionId, change]))
    const currentSessionChanged = all || listChanges.some(change => change.resource !== 'session_read'
      && (!change.sessionId || change.sessionId === routeSessionId.value))
    const config = { suppressErrorToast: true }
    const projectChanges = changes.filter(change => change.resource === 'project_summaries' && change.projectId)
    const requests = []
    const reload = (resource, request, sessionId = null) => requests.push({ resource, sessionId, request })
    if (auth.authenticated && (all || resources.has('users'))) reload('users', auth.fetchMe(config))
    const shellJobSessionId = shellJobs.sessionId
    if (shellJobSessionId && shellJobSessionId === routeSessionId.value && route.name === 'chat'
      && (all || changes.some(change => change.resource === 'shell_jobs' && (!change.sessionId || change.sessionId === shellJobSessionId)))) {
      reload('shell_jobs', shellJobs.refresh(shellJobSessionId, config), shellJobSessionId)
    }
    const queueChanges = changes.filter(change => change.resource === 'message_queue')
    if (all || queueChanges.some(change => !change.sessionId)) reload('message_queue', chat.refreshServerQueue())
    else if (queueChanges.length) {
      const request = chat.refreshServerQueue(queueChanges.map(change => change.sessionId))
      for (const { sessionId } of queueChanges) reload('message_queue', request, sessionId)
    }
    if (all || resources.has('automations')) reload('automations', automations.fetchAutomations(config))
    if (refreshAllLists || resources.has('projects')) reload('projects', projects.fetchAll(config))
    else if (projectChanges.length) {
      const pushed = projectChanges.filter(change => Object.hasOwn(change, 'summary'))
      const missing = projectChanges.filter(change => !Object.hasOwn(change, 'summary'))
      if (pushed.length) {
        const request = projects.applyEventSummaries(pushed)
        pushed.forEach(({ projectId }) => requests.push({ resource: 'project_summaries', projectId, request }))
      }
      if (missing.length) {
        const request = projects.refreshSummaries(missing.map(change => change.projectId), config)
        missing.forEach(({ projectId }) => requests.push({ resource: 'project_summaries', projectId, request }))
      }
    }
    for (const [resource, store] of [['approvals', approvals], ['questions', questions]]) {
      if (!all && !resources.has(resource)) continue
      // These hints don't contain a session summary. Only a new request can
      // add a row or affect activity; resolving one just changes its badge.
      const seen = !all && (home.loaded || home.loadRequest) ? new Set(store.pending.map(item => item.id)) : null
      const request = store.fetchPending(config)
      reload(resource, seen ? request.then(() => {
        if (!disposed && store.pending.some(item => item.sessionId && item.sessionId !== chat.personalChatSessionId
          && item.actionKind !== 'terminal_command' && !seen.has(item.id))) refreshHomeRanking(config)
      }) : request)
    }
    if (all || resources.has('notifications')) reload('notifications', notifications.fetchLatest(config))
    if (all || resources.has('workspace')) reload('workspace', sessionTabs.refreshWorkspace(config))
    if (executionAgents.loaded || executionAgents.loading || executionAgents.loadFailed) {
      if (all || resources.has('execution_agents')) reload('execution_agents', executionAgents.fetchAll(config, { reconcile: true }))
      else if (resources.has('execution_agent_status')) reload('execution_agent_status', executionAgents.fetchStatus(config))
    }
    if (refreshAllLists || resources.has('projects')) reload('sessions', chat.refreshTabSummaries())
    if (home.loaded || home.loadRequest) {
      const needsRanking = listChanges.length > 0 && home.applySessionChanges(listChanges, chat.personalChatSessionId)
      if (needsRanking || all || resources.has('home') || resources.has('projects')) refreshHomeRanking(config)
    }
    if (sessionsChanged || resources.has('session_read')) {
      if (route.name === 'chat' && routeSessionId.value && !chat.running && currentSessionChanged) {
        reload('messages', chat.refreshSession(routeSessionId.value, config), routeSessionId.value)
      }
      if (refreshAllLists) reload('sessions', chat.invalidateSessionLists(config))
      else if (latestSessionChanges.size) {
        const pushed = [...latestSessionChanges.values()].filter(change => Object.hasOwn(change, 'summary'))
        const missing = [...latestSessionChanges.values()].filter(change => !Object.hasOwn(change, 'summary'))
        if (pushed.length) {
          const request = chat.applySessionSummaries(pushed.map(change => change.sessionId), pushed.map(change => change.summary).filter(Boolean))
          for (const { sessionId } of pushed) reload('sessions', request, sessionId)
        }
        if (missing.length) {
          const request = chat.syncSessionSummaries(missing.map(change => change.sessionId), config)
          for (const { sessionId } of missing) reload('sessions', request, sessionId)
        }
      }
    }
    if ((all || resources.has('permissions')) && controlCenterVisible.value && controlCenter.activeContentId === 'session'
      && chat.current?.id && (all || sessionIds.has(chat.current.id))) reload('permissions', approvals.fetchGrants(config, chat.current.id), chat.current.id)
    refreshing = true
    if (document.visibilityState === 'visible') void dispatchResourceChanges(changes, all)
    const results = await Promise.allSettled(requests.map((item) => item.request))
    refreshing = false
    if (disposed) return
    const hasNewChanges = [...pendingChanges.values()].some(canRefreshChange)
    let retry = false
    results.forEach((result, index) => {
      if (result.status !== 'rejected') return
      const status = result.reason?.response?.status
      if (status == null || status === 408 || status === 429 || status >= 500) {
        const { resource, sessionId, projectId } = requests[index]
        const key = `${resource}:${sessionId || projectId || ''}`
        if (!pendingChanges.has(key)) pendingChanges.set(key, { resource, sessionId, projectId })
        retry = true
      }
    })
    retryWaiting = retry && !hasNewChanges
    scheduleChangeRefresh(retryWaiting ? retryDelay : 50)
    retryDelay = retry ? Math.min(retryDelay * 2, 30_000) : 1000
  }

  // Both surfaces consume the same login-bound live events, never the inbox backlog.
  const previewOwner = computed(() => notifications.desktopPushOwner || inAppOwner.value)
  watch(() => notifications.desktopPushOwner, () => {
    desktopPush?.dispose()
    desktopPush = null
    if (notifications.desktopPushOwner) desktopPush = listenForDesktopPush(router, notifications)
  })
  watch(previewOwner, () => {
    if (changeSource) connectChanges()
  })

  function connectChanges() {
    if (disposed) return
    chat.setSessionHistorySyncInterrupted(true)
    changeSource?.close()
    const params = new URLSearchParams()
    if (changeCursor) params.set('cursor', changeCursor)
    const component = !mobile && updateComponent()
    if (component) params.set('update', component)
    const owner = previewOwner.value
    if (owner) params.set('desktopOwner', owner)
    if (notifications.desktopPushOwner) desktopPush ??= listenForDesktopPush(router, notifications)
    const query = params.toString()
    const source = new EventSource(query ? `/api/events?${query}` : '/api/events')
    changeSource = source
    if (component) source.addEventListener('update-target', event => {
      if (!disposed && source === changeSource) receiveUpdateTarget(event.data)
    })
    if (owner) source.addEventListener('desktop-push', event => {
      if (disposed || source !== changeSource || suspended || nativeSuspended || owner !== previewOwner.value) return
      const payload = JSON.parse(event.data)
      if (!appIsFocused()) {
        desktopPush?.show(payload)
      } else if (owner === inAppOwner.value && payload?.version === 1 && payload.notification?.target?.sessionId) {
        showPreview(payload.notification)
      }
    })
    const heartbeat = () => {
      if (disposed || changeSource !== source) return
      window.clearTimeout(heartbeatTimer)
      heartbeatTimer = window.setTimeout(connectChanges, 45_000)
    }
    source.onopen = () => {
      if (disposed || changeSource !== source) return
      if (previouslyConnected) window.dispatchEvent(new Event('matoloop:backend-reconnected'))
      previouslyConnected = true
      heartbeat()
      void chat.reconcileUnconfirmedOutbox({ refreshQueue: true }).catch(() => {})
      if (shellJobs.sessionId && shellJobs.sessionId === routeSessionId.value && route.name === 'chat') {
        queueChanges([{ resource: 'shell_jobs', sessionId: shellJobs.sessionId }])
      }
    }
    source.onerror = () => {
      if (!disposed && changeSource === source) chat.setSessionHistorySyncInterrupted(true)
    }
    function received(event) {
      if (event.lastEventId) {
        changeCursor = event.lastEventId
        chat.setSessionHistorySyncInterrupted(false)
      }
      heartbeat()
    }
    source.addEventListener('keepalive', event => {
      if (disposed || changeSource !== source) return
      received(event)
    })
    source.addEventListener('changed', (event) => {
      if (disposed || changeSource !== source) return
      queueChanges(JSON.parse(event.data))
      received(event)
    })
    heartbeat()
  }

  function preventDiscardOnUnload(event) {
    if ((!workspace.hasDirtyEditors || isPwaUpdateReload()) && !Object.keys(oneDrive.drafts).length) return
    event.preventDefault()
    event.returnValue = ''
  }

  watch(() => [notifications.unreadCount, appearance.appName, appearance.description, appearance.logoUrl, appearance.customLogo],
    () => applyBranding(appearance, notifications.unreadCount), { immediate: true })

  watch(visibleSessionId, refreshAppPresence)
  watch(() => [visibleSessionId.value, chat.current?.hasUnreadMessages, chat.current?.messages?.length], ([id, unread], previous = []) => {
    if (id && (unread || id !== previous[0])) void chat.markSessionRead(chat.current).catch(() => {})
  }, { immediate: true, flush: 'post' })

  watch(
    () => [
      chat.current?.id || null,
      chat.current?.preferredExecutionAgentId || null,
      terminalContextState.value.agent?.connected === true,
      terminalContextState.value.available,
      controlCenter.tabs.some((tab) => tab.appId === 'terminal'),
      route.name === 'chat'
    ],
    ([sessionId, agentId, connected, supported, tabPresent, onChatRoute]) => {
      terminal.syncContext({ sessionId, agentId, connected, supported, tabPresent, onChatRoute })
    },
    { immediate: true }
  )

  watch(() => route.name, (name) => {
    if (name !== 'chat') return controlCenter.cancelPendingReveal()
    const quiet = { suppressErrorToast: true }
    void Promise.allSettled([
      integrations.fetchCatalog(quiet), integrations.fetchBrowser(quiet), integrations.fetchTbsDesk(quiet)
    ])
  }, { immediate: true })

  watch([() => chat.current?.id, () => controlCenter.ready,
    () => automations.items.some((item) => item.executionSessionId === chat.current?.id)],
  ([id, ready, configured]) => {
    if (id && ready && configured) void controlCenter.ensureApp('automation')?.catch(() => {})
  }, { immediate: true })

  watch(() => route.name === 'chat' && routeSessionId.value === chat.current?.id ? chat.current?.id : null,
    (id) => browser.setDisplayedSession(id), { immediate: true, flush: 'sync' })

  watch(() => [
    chat.current?.id, chat.current?.preferredExecutionAgentId, browser.sessionId,
    agentAvailable(executionAgents.byId(browser.agentId)),
    (integrations.catalogLoaded && !integrations.catalogLoadFailed && !integrations.adapterAvailable('browser', 'personal'))
      || (integrations.browserLoaded && !integrations.browser.instances.some((item) => item.id === browser.integrationId
        && item.executionAgentId === browser.agentId && item.enabled)),
    controlCenter.sessionId === browser.sessionId && controlCenter.ready
      ? controlCenter.confirmedState.tabs.some((tab) => tab.appId === 'browser') : true
  ], ([sessionId, agentId, , connected, accessRevoked, tabPresent]) => {
    browser.syncContext({ sessionId, agentId, connected, accessRevoked: Boolean(accessRevoked), tabPresent })
  }, { immediate: true, flush: 'post' })

  onMounted(async () => {
    window.addEventListener('keydown', handleSearchShortcut)
    window.addEventListener('focus', focusApp)
    window.addEventListener('blur', refreshAppPresence)
    window.addEventListener('beforeunload', preventDiscardOnUnload)
    window.addEventListener('pagehide', leavePage)
    window.addEventListener('pageshow', resumePage)
    window.addEventListener('matoloop:presence-suspended', nativePresenceChanged)
    for (const type of ACTIVITY_EVENTS) window.addEventListener(type, recordInteraction, { capture: true, passive: true })
    document.addEventListener('visibilitychange', refreshSessionsWhenVisible)
    window.addEventListener('matoloop:service-worker-ready', refreshPushState)
    window.addEventListener('storage', syncSoundSetting)
    window.addEventListener('click', unlockSoundAfterInteraction, true)
    window.addEventListener('keydown', unlockSoundAfterInteraction, true)
    window.navigator.serviceWorker?.addEventListener('message', handlePushMessage)
    presenceTimer = window.setInterval(() => refreshAppPresence('heartbeat'), PRESENCE_REFRESH_MS)
    connectChanges()
    refreshAppPresence()
    await Promise.allSettled([
      notifications.reconcilePush({ suppressErrorToast: true }),
      identity.fetchIdentity()
    ])
  })

  onBeforeUnmount(() => {
    disposed = true
    desktopPush?.dispose()
    chat.setSessionHistorySyncInterrupted(true)
    changeSource?.close()
    window.clearTimeout(heartbeatTimer)
    window.clearTimeout(refreshTimer)
    window.clearTimeout(homeRefreshTimer)
    applyBranding(appearance)
    window.removeEventListener('keydown', handleSearchShortcut)
    window.removeEventListener('focus', focusApp)
    window.removeEventListener('blur', refreshAppPresence)
    presenceRequest = presenceRequest.catch(() => {}).then(() => notifications.markPresent({
      clientId: presenceClientId, sessionId: null, active: false, pushSeconds: 0
    })).catch(() => {})
    window.removeEventListener('beforeunload', preventDiscardOnUnload)
    window.removeEventListener('pagehide', leavePage)
    window.removeEventListener('pageshow', resumePage)
    window.removeEventListener('matoloop:presence-suspended', nativePresenceChanged)
    for (const type of ACTIVITY_EVENTS) window.removeEventListener(type, recordInteraction, true)
    chat.flushDraftWrite()
    terminal.release()
    browser.release()
    document.removeEventListener('visibilitychange', refreshSessionsWhenVisible)
    window.removeEventListener('matoloop:service-worker-ready', refreshPushState)
    window.removeEventListener('storage', syncSoundSetting)
    window.removeEventListener('click', unlockSoundAfterInteraction, true)
    window.removeEventListener('keydown', unlockSoundAfterInteraction, true)
    window.navigator.serviceWorker?.removeEventListener('message', handlePushMessage)
    window.clearInterval(presenceTimer)
  })
}
