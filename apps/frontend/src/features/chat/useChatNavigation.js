import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useSessionTabsStore } from './session-tabs-store'

export function useChatNavigation({ chat, route, router, composer, controlCenter, subagents, projects, transcriptPositioned }) {
  const tabs = useSessionTabsStore()
  const queryId = key => computed(() => typeof route.query[key] === 'string' ? route.query[key] : null)
  const routeSessionId = queryId('session')
  const routeProjectId = queryId('project')
  const routeMessageId = queryId('message')
  const routeSubagentId = queryId('subagent')
  const newSessionRequested = computed(() => Object.hasOwn(route.query, 'new'))
  const personalRequested = computed(() => Object.hasOwn(route.query, 'personal')
    && !['session', 'new', 'project'].some(key => Object.hasOwn(route.query, key)))
  const destination = computed(() => routeSessionId.value ? `session:${routeSessionId.value}`
    : personalRequested.value ? 'personal' : `draft:${route.fullPath}`)
  const routeSession = computed(() => {
    const id = routeSessionId.value
    if (!id) return null
    if (chat.current?.id === id) return chat.current
    // Cached metadata can establish editability without making it the active session.
    const recent = chat.sessionDetails.find(session => session.id === id)
    const cached = tabs.summaries[id] || chat.findCachedSession(id)
    return cached?.readOnly || cached?.archived || cached?.archivedAt ? cached
      : recent || (cached?.readOnly === false && cached.archived === false ? cached : null)
  })
  const audioNavigationPending = ref(false)
  let operation
  let disposed = false

  async function reconcileProject() {
    if (chat.current?.id !== routeSessionId.value || !chat.current
      || (chat.current.projectId || null) === routeProjectId.value) return
    const query = { ...route.query }
    if (chat.current.projectId) query.project = chat.current.projectId
    else delete query.project
    await router.replace({ name: 'chat', query })
  }

  async function loadRouteSession() {
    const request = { destination: destination.value, owner: chat.draftOwnerUserId }
    operation = request
    const current = () => !disposed && operation === request
      && destination.value === request.destination && chat.draftOwnerUserId === request.owner
    const id = routeSessionId.value
    audioNavigationPending.value = Boolean(composer.value?.hasAudioActivity?.())
    if (audioNavigationPending.value) {
      try {
        await composer.value?.prepareAudioNavigation?.()
      } finally {
        if (operation === request) audioNavigationPending.value = false
      }
    }
    if (!current()) return
    if (personalRequested.value) {
      await chat.loadSession(null)
      if (!current()) return
      chat.loading = true
      try {
        const session = await chat.ensurePersonalChat()
        if (current() && session) {
          const query = { ...route.query, session }
          delete query.personal
          await router.replace({ name: 'chat', query })
        }
      } catch (error) {
        if (current()) chat.loadError = error
      } finally {
        if (current()) chat.loading = false
      }
      return
    }
    const session = await chat.loadSession(id).catch(() => null)
    if (!current()) return
    if (session?.readOnly && session.parentSessionId) {
      await router.replace({ name: 'chat', query: { session: session.parentSessionId, subagent: session.id } })
      return
    }
    if (chat.selectedSessionId !== id || chat.loadError) return
    await reconcileProject()
    if (!current()) return
    if (typeof route.query.controlCenter === 'string') {
      try { await controlCenter.openApp(route.query.controlCenter) } catch { /* Central API toast. */ }
    }
  }

  watch([destination, () => chat.draftOwnerUserId], ([, owner], [previous, previousOwner]) => {
    // Attaching a just-created session preserves its composer and pending message DOM.
    if (owner === previousOwner && routeSessionId.value && previous?.startsWith('draft:') && chat.current?.id === routeSessionId.value) return
    void loadRouteSession()
  }, { immediate: true })
  watch(routeProjectId, () => { void reconcileProject() })
  watch(() => routeSessionId.value === chat.current?.id && !chat.sessionVerifying && !chat.cachedTranscript
    ? routeSessionId.value : null, id => {
    if (!id) void subagents.loadChildren(null)
  }, { flush: 'post' })
  watch(() => (transcriptPositioned.value || routeSubagentId.value)
    && routeSessionId.value === chat.current?.id && !chat.sessionVerifying && !chat.cachedTranscript
    ? routeSessionId.value : null, id => {
    if (id && subagents.parentId !== id) void subagents.loadChildren(id)
  }, { immediate: true, flush: 'post' })
  watch(() => chat.createdSessionResult, async result => {
    if (!result) return
    if (!routeSessionId.value) useSessionTabsStore().attachDraft(result.sessionId, result.projectId || routeProjectId.value)
    chat.createdSessionResult = null
    if (routeProjectId.value) void projects.fetchAll().catch(() => {})
    await router.replace({ name: 'chat', query: {
      ...(result.projectId || routeProjectId.value ? { project: result.projectId || routeProjectId.value } : {}),
      session: result.sessionId,
      ...(result.appId ? { controlCenter: result.appId } : {}),
      ...(result.appId === 'automation' ? { automation: 'new' } : {})
    } })
  })
  onBeforeUnmount(() => { disposed = true; operation = null; void subagents.loadChildren(null) })
  return {
    routeSessionId, routeProjectId, routeMessageId, routeSubagentId, routeSession,
    destination, personalRequested, newSessionRequested, audioNavigationPending, loadRouteSession
  }
}
