import { sessionLoadReporter } from 'src/utils/performance-diagnostics'

const SLOW_MS = 5000
const TIMEOUT_MS = 10000

// Only real progress (another page or the handoff to layout) starts a new
// wait. Streaming updates, re-renders and diagnostic uploads never extend it.
export function watchSessionProgress(id, phase, expire) {
  const report = sessionLoadReporter(id, phase)
  let expired = false
  const slow = report && setTimeout(() => report('slow'), SLOW_MS)
  const deadline = setTimeout(() => {
    expired = true
    report?.('timeout')
    expire()
  }, TIMEOUT_MS)
  return outcome => {
    clearTimeout(slow)
    clearTimeout(deadline)
    if (!expired) report?.(outcome)
  }
}

// Release the store's pending request even if the transport ignores abort.
export async function waitForPage(request, signal) {
  if (!signal) return request
  let cancel
  const interrupted = new Promise((_, reject) => {
    cancel = () => reject(signal.reason)
    if (signal.aborted) cancel()
    else signal.addEventListener('abort', cancel, { once: true })
  })
  try {
    return await Promise.race([request, interrupted])
  } finally {
    signal.removeEventListener('abort', cancel)
  }
}

export async function awaitSessionPage(id, phase, controller, fetchPage) {
  const { signal } = controller
  const finish = watchSessionProgress(id, phase, () => controller.abort(new DOMException('Session load timed out', 'TimeoutError')))
  let outcome = 'recovered'
  try {
    return await waitForPage(fetchPage(), signal)
  } catch (error) {
    outcome = signal.aborted ? 'cancelled' : 'failed'
    throw signal.reason || error
  } finally {
    finish(outcome)
  }
}
