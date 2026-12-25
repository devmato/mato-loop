import { registerPlugin } from '@capacitor/core'
import { shallowRef } from 'vue'
import { openNativeNotification } from 'src/features/notifications/native-navigation'

export const mobile = globalThis.location?.protocol === 'capacitor:' && globalThis.location.host === 'localhost'
export const device = mobile ? registerPlugin('MatoDevice') : null
export const serverOrigin = () => mobile ? window.matoLoopOrigin : window.location.origin
export const voiceShortcut = shallowRef(null)

export async function connectMobileRouter(router) {
  await router.isReady()
  let generation = 0
  function cancelVoice() {
    generation++
    voiceShortcut.value = null
  }
  document.addEventListener('visibilitychange', () => { if (document.hidden) cancelVoice() })
  window.matoLoopOpenNotification = async path => {
    cancelVoice()
    return openNativeNotification(router, path)
  }
  window.addEventListener('matoloop:open', async ({ detail }) => {
    cancelVoice()
    if (typeof detail === 'string') {
      if (/^\/(?![/\\])/.test(detail)) void router.push(detail)
      return
    }
    // Only the native one-shot event can request capture. URLs only navigate.
    const { voiceSession, launchId, owner, expires } = detail || {}
    if (!mobile || !voiceSession || !launchId || !owner || !Number.isFinite(expires) || expires <= Date.now() || document.hidden) return
    const request = generation
    // WebKit can deliver a queued native event after suspension. Consume the foreground request once.
    const result = await device.consumeConversation({ launchId }).catch(() => null)
    if (!result?.allowed || request !== generation || document.hidden || expires <= Date.now()) return
    await router.push({ name: 'chat', query: { session: voiceSession } })
    const matches = route => route.name === 'chat' && route.query.session === voiceSession && !route.query.subagent
    if (request !== generation || !matches(router.currentRoute.value) || expires <= Date.now()) return
    const remove = router.afterEach(to => { if (!matches(to) && generation === request) cancelVoice() })
    voiceShortcut.value = { session: voiceSession, owner, expires }
    setTimeout(() => {
      remove()
      if (request === generation) cancelVoice()
    }, expires - Date.now())
  })
  await device.routerReady()
}

// WebKit can omit files in multipart requests to custom scheme handlers. Serialize
// once with the browser's own boundary and send bytes instead of file handles.
export async function prepareMobileRequest(config) {
  const { data } = config
  if (data instanceof FormData || data instanceof Blob) {
    const body = new Response(data)
    config.headers.set('Content-Type', body.headers.get('Content-Type') || 'application/octet-stream')
    config.data = await body.arrayBuffer()
  }
  if (!['get', 'head'].includes(config.method)) config.headers.set('X-MatoLoop-Client', 'ios')
  if (config.data != null && config.data !== '') config.headers.set('X-MatoLoop-Has-Body', '1')
  return config
}
