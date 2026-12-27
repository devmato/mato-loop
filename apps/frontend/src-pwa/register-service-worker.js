import { register } from 'register-service-worker'
import { announcePwaUpdate, observePwaUpdates, pwaUpdateInProgress, waitingBuild, workerRegistrationFailed } from '../src/app/pwa-update'

const UPDATE_INTERVAL_MS = 60 * 60 * 1000
const MIN_CHECK_GAP_MS = 5 * 60 * 1000
let registration = null
let lastUpdateAt = -Infinity
let checking = false
let retryTimer

async function updateServiceWorker(force = false) {
  if (!registration || checking || registration.installing || pwaUpdateInProgress()) return
  if (!force && Date.now() - lastUpdateAt < MIN_CHECK_GAP_MS) return
  lastUpdateAt = Date.now()
  checking = true
  try { await registration.update() } catch {
    // Keep the cooldown on failure; online and new targets can retry immediately.
  } finally { checking = false }
}

function useRegistration(value) {
  registration = value
  if (registration.waiting) announcePwaUpdate()
  updateServiceWorker()
  window.dispatchEvent(new Event('matoloop:service-worker-ready'))
}

observePwaUpdates(target => {
  window.clearTimeout(retryTimer)
  if (!target) return
  updateServiceWorker(true)
  // The backend can restart before the new worker is served.
  retryTimer = window.setTimeout(async () => {
    const worker = registration?.waiting
    const build = worker && await waitingBuild(worker).catch(() => null)
    if (build?.revision !== target.revision) updateServiceWorker(true)
  }, 30_000)
})

register(process.env.SERVICE_WORKER_FILE, {
  registrationOptions: { scope: '/', updateViaCache: 'none' },
  ready: useRegistration,
  registered: useRegistration,
  updated(value) {
    registration = value
    if (registration.waiting) announcePwaUpdate()
  },
  error(error) {
    workerRegistrationFailed()
    console.error('Service worker registration failed.', error)
  }
})

function checkWhenVisible() {
  if (document.visibilityState === 'visible') updateServiceWorker()
}

document.addEventListener('visibilitychange', checkWhenVisible)
window.addEventListener('focus', checkWhenVisible)
window.addEventListener('matoloop:backend-reconnected', () => updateServiceWorker())
window.addEventListener('online', () => updateServiceWorker(true))
window.setInterval(checkWhenVisible, UPDATE_INTERVAL_MS)
