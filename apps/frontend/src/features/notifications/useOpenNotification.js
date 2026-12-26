import { inject } from 'vue'
import { useQuasar } from 'quasar'
import { isNavigationFailure, NavigationFailureType, useRouter } from 'vue-router'
import { useControlCenterStore } from 'stores/control-center'
import { useInAppNotificationStore } from 'stores/in-app-notifications'
import { notificationTargetRoute } from './target'
import { openNativeNotification } from './native-navigation'

export function useOpenNotification() {
  const router = useRouter()
  const $q = useQuasar()
  const notifications = useInAppNotificationStore()
  const controlCenter = useControlCenterStore()
  const { restoreSplit } = inject('controlCenterLayout', {})
  return async function openTarget(destination, notification = null) {
    const target = notificationTargetRoute(destination)
    if (target?.name === 'chat') {
      if (await openNativeNotification(router, router.resolve(target).fullPath) !== 'opened') return false
    } else if (target) {
      const failure = await router.push(target)
      if (failure && !isNavigationFailure(failure, NavigationFailureType.duplicated)) return false
    }
    try {
      if (target && controlCenter.open) {
        if ($q.screen.lt.md || target.name !== 'chat') await controlCenter.setOpen(false)
        else restoreSplit?.()
      }
      if (notification && !notification.readAt) await notifications.markRead(notification.id)
    } catch {
      // Navigation already succeeded; the unread notification remains available for retry.
    }
    return true
  }
}
