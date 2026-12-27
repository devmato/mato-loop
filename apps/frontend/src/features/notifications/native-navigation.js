import { nextTick, watch } from 'vue'
import { isNavigationFailure, NavigationFailureType } from 'vue-router'
import { waitForRefresh } from 'src/utils/queued-refresh'
import { pushTargetPath } from './push'

export function handleWebPushClick(event, router) {
  if (event.data?.type !== 'matoloop:notificationclick' || event.data.version !== 1
    || !event.source || event.source !== navigator.serviceWorker.controller) return
  const port = event.ports[0]
  if (!port) return
  port.onmessage = ({ data }) => {
    port.close()
    const path = pushTargetPath(data)
    if (path !== '/') void openNativeNotification(router, path).catch(() => {})
  }
  port.postMessage('ready')
}

// Inbox, live cards and desktop clicks acknowledge only a successfully opened target.
export async function openAndRead(router, path, notifications, id, isCurrent = () => true) {
  if (path && await openNativeNotification(router, path) !== 'opened') return false
  if (id && isCurrent()) {
    try {
      await notifications.markRead(id)
    } catch {
      // Navigation succeeded. Keep the unread item available for retry.
    }
  }
  return true
}

export async function openNativeNotification(router, path) {
  if (typeof path !== 'string' || !/^\/(?![/\\])/.test(path)) return 'cancelled'
  const target = router.resolve(path)
  const failure = await router.push(path)
  if (failure && !isNavigationFailure(failure, NavigationFailureType.duplicated)) return 'cancelled'
  const { session, approval, question } = target.query
  if (!session) return router.currentRoute.value.fullPath === target.fullPath ? 'opened' : 'cancelled'

  const matches = () => {
    const { name, query } = router.currentRoute.value
    return name === 'chat' && query.session === session && query.approval === approval
      && query.question === question && !query.subagent
  }
  if (!matches()) return 'retry'
  const { useChatStore } = await import('src/features/chat/store')
  const chat = useChatStore()
  if (!matches()) return 'cancelled'
  window.dispatchEvent(new Event('matoloop:reveal-chat'))
  // An already mounted chat can have an old pending list after suspension.
  if (approval || question) {
    const store = approval ? (await import('stores/approvals')).useApprovalStore()
      : (await import('stores/questions')).useQuestionStore()
    if (!matches()) return 'cancelled'
    if (!store.forSession(session).some(item => item.id === (approval || question))) {
      try {
        await store.fetchPending({ suppressErrorToast: true })
        await waitForRefresh(store)
      } catch {
        return matches() ? 'retry' : 'cancelled'
      }
    }
  }
  await nextTick()
  // Keep the target through the chat's own load-error/retry UI. A later navigation wins.
  const live = () => !chat.loading && chat.liveTranscriptSessionId === session
  const done = () => !matches() || live()
  if (!done()) await new Promise(resolve => {
    const finish = () => { clearTimeout(timer); stop(); resolve() }
    const timer = setTimeout(finish, 30000)
    const stop = watch(done, finish, { flush: 'post' })
  })
  if (!matches()) return 'cancelled'
  return live() ? 'opened' : 'retry'
}
