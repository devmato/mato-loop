import { randomUuid } from './random-id'

const UUID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i
const isUuid = value => typeof value === 'string' && UUID.test(value)
const SESSION_REQUEST = /^\/sessions\/([^/]+)(?:\/messages(?:\/([^/]+)(\/window)?)?)?$/
const WEB_REVISION = process.env.MATOLOOP_WEB_REVISION || ''
const BATCH_SIZE = 20
const QUEUE_LIMIT = 40
const FLUSH_INTERVAL = 10000
const OPEN_DEADLINE = 30000
const SAMPLE_INTERVAL = 1000

let owner, transport, onDenied, listeners
let recording
let visibleSince = 0
let timer, open
const homeClicks = new WeakMap()
const queue = []
const sampledAt = new Map()
const requestTimings = new WeakMap()
const now = () => performance.now()

function stop() {
  recording?.abort()
  recording = null
  clearTimeout(timer)
  timer = null
  queue.length = 0
  open = null
  sampledAt.clear()
}

function syncVisibility() {
  if (document.visibilityState !== 'visible') return stop()
  if (!owner || recording) return
  recording = new AbortController()
  visibleSince = now()
  const types = globalThis.PerformanceObserver?.supportedEntryTypes
  if (!types) return
  const { signal } = recording
  const observer = new PerformanceObserver(list => {
    if (signal.aborted || document.visibilityState !== 'visible') return
    for (const entry of list.getEntries()) {
      if (queue.length >= QUEUE_LIMIT) break
      if (entry.startTime < visibleSince) continue
      if (entry.entryType === 'longtask') {
        if (sample('longTask', entry.startTime)) enqueue('longTask', entry.duration, entry.startTime + entry.duration)
      } else observeInteraction(entry)
    }
  })
  signal.addEventListener('abort', () => observer.disconnect(), { once: true })
  try {
    if (types.includes('longtask')) observer.observe({ type: 'longtask' })
    if (types.includes('event')) observer.observe({ type: 'event', durationThreshold: 40 })
  } catch { /* Native timing is optional. */ }
}

function observeInteraction(entry) {
  // Use native click-to-presentation timing, not async app readiness or typing data.
  if (entry.name !== 'click' || !entry.interactionId || !entry.target?.closest) return
  const variant = entry.target.closest('.chat-composer') ? 'composer'
    : entry.target.closest('#control-center-panel, [aria-controls="control-center-panel"]') ? 'controlCenter' : null
  if (variant && sample(variant, entry.startTime)) {
    enqueue('interaction', entry.duration, entry.startTime + entry.duration, { variant })
  }
}

// The auth store passes an owner only for an authenticated admin with active debug access.
export function configurePerformanceDiagnostics(userId, send, denied) {
  if (typeof document === 'undefined' || typeof window === 'undefined') return
  transport = userId ? send : null
  onDenied = userId ? denied : null
  if (owner === userId) return
  stop()
  listeners?.abort()
  owner = userId
  if (!owner) return
  listeners = new AbortController()
  const { signal } = listeners
  document.addEventListener('visibilitychange', syncVisibility, { signal })
  window.addEventListener('pagehide', stop, { signal })
  window.addEventListener('pageshow', syncVisibility, { signal })
  syncVisibility()
}

function sample(kind, startedAt) {
  if (queue.length >= QUEUE_LIMIT || startedAt - (sampledAt.get(kind) ?? -Infinity) < SAMPLE_INTERVAL) return false
  sampledAt.set(kind, startedAt)
  return true
}

function enqueue(kind, duration, endedAt, { sessionId, actionId, correlationId, variant, requestCount, phase, outcome } = {}) {
  const urgent = kind === 'sessionLoad' && ['slow', 'timeout', 'failed'].includes(outcome)
  if (!recording || document.visibilityState !== 'visible' || (!urgent && queue.length >= QUEUE_LIMIT)
    || !Number.isFinite(duration) || duration < 0 || duration > OPEN_DEADLINE) return
  const event = { kind, durationMs: Math.round(duration) }
  if (isUuid(sessionId)) event.sessionId = sessionId
  if (isUuid(actionId)) event.actionId = actionId
  if (isUuid(correlationId)) event.correlationId = correlationId
  if (variant) event.variant = variant
  if (requestCount !== undefined) event.requestCount = requestCount
  if (kind === 'sessionLoad') Object.assign(event, { phase, outcome })
  if (/^[0-9a-f]{40}$/.test(WEB_REVISION)) event.frontVersion = WEB_REVISION
  if (urgent) {
    // Send before a reload can discard the batch. Never overlap uploads.
    if (queue.length >= QUEUE_LIMIT) queue.pop()
    queue.unshift({ event, endedAt })
    if (timer !== 'sending') {
      clearTimeout(timer)
      timer = setTimeout(flush, 0)
    }
  } else {
    queue.push({ event, endedAt })
    if (timer == null) timer = setTimeout(flush, FLUSH_INTERVAL)
  }
}

async function flush() {
  if (!recording || document.visibilityState !== 'visible') return stop()
  timer = 'sending'
  const { signal } = recording
  const sentAt = now()
  const events = queue.splice(0, BATCH_SIZE)
    .filter(({ endedAt }) => sentAt - endedAt <= OPEN_DEADLINE)
    .map(({ event, endedAt }) => ({ ...event, ageMs: Math.max(0, Math.round(sentAt - endedAt)) }))
  try {
    if (events.length) await transport(events, signal)
  } catch (error) {
    // Drop every failed batch; loss of authorization also clears pending samples.
    if (!signal.aborted && [401, 403].includes(error?.response?.status)) {
      const denied = onDenied
      configurePerformanceDiagnostics(null)
      denied?.()
    }
  }
  // Keep the timer reserved during upload; a stopped recording cannot reschedule it.
  if (!signal.aborted) timer = queue.length ? setTimeout(flush, queue[0].event.phase ? 0 : FLUSH_INTERVAL) : null
}

