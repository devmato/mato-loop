import { registerPlugin } from '@capacitor/core'

export const mobile = globalThis.location?.protocol === 'capacitor:' && globalThis.location.host === 'localhost'
export const device = mobile ? registerPlugin('MatoDevice') : null
export const serverOrigin = () => mobile ? window.matoLoopOrigin : window.location.origin

export async function connectMobileRouter(router) {
  await router.isReady()
  window.addEventListener('matoloop:open', ({ detail }) => {
    if (typeof detail === 'string' && /^\/(?![/\\])/.test(detail)) void router.push(detail)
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
