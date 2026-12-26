/* eslint-env serviceworker */

import { parsePushPayload, pushTargetPath } from '../src/features/notifications/push'
import { claimNotificationSound } from '../src/features/notifications/sound-claim'
import {
  cleanupOutdatedCaches,
  getCacheKeyForURL,
  matchPrecache,
  precache
} from 'workbox-precaching'

precache(self.__WB_MANIFEST)
cleanupOutdatedCaches()

self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()))

self.addEventListener('message', (event) => {
  if (event.data?.type === 'MATOLOOP_BUILD') {
    event.ports[0]?.postMessage({
      revision: process.env.MATOLOOP_WEB_REVISION,
      version: process.env.MATOLOOP_WEB_VERSION
    })
  }
  if (event.data?.type === 'SKIP_WAITING') event.waitUntil(self.skipWaiting())
  // Old cached pages still ask the waiting worker before offering the update.
  if (event.data?.type === 'WINDOW_COUNT' && event.ports[0]) {
    event.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true })
      .then((clients) => event.ports[0].postMessage(clients.length)))
  }
})

self.addEventListener('fetch', (event) => {
  if (event.request.method !== 'GET') return
  const url = new URL(event.request.url)
  if (url.origin !== self.location.origin) return
  if (url.pathname === '/manifest.webmanifest') return

  if (event.request.mode === 'navigate') {
    if (url.pathname === '/api' || url.pathname.startsWith('/api/')
      || url.pathname === '/docs' || url.pathname.startsWith('/docs/')) return
    event.respondWith(matchPrecache('/index.html').then((response) => response || fetch(event.request)))
    return
  }

  if (getCacheKeyForURL(event.request.url)) {
    event.respondWith(matchPrecache(event.request).then((response) => response || fetch(event.request)))
  }
})

async function notifyClients() {
  const clients = await self.clients.matchAll({ type: 'window', includeUncontrolled: true })
  for (const client of clients) client.postMessage({ type: 'matoloop:push', version: 1 })
}

async function showPushNotification({ title, options }) {
  const id = options.data.notificationId
  if (id && !options.silent) {
    const claimed = await claimNotificationSound([id]).catch(() => true)
    if (!claimed) options = { ...options, silent: true }
  }
  return self.registration.showNotification(title, options)
}

self.addEventListener('push', (event) => {
  let payload = null
  try {
    payload = parsePushPayload(event.data?.json())
  } catch {
    return
  }
  if (!payload) return

  event.waitUntil(Promise.allSettled([
    showPushNotification(payload),
    notifyClients()
  ]))
})

async function openPush(target) {
  const clients = await self.clients.matchAll({ type: 'window' })
  const client = clients.find(item => item.frameType === 'top-level'
    && !/^\/(api|docs|print|outlook)(\/|$)/.test(new URL(item.url).pathname))
  if (client) {
    // Let the mounted shell run its navigation guards. Never reload a dirty tab
    // or send a late click to a page that did not answer before the fallback.
    const { port1, port2 } = new MessageChannel()
    let timer
    try {
      const ready = new Promise(resolve => {
        timer = setTimeout(() => resolve(false), 1000)
        port1.onmessage = event => resolve(event.data === 'ready')
      })
      client.postMessage({ type: 'matoloop:notificationclick', version: 1 }, [port2])
      if (await ready) {
        await client.focus()
        port1.postMessage(target)
        return
      }
    } catch {
      // The window may have disappeared between matchAll and focus.
    } finally {
      clearTimeout(timer)
      port1.close()
    }
  }
  // The shell marks the session read only when its live transcript is visible.
  await self.clients.openWindow(new URL(pushTargetPath(target), self.location.origin).href)
}

self.addEventListener('notificationclick', (event) => {
  event.notification.close()
  event.waitUntil(openPush(event.notification.data?.target || { type: 'actions' }))
})