function actionId() {
  try { return randomUuid() } catch { return undefined }
}

export function noteHomeClick(router) {
  if (!recording) return
  const startedAt = now()
  const signal = recording.signal
  // A rejected route change must not count towards a later visit.
  const off = router.afterEach((to, from, failure) => {
    off()
    if (!failure && !signal.aborted && to.name === 'chat' && !to.query.session) homeClicks.set(to, startedAt)
  })
}

export function startOpen({ sessionId, deepLink, warm, homeRoute }) {
  open = null
  if (!recording || document.visibilityState !== 'visible') return
  if (!homeRoute && !isUuid(sessionId)) return
  open = { sessionId, deepLink, warm, startedAt: now(), actionId: actionId(), requestCount: 0 }
  if (homeRoute) {
    const click = homeClicks.get(homeRoute)
    homeClicks.delete(homeRoute)
    if (click >= visibleSince) {
      open.startedAt = click
      open.variant = warm ? 'warm' : 'cold'
    } else open.variant = warm ? 'mountWarm' : 'mountCold'
  }
  return open
}

export function cancelOpen(action) {
  if (open === action) open = null
}

export function noteSessionTranscriptAvailable(sessionId) {
  if (open && open.sessionId === sessionId && !open.firstViewStarted) open.warm = true
}

export function sessionLoadReporter(sessionId, phase) {
  if (!recording || !sessionId || open?.sessionId !== sessionId) return
  const action = open
  const { signal } = recording
  const startedAt = now()
  let slow = false
  return outcome => {
    if (signal.aborted || (outcome === 'recovered' && !slow)) return
    const endedAt = now()
    const variant = action.deepLink ? 'deepLink' : action.warm ? 'warm' : 'cold'
    enqueue('sessionLoad', endedAt - startedAt, endedAt, { ...action, variant, phase, outcome })
    slow = outcome === 'slow'
  }
}

export function positionedSessionCandidate(sessionId, deepLink) {
  return open && open.sessionId === sessionId && open.deepLink === deepLink && !open.completed
    && now() - open.startedAt <= OPEN_DEADLINE ? open : null
}

export function reportOpen(action) {
  if (!open || open !== action || open.completed) return
  open.completed = true
  if (open.sessionId) open.variant = open.deepLink ? 'deepLink' : open.warm ? 'warm' : open.firstViewStarted ? 'cold' : 'other'
  const endedAt = now()
  enqueue(open.sessionId ? 'sessionOpen' : 'homeOpen', endedAt - open.startedAt, endedAt, open)
}

function requestVariant(config) {
  if (!open.sessionId) {
    if (!open.requestCount && config.method === 'post' && config.url === '/sessions/home') return 'home'
    return
  }
  if (config.method !== 'get') return
  const matched = SESSION_REQUEST.exec(config.url)
  if (!matched || matched[1] !== open.sessionId || matched[2] && !isUuid(matched[2])) return
  if (matched[0] === `/sessions/${open.sessionId}`) {
    if (config.params?.viewMetadata === true) return 'metadata'
    return config.params?.firstView === true ? 'firstView' : 'detail'
  }
  if (matched[2]) return matched[3] ? 'window' : 'detail'
  return config.params?.newer === true ? 'newer' : 'older'
}

export function startDiagnosticsRequest(config) {
  if (!open || config.baseURL !== '/api') return config
  const variant = requestVariant(config)
  if (!variant || (open.completed && variant !== 'metadata' && variant !== 'firstView')) return config
  const startedAt = now()
  if (startedAt - open.startedAt > OPEN_DEADLINE) return config
  if (variant === 'firstView') {
    open.firstViewStarted = true
    if (open.actionId) {
      config.headers ??= {}
      config.headers['X-Session-Open-Id'] = open.actionId
    }
  }
  if (!open.completed) open.requestCount = Math.min(100, open.requestCount + 1)
  requestTimings.set(config, { action: open, signal: recording.signal, startedAt, variant })
  return config
}

export function finishDiagnosticsRequest({ config, headers }) {
  const timing = requestTimings.get(config)
  if (!timing) return
  requestTimings.delete(config)
  if (timing.signal.aborted) return
  const correlationId = headers?.['x-request-id']
  const { action, startedAt, variant } = timing
  if ((variant === 'firstView' || variant === 'home') && isUuid(correlationId)) action.correlationId ??= correlationId
  const endedAt = now()
  // Axios wall time includes browser scheduling, response handling and JSON decoding.
  enqueue('request', endedAt - startedAt, endedAt, {
    sessionId: action.sessionId, actionId: action.actionId, correlationId, variant
  })
}

export function startRenderTiming(kind) {
  if (!recording) return null
  const startedAt = now()
  return sample(kind, startedAt) ? startedAt : null
}

export function finishRenderTiming(kind, startedAt, sessionId) {
  if (startedAt == null || !recording || startedAt < visibleSince) return
  const endedAt = now()
  const actionId = sessionId && open?.sessionId === sessionId && !open.completed ? open.actionId : undefined
  enqueue(kind, endedAt - startedAt, endedAt, { sessionId, actionId })
}
