import { Capacitor, registerPlugin } from '@capacitor/core'

let installed = false

function localAPI(input, socket) {
  const raw = String(input)
  if (raw.includes('\\') || raw.includes('#') || raw.startsWith('//')) return null
  const url = new URL(raw, location.href)
  // Changing a URL from a custom scheme to ws: is a no-op (voice control).
  if (url.protocol !== 'capacitor:' && !(socket && ['ws:', 'wss:'].includes(url.protocol))) return null
  if (url.host !== 'localhost' || url.username || url.password || !url.pathname.startsWith('/api/')) return null
  return url
}

function binaryString(bytes) {
  let text = ''
  for (let i = 0; i < bytes.length; i += 16384) text += String.fromCharCode(...bytes.subarray(i, i + 16384))
  return btoa(text)
}

function binaryMessage(data, type) {
  const text = atob(data)
  const bytes = new Uint8Array(text.length)
  for (let i = 0; i < text.length; i++) bytes[i] = text.charCodeAt(i)
  return type === 'arraybuffer' ? bytes.buffer : new Blob([bytes])
}

export function installMobileStreams() {
  if (installed || Capacitor.getPlatform() !== 'ios' || location.protocol !== 'capacitor:' || location.host !== 'localhost') return
  installed = true
  const native = registerPlugin('MatoStreams')
  const BrowserSocket = globalThis.WebSocket
  const BrowserSource = globalThis.EventSource

  class Stream extends EventTarget {
    readyState = 0

    constructor(url, kind) {
      super()
      this.url = url.href
      this.origin = url.origin
      for (const type of ['open', 'message', 'error', 'close']) {
        this.addEventListener(type, event => this[`on${type}`]?.(event))
      }
      // Capacitor callback methods return a promise for the callback ID, not an open event.
      this.connection = native.connect({ kind, path: url.pathname + url.search }, (packet, error) => {
        if (error) this.failed()
        else this.receive(packet)
      })
      this.connection.catch(() => this.failed())
    }

    opened() {
      this.readyState = 1
      this.dispatchEvent(new Event('open'))
    }

    message(name, data, lastEventId = '') {
      this.dispatchEvent(new MessageEvent(name, { data, lastEventId, origin: this.origin }))
    }
  }

  class MobileSource extends Stream {
    constructor(input, options) {
      const url = localAPI(input, false)
      if (!url) return new BrowserSource(input, options)
      super(url, 'sse')
      this.withCredentials = Boolean(options?.withCredentials)
    }

    receive(packet) {
      if (this.readyState === this.CLOSED) return
      if (packet.type === 'open') this.opened()
      else if (packet.type === 'event') this.message(packet.name, packet.data, packet.lastEventId)
      else if (packet.type === 'retry') {
        // Native retries keep the original session and Last-Event-ID. Chat can close here
        // and run its own recovery; shell jobs and change tracking keep this subscription.
        this.readyState = this.CONNECTING
        this.dispatchEvent(new Event('error'))
      } else if (packet.type === 'close') this.failed()
    }

    failed() {
      if (this.readyState === this.CLOSED) return
      this.readyState = this.CLOSED
      this.dispatchEvent(new Event('error'))
    }

    close() {
      if (this.readyState === this.CLOSED) return
      this.readyState = this.CLOSED
      this.connection.then(id => native.close({ id })).catch(() => {})
    }
  }

  class MobileSocket extends Stream {
    binaryType = 'blob'
    bufferedAmount = 0

    constructor(input, protocols) {
      const url = localAPI(input, true)
      if (!url) return new BrowserSocket(input, protocols)
      if (protocols !== undefined && (!Array.isArray(protocols) || protocols.length)) {
        throw new DOMException('Unsupported subprotocol', 'NotSupportedError')
      }
      super(url, 'ws')
      this.queue = this.connection
    }

    receive(packet) {
      if (this.readyState === this.CLOSED) return
      if (packet.type === 'close') {
        this.readyState = this.CLOSED
        const code = packet.code
        if (code === 1006) this.dispatchEvent(new Event('error'))
        this.dispatchEvent(new CloseEvent('close', { code, wasClean: code !== 1006 }))
      } else if (packet.type === 'open' && this.readyState === this.CONNECTING) this.opened()
      else if (this.readyState === this.OPEN) {
        const data = packet.type === 'binary' ? binaryMessage(packet.data, this.binaryType) : packet.data
        this.message('message', data)
      }
    }

    failed() { this.receive({ type: 'close', code: 1006 }) }

    send(value) {
      if (this.readyState === this.CONNECTING) throw new DOMException('Socket not open', 'InvalidStateError')
      if (this.readyState !== this.OPEN) return
      const blob = value instanceof Blob
      const bytes = ArrayBuffer.isView(value) ? new Uint8Array(value.buffer, value.byteOffset, value.byteLength)
        : value instanceof ArrayBuffer ? new Uint8Array(value) : null
      const data = bytes ? binaryString(bytes) : blob ? null : String(value)
      const size = bytes?.length ?? (blob ? value.size : new TextEncoder().encode(data).length)
      this.bufferedAmount += size
      // Serialize sends, including asynchronous Blob reads. Browser release must precede close.
      this.queue = this.queue.then(async id => {
        if (this.readyState !== this.CLOSED) {
          const frame = blob ? binaryString(new Uint8Array(await value.arrayBuffer())) : data
          await native.send({ id, data: frame, binary: Boolean(bytes || blob) })
        }
        return id
      }).catch(() => this.failed()).finally(() => { this.bufferedAmount -= size })
    }

    close() {
      if (this.readyState >= this.CLOSING) return
      this.readyState = this.CLOSING
      this.queue.then(id => {
        if (this.readyState !== this.CLOSED) return native.close({ id })
      }).catch(() => this.failed())
    }
  }

  for (const [ctor, states] of [
    [MobileSource, { CONNECTING: 0, OPEN: 1, CLOSED: 2 }],
    [MobileSocket, { CONNECTING: 0, OPEN: 1, CLOSING: 2, CLOSED: 3 }]
  ]) {
    Object.assign(ctor, states)
    Object.assign(ctor.prototype, states)
  }
  globalThis.WebSocket = MobileSocket
  globalThis.EventSource = MobileSource
}
