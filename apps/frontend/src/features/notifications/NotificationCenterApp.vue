<template>
  <section class="notification-center-app column full-height no-wrap" aria-labelledby="notification-app-title">
    <q-scroll-area class="col">
      <div class="q-pa-md">
        <div class="row items-start no-wrap q-gutter-sm q-mb-md">
          <div class="col">
            <h2 id="notification-app-title" class="text-subtitle1 text-weight-bold q-my-none">
              Benachrichtigungen
              <q-badge v-if="notifications.unreadCount" rounded color="primary" :label="notifications.unreadCount" />
            </h2>
          </div>
          <q-btn
            flat
            round
            dense
            :icon="notifications.soundEnabled ? 'volume_up' : 'volume_off'"
            aria-label="Benachrichtigungston"
            :aria-pressed="notifications.soundEnabled"
            @click="notifications.setSoundEnabled(!notifications.soundEnabled)"
          >
            <q-tooltip>Ton bei neuen Benachrichtigungen {{ notifications.soundEnabled ? 'ausschalten' : 'einschalten' }}</q-tooltip>
          </q-btn>
          <q-btn
            flat
            round
            dense
            icon="done_all"
            aria-label="Alle Benachrichtigungen als gelesen markieren"
            :disable="!notifications.unreadCount || Boolean(notifications.markingId || notifications.deletingId)"
            :loading="notifications.markingAll"
            @click="markAllRead"
          >
            <q-tooltip>Alle als gelesen markieren</q-tooltip>
          </q-btn>
          <q-btn
            flat
            round
            dense
            icon="refresh"
            aria-label="Benachrichtigungen aktualisieren"
            :loading="refreshing"
            @click="refresh"
          >
            <q-tooltip>Benachrichtigungen aktualisieren</q-tooltip>
          </q-btn>
        </div>
        <q-item class="app-surface-tonal rounded-borders q-mb-md">
          <q-item-section avatar><q-icon name="notifications_active" color="primary" /></q-item-section>
          <q-item-section>
            <q-item-label>Push-Benachrichtigungen</q-item-label>
            <q-item-label caption aria-live="polite">{{ pushStatus }}</q-item-label>
            <q-item-label v-if="device" caption>Wer Vorschauen auf dem Sperrbildschirm sehen kann, bestimmst du in den iOS-Einstellungen.</q-item-label>
            <q-btn v-if="deviceFailed" flat dense no-caps color="primary" label="Erneut versuchen" @click="refreshDevice" />
            <q-btn v-else-if="state?.permission === 'denied'" flat dense no-caps color="primary" label="iOS-Einstellungen öffnen" @click="openNotificationSettings" />
          </q-item-section>
          <q-item-section side>
            <q-btn
              v-if="!device && !notifications.desktopOwner && (!notifications.pushConfigured || !notifications.pushServerEnabled) && auth.isAdmin"
              flat
              no-caps
              color="primary"
              icon="settings"
              label="Einrichten"
              :to="{ name: 'admin-notifications' }"
            />
            <q-toggle dense
              v-else-if="device || notifications.desktopOwner || (notifications.pushConfigured && notifications.pushServerEnabled)"
              color="primary"
              :model-value="device ? Boolean(state?.pushEnabled) : notifications.pushSubscribed"
              :disable="device ? !state || saving || deviceFailed : !notifications.desktopOwner && pushToggleDisabled"
              aria-label="Push-Benachrichtigungen aktivieren"
              @update:model-value="setPushEnabled"
            />
          </q-item-section>
        </q-item>
        <section v-if="pendingRequests.length || approvals.loadFailed || questions.loadFailed" class="q-mb-md" aria-labelledby="notification-pending-title">
          <h3 id="notification-pending-title" class="text-subtitle2 q-mt-none q-mb-xs">Wartet auf dich</h3>
          <div v-if="approvals.loadFailed || questions.loadFailed" class="text-body2 app-muted" role="status">
            Offene Anfragen konnten nicht vollständig geladen werden.
            <q-btn flat dense no-caps color="primary" label="Erneut versuchen" @click="refresh" />
          </div>
          <q-list v-if="pendingRequests.length" bordered separator class="rounded-borders app-surface" aria-label="Offene Freigaben und Rückfragen">
            <q-item v-for="request in pendingRequests" :key="request.id" clickable @click="openTarget(request.target)">
              <q-item-section>
                <q-item-label caption>{{ request.kind }}</q-item-label>
                <q-item-label class="ellipsis-2-lines">{{ request.title }}</q-item-label>
              </q-item-section>
              <q-item-section side><q-icon name="chevron_right" /></q-item-section>
            </q-item>
          </q-list>
        </section>
        <div v-if="notifications.loading && !notifications.loaded">
          <div v-for="index in 3" :key="index" class="row items-center no-wrap q-gutter-md q-py-sm">
            <q-skeleton type="QAvatar" />
            <div class="col"><q-skeleton type="text" width="45%" /><q-skeleton type="text" width="80%" /></div>
          </div>
        </div>
        <div v-else-if="notifications.loadFailed && !notifications.loaded" class="text-body2 app-muted" role="status">
          Die Benachrichtigungen konnten nicht geladen werden.
          <q-btn flat dense no-caps color="primary" label="Erneut versuchen" @click="refresh" />
        </div>
        <AppStateMessage
          v-if="notifications.loaded && !notifications.visibleItems.length && !pendingRequests.length && !approvals.loadFailed && !questions.loadFailed"
          class="q-pa-xl"
          icon="notifications_none"
          title="Keine Benachrichtigungen"
          description="Neue Antworten, Hinweise, Freigaben und Rückfragen erscheinen hier."
        />
        <q-list v-if="notifications.visibleItems.length" bordered separator class="rounded-borders app-surface" aria-label="Benachrichtigungen">
            <q-item
              v-for="notification in notifications.visibleItems"
              :key="notification.id"
              :clickable="!notification.readAt || Boolean(notificationTargetRoute(notification.target))"
              :disable="Boolean(notifications.markingId || notifications.markingAll || notifications.deletingId)"
              :class="['relative-position', { 'app-surface-tonal': !notification.readAt }]"
              @click="openTarget(notification.target, notification)"
            >
              <q-item-section avatar>
                <q-avatar :color="notification.readAt ? 'grey-6' : 'primary'" text-color="white" icon="notifications" />
              </q-item-section>
              <q-item-section>
                <q-item-label :class="{ 'text-weight-bold': !notification.readAt }">
                  {{ notification.title }}<span v-if="!notification.readAt" class="app-sr-only">, ungelesen</span>
                </q-item-label>
                <q-item-label v-if="notification.body" caption class="notification-center__text">{{ notification.body }}</q-item-label>
                <q-item-label caption class="q-mt-xs">
                  <time :datetime="notification.createdAt" :title="formatAbsoluteDateTime(notification.createdAt)">
                    {{ formatRelativeDateTime(notification.createdAt, timestampNow) }}
                  </time>
                </q-item-label>
              </q-item-section>
              <q-item-section v-if="notificationTargetRoute(notification.target)" side><q-icon name="chevron_right" /></q-item-section>
              <q-item-section side>
                <q-btn flat round dense icon="delete_outline" aria-label="Benachrichtigung löschen" @click.stop="deleteNotification(notification)">
                  <q-tooltip>Löschen</q-tooltip>
                </q-btn>
              </q-item-section>
              <q-inner-loading :showing="notifications.markingId === notification.id" />
            </q-item>
        </q-list>
        <div v-if="notifications.nextCursor || notifications.loadMoreFailed" class="q-pt-md">
          <q-btn outline no-caps class="full-width" color="primary" :label="notifications.loadMoreFailed ? 'Erneut versuchen' : 'Weitere laden'" :loading="notifications.loadingMore" @click="loadMore" />
        </div>
      </div>
    </q-scroll-area>
  </section>
