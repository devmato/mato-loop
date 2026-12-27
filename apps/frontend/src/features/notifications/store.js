import { defineStore } from 'pinia'
import { api } from 'src/boot/axios'
import { queueRefresh } from 'src/utils/queued-refresh'
import { notifyError, withRemovalNotice } from 'src/utils/notifications'
import { randomUuid } from 'src/utils/random-id'
import { applicationServerKey } from 'src/features/notifications/push'
import { device } from 'src/mobile/client'
import { desktopBridge } from './desktop'
import {
  playNewNotificationSound,
  readNotificationSoundSetting,
  saveNotificationSoundSetting,
  unlockNotificationSound
} from './sound'

const PAGE_SIZE = 20
const DEVICE_ID_KEY = 'matoLoopPushDeviceId'
const DESKTOP_PUSH_KEY = 'matoLoopDesktopPush:'
const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i
let activeServiceWorkerRegistration = null

// Keep server counts in mutation order, including clicks from outside the inbox.
const mutations = new WeakMap()
function serialized(mutate) {
  return function (...args) {
    const state = this.$state
    const previous = mutations.get(state)
    const run = () => mutate.apply(this, args)
    const request = (previous ? previous.catch(() => {}).then(run) : run()).finally(() => {
      if (mutations.get(state) === request) mutations.delete(state)
    })
    mutations.set(state, request)
    return request
  }
}

function pushSupported() {
  return !device && !desktopBridge() && typeof window !== 'undefined'
    && window.isSecureContext !== false
    && Boolean(window.navigator?.serviceWorker && window.PushManager && window.Notification)
}

function fractionalSeconds(timestamp) {
  return (timestamp?.match(/\.(\d+)/)?.[1] || '').padEnd(6, '0')
}

function newUnreadIds(previous, items) {
  if (!previous) return []
  return items.filter((item) => {
    if (item.readAt || previous.ids.has(item.id)) return false
    if (!previous.boundary) return true
    // The previous page was full: exclude older entries that may have moved up after deletions.
    const delta = Date.parse(item.createdAt) - Date.parse(previous.boundary.createdAt)
    if (delta !== 0) return delta > 0
    // PostgreSQL keeps microseconds; only use the ID when the full timestamps tie.
    const fraction = fractionalSeconds(item.createdAt)
    const boundaryFraction = fractionalSeconds(previous.boundary.createdAt)
    return fraction > boundaryFraction || (fraction === boundaryFraction && item.id > previous.boundary.id)
  }).map((item) => item.id)
}

function deviceId(create = false) {
  if (typeof window === 'undefined') return null
  try {
    const stored = window.localStorage.getItem(DEVICE_ID_KEY)
    if (UUID_PATTERN.test(stored || '')) return stored
    if (!create) return null
    const id = randomUuid(window.crypto)
    window.localStorage.setItem(DEVICE_ID_KEY, id)
    return id
  } catch (error) {
    if (create) throw error
    return null
  }
}

async function serviceWorkerRegistration() {
  if (!pushSupported()) return null
  const registration = await window.navigator.serviceWorker.getRegistration('/')
  activeServiceWorkerRegistration = registration?.active ? registration : null
  return registration
}

