export const PWA_UPDATE_EVENT = 'matoloop:pwa-update'
export const PWA_UPDATE_SNOOZE_KEY = 'matoloop:pwa-update-snooze-until'
const PWA_CHANGELOG_KEY = 'matoloop:pwa-changelog'
const DESKTOP_CHANGELOG_KEY = 'matoloop:desktop-changelog'
const WEB_REVISION = process.env.MATOLOOP_WEB_REVISION || ''
const REVISION_PATTERN = /^[0-9a-f]{40}$/
export const currentBuild = { revision: WEB_REVISION, version: process.env.MATOLOOP_WEB_VERSION || '' }

const PWA_UPDATE_SNOOZE_MS = 60 * 60 * 1000
const PWA_ACTIVATION_TIMEOUT_MS = 15_000
let snoozedUntil = 0
let updating = false
let reloading = false
let changelogIntent = null
let webTarget = null
let checkWorker

function validBuild(build) {
  return typeof build?.revision === 'string' && REVISION_PATTERN.test(build.revision)
    && typeof build.version === 'string' && /^\d{4}-\d{2}-\d{2}-[0-9a-f]{8}$/.test(build.version)
    && build.version.endsWith(build.revision.slice(0, 8))
}

export function updateComponent() {
  if (import.meta.env.DEV || !validBuild(currentBuild)) return null
  return window.matoDesktop ? 'desktop' : 'web'
}

export function receiveUpdateTarget(data) {
  if (!updateComponent()) return
  let target
  try { target = JSON.parse(data) } catch { return }
  if (target !== null && !validBuild(target)) return
  if (window.matoDesktop) return window.matoDesktop.hintUpdate?.(target?.revision)
  if (target?.revision === WEB_REVISION) target = null
  if (target?.revision === webTarget?.revision) return
  webTarget = target
  if (checkWorker) checkWorker(target)
  else announcePwaUpdate()
}

// Without a controlling worker, a normal navigation can load the server's bundle.
export function browserUpdate() {
  return !checkWorker && !navigator.serviceWorker?.controller ? webTarget : null
}

export function workerRegistrationFailed() {
  checkWorker = null
  if (browserUpdate()) announcePwaUpdate()
}

// The waiting worker can differ from the current backend during a rolling update.
export async function waitingBuild(worker) {
  const { port1, port2 } = new MessageChannel()
  let timeout
  try {
    return await new Promise(resolve => {
      timeout = setTimeout(() => resolve(null), 1500)
      port1.onmessage = ({ data }) => resolve(REVISION_PATTERN.test(data?.revision) ? data : null)
      worker.postMessage({ type: 'MATOLOOP_BUILD' }, [port2])
    })
  } finally {
    clearTimeout(timeout)
    port1.close()
  }
}

export function updateComparison(build) {
  return REVISION_PATTERN.test(WEB_REVISION) && REVISION_PATTERN.test(build?.revision) && build.revision !== WEB_REVISION
    ? { base: WEB_REVISION, target: build.revision } : null
}

// Unlike the PWA, installing a desktop download closes the entire browser session.
export function rememberDesktopChangelog(userId, comparison) {
  try {
    if (!comparison) localStorage.removeItem(DESKTOP_CHANGELOG_KEY)
    else localStorage.setItem(DESKTOP_CHANGELOG_KEY, JSON.stringify({ ...comparison, userId, createdAt: Date.now() }))
  } catch { /* Optional, never block the download. */ }
}

export function consumeDesktopChangelog(userId) {
  try {
    const intent = JSON.parse(localStorage.getItem(DESKTOP_CHANGELOG_KEY))
    if (!intent) return null
    const age = Date.now() - intent.createdAt
    const valid = intent.userId === userId && age >= 0 && age < 7 * 86400000 &&
      REVISION_PATTERN.test(intent.base) && REVISION_PATTERN.test(intent.target)
    if (valid && intent.base === WEB_REVISION) return null
    localStorage.removeItem(DESKTOP_CHANGELOG_KEY)
    if (valid && intent.target === WEB_REVISION) return { base: intent.base, target: WEB_REVISION }
  } catch { /* Storage can be unavailable. */ }
  return null
}