</template>

<script setup>
import { computed, inject, onBeforeUnmount, onMounted, ref } from 'vue'
import { useQuasar } from 'quasar'
import { isNavigationFailure, NavigationFailureType, useRouter } from 'vue-router'
import AppStateMessage from 'src/shared/ui/AppStateMessage.vue'
import { useApprovalStore } from 'stores/approvals'
import { useAuthStore } from 'stores/auth'
import { useControlCenterStore } from 'stores/control-center'
import { useInAppNotificationStore } from 'stores/in-app-notifications'
import { useQuestionStore } from 'stores/questions'
import { formatAbsoluteDateTime, formatRelativeDateTime } from 'src/utils/date-time'
import { notificationTargetRoute } from 'src/features/notifications/target'
import { device } from 'src/mobile/client'
import { useDeviceSettings } from 'src/mobile/useDeviceSettings'

defineOptions({ name: 'NotificationCenterApp' })

const router = useRouter()
const $q = useQuasar()
const auth = useAuthStore()
const controlCenter = useControlCenterStore()
const { restoreSplit } = inject('controlCenterLayout', {})
const notifications = useInAppNotificationStore()
const { state, failed: deviceFailed, saving, refresh: refreshDevice, change } = useDeviceSettings()
const approvals = useApprovalStore()
const questions = useQuestionStore()
// Request lifetimes are independent of their optional, dismissible notices.
const pendingRequests = computed(() => [
  ...approvals.pending.filter(item => item.sessionId || item.requestType === 'memory_change').map(item => ({
    id: item.id, kind: 'Freigabe', title: item.title,
    target: item.sessionId ? { type: 'session', sessionId: item.sessionId, approvalId: item.id } : { type: 'memoryApproval', approvalId: item.id }
  })),
  ...questions.pending.map(item => ({
    id: item.id, kind: 'Rückfrage', title: item.questions[0]?.question || 'Im Chat antworten',
    target: { type: 'session', sessionId: item.sessionId }
  }))
])
const refreshing = ref(false)
const timestampNow = ref(new Date())
const pushToggleDisabled = computed(() => (
  !notifications.pushSupported
  || !notifications.pushLoaded
  || notifications.pushLoadFailed
  || !notifications.pushServerEnabled
  || !notifications.pushPublicKey
  || !notifications.pushRegistrationReady
  || notifications.pushPermission === 'denied'
  || notifications.pushLoading
))
const pushStatus = computed(() => {
  if (notifications.desktopOwner) return notifications.pushSubscribed
    ? 'Die laufende Desktop-App zeigt Vorschauen an, sofern das Betriebssystem dies zulässt.'
    : 'Vorschauen in der Desktop-App sind ausgeschaltet.'
  if (device) {
    if (deviceFailed.value) return 'Die iOS-Einstellungen konnten nicht geladen werden.'
    if (!state.value) return 'Push-Einstellungen werden geladen.'
    if (state.value.permission === 'denied') return 'Mitteilungen sind in den iOS-Einstellungen blockiert.'
    return state.value.pushStatus || (state.value.pushRegistered ? 'Auf diesem Gerät registriert.' : 'Auf diesem Gerät nicht registriert.')
  }
  if (!notifications.pushSupported) return 'Dieser Browser unterstützt Push-Benachrichtigungen nicht.'
  if (notifications.pushLoadFailed) return 'Die Push-Einstellungen konnten nicht geladen werden.'
  if (!notifications.pushLoaded) return 'Push-Einstellungen werden geladen.'
  if (!notifications.pushConfigured) return auth.isAdmin
    ? 'Web Push muss für diese Instanz noch eingerichtet werden.'
    : 'Web Push wurde für diese Instanz noch nicht eingerichtet.'
  if (!notifications.pushServerEnabled) return 'Web Push ist für diese Instanz deaktiviert.'
  if (!notifications.pushRegistrationReady) return 'Der Push-Dienst wird vorbereitet.'
  if (notifications.pushPermission === 'denied') return 'Benachrichtigungen sind in den Browser-Einstellungen blockiert.'
  return notifications.pushSubscribed
    ? 'Push-Benachrichtigungen sind auf diesem Gerät aktiv.'
    : 'Push-Benachrichtigungen sind auf diesem Gerät deaktiviert.'
})
let timestampTimer = null

