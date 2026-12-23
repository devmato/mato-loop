export function createScreenWakeLock() {
  let wakeLock = null
  let closed = false
  let pending = false

  function releaseLock(lock) {
    void lock.release().catch(() => console.warn('Screen wake lock could not be released.'))
  }

  return {
    async request() {
      if (closed || pending || (wakeLock && !wakeLock.released) || !globalThis.navigator?.wakeLock?.request) return
      pending = true
      try {
        const lock = await navigator.wakeLock.request('screen')
        if (closed) { releaseLock(lock); return }
        wakeLock = lock
        lock.addEventListener('release', () => { if (wakeLock === lock) wakeLock = null }, { once: true })
      } catch {
        // A denied wake lock must not interrupt recording or voice chat.
      } finally { pending = false }
    },
    release() {
      closed = true
      if (wakeLock) { releaseLock(wakeLock); wakeLock = null }
    }
  }
}