export function consumePwaChangelog(userId) {
  try {
    const raw = sessionStorage.getItem(PWA_CHANGELOG_KEY)
    if (!raw) return null
    let intent
    try {
      intent = JSON.parse(raw)
    } catch {
      sessionStorage.removeItem(PWA_CHANGELOG_KEY)
      return null
    }
    const now = Date.now()
    const validIntent = intent && intent.userId === userId && REVISION_PATTERN.test(intent.base)
      && Number.isFinite(intent.createdAt) && now - intent.createdAt <= 10 * 60 * 1000
      && intent.createdAt <= now
    // A reload may still load the previous bundle. Consume only for a known, different revision.
    if (validIntent && (!REVISION_PATTERN.test(WEB_REVISION) || intent.base === WEB_REVISION)) return null
    sessionStorage.removeItem(PWA_CHANGELOG_KEY)
    return validIntent ? { base: intent.base, target: WEB_REVISION } : null
  } catch {
    // Changelog display is optional when tab storage is unavailable.
    return null
  }
}

export function announcePwaUpdate() {
  window.dispatchEvent(new Event(PWA_UPDATE_EVENT))
}

export function isPwaUpdateReload() {
  return reloading
}

export function pwaUpdateInProgress() {
  return updating || reloading
}

function rememberPwaChangelog(userId) {
  try {
    if (!userId) sessionStorage.removeItem(PWA_CHANGELOG_KEY)
    else sessionStorage.setItem(PWA_CHANGELOG_KEY, JSON.stringify({ base: WEB_REVISION, userId, createdAt: Date.now() }))
  } catch { /* Updating must still work without storage. */ }
}

export function observePwaUpdates(check) {
  const serviceWorker = navigator.serviceWorker
  if (!serviceWorker) return
  checkWorker = check
  let controller = serviceWorker.controller
  serviceWorker.addEventListener('controllerchange', () => {
    const next = serviceWorker.controller
    if (next && next !== controller && (controller || updating) && !reloading) {
      if (changelogIntent?.worker === next) rememberPwaChangelog(changelogIntent.userId)
      changelogIntent = null
      reloading = true
      window.location.reload()
    }
    controller = next
  })
}

export async function requestPwaUpdate({ showChanges = false, userId = null } = {}) {
  const serviceWorker = navigator.serviceWorker
  if (updating) return false
  if (browserUpdate()) {
    rememberPwaChangelog(showChanges && userId)
    window.location.reload()
    return true
  }
  const registration = await serviceWorker?.getRegistration?.()
  const waiting = registration?.waiting
  if (!waiting) return false

  updating = true
  changelogIntent = showChanges && userId && REVISION_PATTERN.test(WEB_REVISION)
    ? { worker: waiting, userId } : null
  rememberPwaChangelog() // Clear any earlier intent until takeover succeeds.
  try {
    await new Promise((resolve, reject) => {
      const finish = (error, keepIntent = false) => {
        window.clearTimeout(timer)
        serviceWorker.removeEventListener('controllerchange', onChange)
        waiting.removeEventListener('statechange', onStateChange)
        if (!keepIntent) changelogIntent = null
        if (error) reject(error)
        else resolve()
      }
      const onChange = () => {
        if (serviceWorker.controller === waiting) finish()
      }
      const onStateChange = () => {
        if (waiting.state === 'redundant') finish(new Error('Service worker was replaced.'))
      }
      const timer = window.setTimeout(() => finish(new Error('Service worker activation timed out.'), true), PWA_ACTIVATION_TIMEOUT_MS)
      serviceWorker.addEventListener('controllerchange', onChange)
      waiting.addEventListener('statechange', onStateChange)
      try {
        waiting.postMessage({ type: 'SKIP_WAITING' })
      } catch (error) {
        finish(error)
      }
    })
    return true
  } finally {
    updating = false
  }
}

export function snoozePwaUpdate() {
  snoozedUntil = Date.now() + PWA_UPDATE_SNOOZE_MS
  try {
    sessionStorage.setItem(PWA_UPDATE_SNOOZE_KEY, String(snoozedUntil))
  } catch {
    // The current tab still keeps its snooze when storage is unavailable.
  }
}

export function pwaUpdateSnoozeRemaining() {
  try {
    snoozedUntil = Math.max(snoozedUntil, Number(sessionStorage.getItem(PWA_UPDATE_SNOOZE_KEY)) || 0)
  } catch {
    // Use the in-memory deadline.
  }
  const remaining = snoozedUntil - Date.now()
  if (remaining > 0) return remaining
  snoozedUntil = 0
  try {
    sessionStorage.removeItem(PWA_UPDATE_SNOOZE_KEY)
  } catch {
    // Storage is optional for update prompts.
  }
  return 0
}