async function setPushEnabled(enabled) {
  if (notifications.desktopOwner) return notifications.setDesktopPush(enabled)
  if (device) return change(() => device.setPush({ enabled }))
  try {
    if (enabled) await notifications.enablePush()
    else await notifications.disablePush()
  } catch {
    // Axios errors are displayed centrally; browser permission state remains visible above.
  }
}

async function openNotificationSettings() {
  try {
    await device.openNotificationSettings()
  } catch {
    $q.notify({ type: 'negative', message: 'Die iOS-Einstellungen konnten nicht geöffnet werden.' })
  }
}

async function refresh() {
  if (refreshing.value) return
  refreshing.value = true
  timestampNow.value = new Date()
  await Promise.allSettled([
    notifications.fetchLatest({ suppressErrorToast: !notifications.loaded }),
    approvals.fetchPending({ suppressErrorToast: true }),
    questions.fetchPending({ suppressErrorToast: true })
  ])
  refreshing.value = false
}

async function openTarget(destination, notification = null) {
  if (notifications.markingId || notifications.markingAll || notifications.deletingId) return
  const target = notificationTargetRoute(destination)
  if (target) {
    const failure = await router.push(target)
    if (failure && !isNavigationFailure(failure, NavigationFailureType.duplicated)) return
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
}

async function deleteNotification(notification) {
  try {
    await notifications.remove(notification.id)
  } catch {
    // API errors are displayed centrally; the notification remains available.
  }
}

async function markAllRead() {
  try {
    await notifications.markAllRead()
  } catch {
    // The central API interceptor displays the error; existing state remains unchanged.
  }
}

async function loadMore() {
  try {
    await notifications.fetchMore()
  } catch {
    // The central API interceptor displays the error; existing items remain visible.
  }
}

onMounted(() => {
  void refresh()
  timestampTimer = window.setInterval(() => { timestampNow.value = new Date() }, 60_000)
})
onBeforeUnmount(() => {
  window.clearInterval(timestampTimer)
})
</script>
