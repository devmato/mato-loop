const CLOSE_BUTTON = '.q-notification__actions > button[data-toast-dismiss]:enabled'
const SWIPE_DISTANCE = 56

export function enableToastSwipe(host) {
  const listeners = new AbortController()
  const options = { passive: true, signal: listeners.signal }
  let start

  host.addEventListener('pointerdown', (event) => {
    if (event.pointerType !== 'touch') return
    start = undefined
    const target = event.target
    if (!event.isPrimary || target.closest('button, a')) return
    const close = target.closest('.q-notification')?.querySelector(CLOSE_BUTTON)
    if (close) start = { id: event.pointerId, x: event.clientX, y: event.clientY, close }
  }, options)

  host.addEventListener('pointermove', (event) => {
    if (start?.id !== event.pointerId) return
    const dx = Math.abs(event.clientX - start.x)
    const dy = Math.abs(event.clientY - start.y)
    if (dy > 10 && dy >= dx) start = undefined
  }, options)

  host.addEventListener('pointerup', (event) => {
    if (start?.id !== event.pointerId) return
    const { x, y, close } = start
    start = undefined
    const dx = Math.abs(event.clientX - x)
    const dy = Math.abs(event.clientY - y)
    if (dx >= SWIPE_DISTANCE && dx >= dy * 1.5 && host.contains(close)) close.click()
  }, options)

  host.addEventListener('pointercancel', (event) => {
    if (start?.id === event.pointerId) start = undefined
  }, options)

  return () => listeners.abort()
}
