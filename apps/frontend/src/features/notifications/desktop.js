import { isNavigationFailure, NavigationFailureType } from 'vue-router'
import { api } from 'src/boot/axios'
import { randomUuid } from 'src/utils/random-id'
import { device } from 'src/mobile/client'
import { parsePushPayload, pushTargetPath } from './push'

export function desktopBridge() {
  if (device || typeof window === 'undefined' || window.top !== window) return null
  const bridge = window.matoDesktop
  return typeof bridge?.notify === 'function' && typeof bridge.onNotificationClick === 'function'
    && typeof bridge.setAuthenticated === 'function' ? bridge : null
}

export function submitPreviewAction({ ref, ticket }, action, text) {
  return api.post('/notifications/desktop/action', {
    refs: [ref], ticket, action, ...(text !== undefined ? { text } : {})
  }, { suppressErrorToast: true, timeout: 30000 })
}

export function listenForDesktopPush(router, notifications) {
  const bridge = desktopBridge()
  if (!bridge) return
  // Only accept clicks for previews issued in this signed-in shell. Never trust a native URL.
  const targets = new Map()
  const unsubscribe = bridge.onNotificationClick(async (id, action = 'open', text) => {
    const entry = targets.get(id)
    if (!entry || entry.owner !== notifications.desktopPushOwner) return
    targets.delete(id)
    if (action !== 'open') {
      if (!entry.ticket || !entry.ref) return
      try {
        await submitPreviewAction(entry, action, text)
      } catch {
        // A timeout may follow acceptance. Never replay a message or approval.
        if (entry.owner !== notifications.desktopPushOwner || disposed) return
        targets.set(id, { owner: entry.owner, path: entry.path })
        bridge.notify({ id, title: 'Aktion nicht bestätigt', body: 'Prüfe den aktuellen Stand in MatoLoop.' })
      }
      return
    }
    try {
      const failure = await router.push(entry.path)
      if (failure && !isNavigationFailure(failure, NavigationFailureType.duplicated)) return
      if (entry.notificationId && entry.owner === notifications.desktopPushOwner) await notifications.markRead(entry.notificationId)
    } catch {
      // The inbox stays available when navigation or acknowledgement fails.
    }
  })
  let disposed = false
  return {
    show(payload) {
      const owner = notifications.desktopPushOwner
      if (disposed || !owner || payload?.version !== 1 || !payload.notification?.title) return
      const { title, options } = parsePushPayload(payload)
      const { notificationId, target } = options.data
      const { ref, ticket, category } = payload.notification
      const id = notificationId || ref || randomUuid()
      if (options.silent || targets.has(id)) return
      const path = pushTargetPath(target || { type: 'actions' })
      targets.set(id, { owner, notificationId, path, ref, ticket })
      if (targets.size > 256) targets.delete(targets.keys().next().value)
      bridge.notify({ id, title, body: options.body || '', ...(ticket && ref ? { category } : {}) })
    },
    dispose() {
      disposed = true
      targets.clear()
      bridge.closeBanners?.()
      unsubscribe()
    }
  }
}