export const useInAppNotificationStore = defineStore('in-app-notifications', {
  state: () => ({
    items: [],
    previewIds: new Set(),
    nextCursor: null,
    unreadCount: 0,
    loading: false,
    loaded: false,
    loadFailed: false,
    loadingMore: false,
    loadMoreFailed: false,
    markingId: null,
    markingAll: false,
    deletingId: null,
    soundEnabled: readNotificationSoundSetting(),
    latestSoundPage: null,
    desktopOwner: null,
    pushSupported: pushSupported(),
    pushLoaded: false,
    pushLoadFailed: false,
    pushConfigured: false,
    pushServerEnabled: false,
    pushPublicKey: null,
    pushRegistrationReady: false,
    pushSubscribed: false,
    pushPermission: pushSupported() ? window.Notification.permission : 'unsupported',
    pushLoading: false,
    revision: 0
  }),
  getters: {
    desktopPushOwner: ({ desktopOwner, pushSubscribed }) => pushSubscribed ? desktopOwner : null,
    visibleItems: ({ items, deletingId }) => deletingId ? items.filter(({ id }) => id !== deletingId) : items
  },
  actions: {
    setDesktopOwner(owner) {
      const bridge = desktopBridge()
      if (!bridge) return
      bridge.setAuthenticated(Boolean(owner))
      if (owner === this.desktopOwner) return
      this.desktopOwner = owner
      this.pushSubscribed = false
      if (owner) {
        try {
          this.pushSubscribed = window.localStorage.getItem(DESKTOP_PUSH_KEY + owner) === 'true'
        } catch {
          // A desktop preview requires an explicit opt-in.
        }
      }
    },
    setDesktopPush(enabled) {
      if (!this.desktopOwner) return
      try {
        window.localStorage.setItem(DESKTOP_PUSH_KEY + this.desktopOwner, String(enabled))
      } catch {
        notifyError({}, 'Die Einstellung konnte nicht gespeichert werden.')
        return
      }
      this.pushSubscribed = enabled
    },
    setSoundEnabled(enabled) {
      this.soundEnabled = enabled
      saveNotificationSoundSetting(enabled)
      if (enabled) void unlockNotificationSound({ preview: true, enabled: () => this.soundEnabled })
    },
    async markPresent(presence = null, leaving = false) {
      await api.put('/notifications/presence', presence, {
        suppressErrorToast: true,
        ...(leaving && !device ? { adapter: 'fetch', fetchOptions: { keepalive: true } } : {})
      })
    },
    async fetchLatest(config = {}) {
      return queueRefresh(this, config, async (revision) => {
        this.loading = true
        this.loadFailed = false
        try {
          const previewId = [...this.previewIds].slice(0, 100)
          const { data } = await api.get('/notifications', {
            timeout: 30_000,
            ...config,
            params: { ...config.params, pageSize: PAGE_SIZE, ...(previewId.length && { previewId }) },
            ...(previewId.length && { paramsSerializer: { indexes: null } })
          })
          if (revision !== this.revision) return
          for (const id of data.inactivePreviews || []) this.previewIds.delete(id)
          this.items = Array.isArray(data.items) ? data.items : []
          this.nextCursor = data.nextCursor || null
          this.unreadCount = Number(data.unreadCount) || 0
          this.loaded = true
          const previous = this.latestSoundPage
          this.latestSoundPage = {
            ids: new Set(this.items.map((item) => item.id)),
            boundary: this.nextCursor ? this.items.at(-1) : null
          }
          if (this.soundEnabled && (!this.desktopPushOwner || document.hasFocus())) {
            void playNewNotificationSound(newUnreadIds(previous, this.items), () => this.soundEnabled,
              () => !this.pushSubscribed || document.hasFocus())
          }
        } catch (error) {
          if (revision === this.revision) this.loadFailed = true
          throw error
        } finally {
          if (revision === this.revision) this.loading = false
        }
      })
    },
    async fetchMore(config = {}) {
      if (!this.nextCursor || this.loadingMore) return
      const cursor = this.nextCursor
      const revision = this.revision
      this.loadingMore = true
      this.loadMoreFailed = false
      try {
        const { data } = await api.get('/notifications', {
          ...config,
          params: { ...config.params, pageSize: PAGE_SIZE, cursor }
        })
        if (revision !== this.revision || cursor !== this.nextCursor) return
        const knownIds = new Set(this.items.map((item) => item.id))
        this.items.push(...(Array.isArray(data.items)
          ? data.items.filter((item) => !knownIds.has(item.id))
          : []))
        this.nextCursor = data.nextCursor || null
        this.unreadCount = Number(data.unreadCount) || 0
      } catch (error) {
        this.loadMoreFailed = true
        throw error
      } finally {
        this.loadingMore = false
      }
    },
    resolveRequest(kind, id) {
      const key = kind === 'approval.requested' ? 'approvalId' : 'questionId'
      const index = this.items.findIndex(item => item.kind === kind && item.target?.[key] === id)
      if (index !== -1) {
        const [item] = this.items.splice(index, 1)
        if (!item.readAt) this.unreadCount = Math.max(0, this.unreadCount - 1)
      }
      // Supersede snapshots started before the decision, including paginated requests.
      if (this.loading || this.loadingMore || (index === -1 && this.nextCursor)) {
        void this.fetchLatest({ suppressErrorToast: true }).catch(() => {})
      }
    },
    markRead: serialized(async function (id) {
      const current = this.items.find((item) => item.id === id)
      if (current?.readAt && !['session.response', 'approval.requested', 'question.requested'].includes(current.kind)) return current
      this.markingId = id
      try {
        const { data } = await api.post(`/notifications/${id}/read`)
        this.previewIds.delete(id)
        this.revision += 1
        this.loading = false
        const index = this.items.findIndex((item) => item.id === id)
        if (index !== -1) {
          if (data.notification) this.items[index] = data.notification
          else this.items.splice(index, 1)
        }
        this.unreadCount = Number(data.unreadCount) || 0
        return data.notification
      } finally {
        this.markingId = null
      }
    }),
    markAllRead: serialized(async function () {
      if (!this.unreadCount) return
      const previews = [...this.previewIds]
      this.markingAll = true
      try {
        const { data } = await api.post('/notifications/read-all')
        for (const id of previews) this.previewIds.delete(id)
        this.unreadCount = Number(data.unreadCount) || 0
        await this.fetchLatest()
      } finally {
        this.markingAll = false
      }
    }),
    remove: serialized(async function (id) {
      this.deletingId = id
      try {
        const { data } = await withRemovalNotice(() => api.delete(`/notifications/${id}`), {
          pending: 'Benachrichtigung wird entfernt …'
        })
        this.revision += 1
        this.loading = false
        this.items = this.items.filter((item) => item.id !== id)
        this.previewIds.delete(id)
        this.unreadCount = Number(data.unreadCount) || 0
      } finally {
        this.deletingId = null
      }
    }),
    async reconcilePush(config = {}) {
      if (device || desktopBridge() || this.pushLoading) return
      this.pushLoading = true
      this.pushLoadFailed = false
      try {
        const { data } = await api.get('/notifications/push/config', config)
        this.pushConfigured = Boolean(data.configured)
        this.pushServerEnabled = Boolean(data.enabled)
        this.pushPublicKey = typeof data.publicKey === 'string' ? data.publicKey : null
        if (!this.pushSupported) return
        this.pushPermission = window.Notification.permission
        const registration = await serviceWorkerRegistration()
        this.pushRegistrationReady = Boolean(activeServiceWorkerRegistration)
        if (!registration?.active) {
          void window.navigator.serviceWorker.ready.then((readyRegistration) => {
            activeServiceWorkerRegistration = readyRegistration
            this.pushRegistrationReady = true
          }).catch(() => {})
        }
        const subscription = await registration?.pushManager.getSubscription()
        this.pushSubscribed = Boolean(subscription)
        if (!subscription) return
        if (!this.pushServerEnabled) return
        if (this.pushPermission !== 'granted') {
          await subscription.unsubscribe()
          this.pushSubscribed = false
          return
        }
        await api.put(
          `/notifications/push/subscriptions/${deviceId(true)}`,
          subscription.toJSON(),
          config
        )
      } catch (error) {
        this.pushLoadFailed = true
        throw error
      } finally {
        this.pushLoaded = true
        this.pushLoading = false
      }
    },
    async enablePush() {
      if (
        !this.pushSupported
        || !this.pushServerEnabled
        || !this.pushPublicKey
        || !this.pushRegistrationReady
        || !activeServiceWorkerRegistration
        || this.pushLoading
      ) return
      this.pushLoading = true
      const created = !this.pushSubscribed
      try {
        const subscriptionRequest = activeServiceWorkerRegistration.pushManager.subscribe({
          userVisibleOnly: true,
          applicationServerKey: applicationServerKey(this.pushPublicKey)
        })
        const subscription = await subscriptionRequest
        try {
          await api.put(
            `/notifications/push/subscriptions/${deviceId(true)}`,
            subscription.toJSON()
          )
        } catch (error) {
          if (created) await subscription.unsubscribe()
          throw error
        }
        this.pushSubscribed = true
      } catch (error) {
        if (!error?.config) {
          notifyError({}, 'Push-Benachrichtigungen konnten in diesem Browser nicht aktiviert werden.')
        }
        throw error
      } finally {
        this.pushPermission = window.Notification.permission
        this.pushLoading = false
      }
    },
    async disablePush() {
      if (!this.pushSupported || this.pushLoading) return
      this.pushLoading = true
      try {
        const id = deviceId()
        if (id) await api.delete(`/notifications/push/subscriptions/${id}`)
        await this.unsubscribePushLocally()
      } finally {
        this.pushLoading = false
      }
    },
    async unsubscribePushLocally() {
      if (!this.pushSupported) return
      try {
        const registration = await serviceWorkerRegistration()
        const subscription = await registration?.pushManager.getSubscription()
        if (subscription) await subscription.unsubscribe()
      } catch {
        // Browser cleanup is best-effort when the session is already invalid.
      }
      this.pushSubscribed = false
    },
    async removePushForLogout() {
      if (device || desktopBridge()) return
      const id = deviceId()
      if (id) {
        try {
          await api.delete(`/notifications/push/subscriptions/${id}`, { suppressErrorToast: true })
        } catch {
          // The authenticated server cleanup is best-effort; local cleanup still follows.
        }
      }
      await this.unsubscribePushLocally()
    }
  }
})
