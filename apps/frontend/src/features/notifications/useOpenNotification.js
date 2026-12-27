import { inject } from 'vue'
import { useQuasar } from 'quasar'
import { useRouter } from 'vue-router'
import { useControlCenterStore } from 'stores/control-center'
import { useInAppNotificationStore } from 'stores/in-app-notifications'
import { notificationTargetRoute } from './target'
import { openAndRead } from './native-navigation'

export function useOpenNotification() {
  const router = useRouter()
  const $q = useQuasar()
  const notifications = useInAppNotificationStore()
  const controlCenter = useControlCenterStore()
  const { restoreSplit } = inject('controlCenterLayout', {})
  return async function openTarget(destination, notification = null) {
    const target = notificationTargetRoute(destination)
    const path = target && router.resolve(target).fullPath
    if (!await openAndRead(router, path, notifications, !notification?.readAt && notification?.id)) return false
    try {
      if (target && controlCenter.open) {
        if ($q.screen.lt.md || target.name !== 'chat') await controlCenter.setOpen(false)
        else restoreSplit?.()
      }
    } catch {
      // A panel that cannot close does not undo navigation.
    }
    return true
  }
}
