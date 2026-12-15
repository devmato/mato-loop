// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

const native = vi.hoisted(() => ({
  connect: vi.fn().mockResolvedValue('stream-1'),
  send: vi.fn().mockResolvedValue(undefined),
  close: vi.fn().mockResolvedValue(undefined)
}))
vi.mock('@capacitor/core', () => ({
  Capacitor: { getPlatform: () => 'ios' },
  registerPlugin: name => name === 'MatoStreams' ? native : null
}))

class BrowserSocket {}
class BrowserSource {}
const emit = packet => native.connect.mock.calls.at(-1)[1](packet)

beforeEach(() => {
  vi.resetModules()
  vi.clearAllMocks()
  vi.stubGlobal('WebSocket', BrowserSocket)
  vi.stubGlobal('EventSource', BrowserSource)
  vi.stubGlobal('location', new URL('capacitor://localhost/index.html'))
})
afterEach(() => vi.unstubAllGlobals())

async function install() {
  const { installMobileStreams } = await import('src/mobile/streams')
  installMobileStreams()
}

it('leaves normal web constructors untouched', async () => {
  vi.stubGlobal('location', new URL('https://example.org/'))
  await install()
  expect(WebSocket).toBe(BrowserSocket)
  expect(EventSource).toBe(BrowserSource)
})

it('never sends foreign origins, credentials or non-API destinations to the native session', async () => {
  await install()
  for (const url of ['wss://remote.test/api/view', 'ws://localhost:9000/api/events', 'ws://user@localhost/api/view',
    'ws://localhost/api/../other', 'ws://localhost/apix/view']) {
    expect(new WebSocket(url)).toBeInstanceOf(BrowserSocket)
  }
  expect(new EventSource('//remote.test/api/events')).toBeInstanceOf(BrowserSource)
  expect(new EventSource('/other')).toBeInstanceOf(BrowserSource)
  expect(native.connect).not.toHaveBeenCalled()
})

it('preserves change cursors, named events and retry vs terminal errors', async () => {
  await install()
  const source = new EventSource('/api/events?cursor=a%2Fb')
  expect(native.connect.mock.calls[0][0]).toEqual({ kind: 'sse', path: '/api/events?cursor=a%2Fb' })
  const events = []
  source.onopen = () => events.push(source.readyState)
  source.onerror = () => events.push(source.readyState)
  source.addEventListener('changed', event => events.push([event.data, event.lastEventId]))
  emit({ type: 'open' })
  emit({ type: 'event', name: 'changed', data: '[]', lastEventId: 'next' })
  emit({ type: 'retry' })
  emit({ type: 'open' })
  emit({ type: 'close', code: 4401 })
  expect(events).toEqual([EventSource.OPEN, ['[]', 'next'], EventSource.CONNECTING, EventSource.OPEN, EventSource.CLOSED])
})

it('lets run recovery close on error and ignores stale callbacks', async () => {
  await install()
  const source = new EventSource('/api/sessions/s/runs/r/events')
  source.onerror = () => source.close()
  source.onopen = vi.fn()
  emit({ type: 'retry' })
  emit({ type: 'open' })
  await Promise.resolve()
  expect(native.close).toHaveBeenCalledWith({ id: 'stream-1' })
  expect(source.onopen).not.toHaveBeenCalled()
})

it('delivers text, binary terminal output and application close codes', async () => {
  await install()
  const socket = new WebSocket('ws://localhost/api/terminals/agent?sessionId=s')
  socket.binaryType = 'arraybuffer'
  const seen = []
  socket.onmessage = ({ data }) => seen.push(data)
  socket.onclose = ({ code }) => seen.push(code)
  emit({ type: 'open' })
  emit({ type: 'text', data: 'status' })
  emit({ type: 'binary', data: 'AP8=' })
  emit({ type: 'close', code: 4002 })
  expect(seen).toEqual(['status', new Uint8Array([0, 255]).buffer, 4002])
  expect(socket.readyState).toBe(WebSocket.CLOSED)
})

it('drains browser input and release in order before closing', async () => {
  await install()
  const socket = new WebSocket('wss://localhost/api/browsers/b/view?sessionId=s')
  emit({ type: 'open' })
  socket.send(new Uint8Array([8, 0, 255, 9]).subarray(1, 3))
  socket.send('release')
  socket.close()
  expect(socket.bufferedAmount).toBe(9)
  await vi.waitFor(() => expect(native.close).toHaveBeenCalledWith({ id: 'stream-1' }))
  expect(native.send.mock.calls).toEqual([
    [{ id: 'stream-1', data: 'AP8=', binary: true }],
    [{ id: 'stream-1', data: 'release', binary: false }]
  ])
  expect(socket.bufferedAmount).toBe(0)
})

it('accepts the voice control URL object and reports a failed handshake once', async () => {
  await install()
  const url = new URL('/api/sessions/s/voice/c/control', location.href)
  url.protocol = 'ws:'
  const socket = new WebSocket(url)
  expect(native.connect.mock.calls[0][0]).toEqual({ kind: 'ws', path: '/api/sessions/s/voice/c/control' })
  const events = []
  socket.onerror = () => { events.push('error'); socket.close() }
  socket.onclose = ({ code }) => events.push(code)
  emit({ type: 'close', code: 1006 })
  expect(events).toEqual(['error', 1006])
})
