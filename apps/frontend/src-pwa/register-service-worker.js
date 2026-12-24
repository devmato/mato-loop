import { register } from 'register-service-worker'
import { announcePwaUpdate, observePwaUpdates } from '../src/app/pwa-update'

const UPDATE_INTERVAL_MS = 60 * 60 * 1000
const MIN_CHECK_GAP_MS = 5 * 60 * 1000
let registration = null
let lastUpdateAt = -Infinity

function updateServiceWorker(force = false) {
  if (!registration || (!force && Date.now() - lastUpdateAt < MIN_CHECK_GAP_MS)) return
  lastUpdateAt = Date.now()
  // Keep the cooldown on failure too; an online event can still retry immediately.
  void registration.update().catch(() => {})
}

function useRegistration(value) {
  registration = value
  if (registration.waiting) announcePwaUpdate()
  updateServiceWorker()
  window.dispatchEvent(new Event('matoloop:service-worker-ready'))
}

observePwaUpdates()

register(process.env.SERVICE_WORKER_FILE, {
  registrationOptions: { scope: '/', updateViaCache: 'none' },
  ready: useRegistration,
  registered: useRegistration,
  updated(value) {
    registration = value
    if (registration.waiting) announcePwaUpdate()
  },
  error(error) {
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
