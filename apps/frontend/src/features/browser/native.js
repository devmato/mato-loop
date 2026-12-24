// Electron paints above the DOM. Quasar puts popups in body-level portals;
// the narrow Control Center can itself be inside one of those dialogs.
function covered(host) {
  return Array.from(document.querySelectorAll('body > [id^="q-portal--"], #q-loading, #q-notify .q-notification'))
    .some(node => !node.contains(host))
}

export function attachNativeBrowser(host, { nativeView, tabId, inputEpoch }, ready) {
  const desktop = window.matoDesktop
  let request, timer

  async function hide() {
    clearTimeout(timer)
    if (!request) return
    request = null
    try { await desktop.hideBrowser(nativeView) } catch { /* The desktop may already be closing. */ }
  }

  async function show(bounds, retry = true) {
    let shown = false
    try { shown = await desktop.showBrowser(bounds) } catch { /* Keep the stream. */ }
    if (request !== bounds) return
    if (shown) ready(nativeView)
    // macOS may still be restoring the window when the first bounds arrive.
    else if (retry) timer = setTimeout(() => show(bounds, false), 250)
  }

  function sync() {
    if (!host.isConnected || document.hidden || covered(host)) return hide()
    const rect = host.getBoundingClientRect()
    const x = Math.round(rect.left), y = Math.round(rect.top)
    const width = Math.round(rect.width), height = Math.round(rect.height)
    if (width <= 0 || height <= 0) return hide()
    if (request?.x === x && request.y === y && request.width === width && request.height === height) return
    const resizing = Boolean(request)
    request = { nativeView, tabId, inputEpoch, x, y, width, height }
    // Coalesce splitter drags instead of crossing the IPC boundary every frame.
    clearTimeout(timer)
    if (resizing) timer = setTimeout(() => show(request), 80)
    else void show(request)
  }

  function moved(event) {
    if (event.target.contains(host)) sync()
  }

  const observer = new MutationObserver(sync)
  observer.observe(document.body, { childList: true })
  const notify = document.getElementById('q-notify')
  if (notify) observer.observe(notify, { childList: true, subtree: true })
  document.addEventListener('scroll', moved, true)
  document.addEventListener('transitionend', moved, true)
  sync()
  return {
    host, nativeView, tabId, inputEpoch, sync,
    detach() {
      observer.disconnect()
      document.removeEventListener('scroll', moved, true)
      document.removeEventListener('transitionend', moved, true)
      hide()
    }
  }
}
