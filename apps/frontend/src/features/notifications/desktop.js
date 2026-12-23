import { isNavigationFailure, NavigationFailureType } from 'vue-router'
import { randomUuid } from 'src/utils/random-id'
import { device } from 'src/mobile/client'
import { parsePushPayload, pushTargetPath } from './push'

export function desktopBridge() {
  if (device || typeof window === 'undefined' || window.top !== window) return null
  const bridge = window.matoDesktop
  return typeof bridge?.notify === 'function' && typeof bridge.onNotificationClick === 'function'
    && typeof bridge.setAuthenticated === 'function' ? bridge : null
}

export function listenForDesktopPush(router, notifications) {
  const bridge = desktopBridge()
  if (!bridge) return
  // Only accept clicks for previews issued in this signed-in shell. Never trust a native URL.
  const targets = new Map()
  const unsubscribe = bridge.onNotificationClick(async id => {
    const entry = targets.get(id)
    if (!entry || entry.owner !== notifications.desktopPushOwner) return
    targets.delete(id)
    try {
      const failure = await router.push(entry.path)
      if (failure && !isNavigationFailure(failure, NavigationFailureType.duplicated)) return
      if (entry.notificationId && entry.owner === notifications.desktopPushOwner) await notifications.markRead(id)
    } catch {
      // The inbox stays available when navigation or acknowledgement fails.
    }
  })
  return {
    show(payload) {
      const owner = notifications.desktopPushOwner
      if (!owner || payload?.version !== 1 || !payload.notification?.title) return
      const { title, options } = parsePushPayload(payload)
      const { notificationId, target } = options.data
      const id = notificationId || randomUuid()
      if (options.silent || targets.has(id)) return
      const path = pushTargetPath(target || { type: 'actions' })
      targets.set(id, { owner, notificationId, path })
      if (targets.size > 256) targets.delete(targets.keys().next().value)
      bridge.notify({ id, title, body: options.body || '' })
    },
    dispose() {
      targets.clear()
      unsubscribe()
    }
  }
}
