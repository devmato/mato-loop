// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import { awaitSessionPage } from '../src/features/chat/session-load'
import {
  configurePerformanceDiagnostics, finishDiagnosticsRequest, finishRenderTiming, noteSessionTranscriptAvailable,
  noteHomeClick, positionedSessionCandidate, reportOpen, startDiagnosticsRequest, startOpen, startRenderTiming
} from '../src/utils/performance-diagnostics'

const sessionId = 'c91dcdba-8e89-492b-8173-87470f17e47f'
const correlationId = '38066169-adde-4e16-bc20-ff009f8291c2'
const send = vi.fn()

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance'] })
  send.mockReset().mockResolvedValue(undefined)
})

afterEach(() => {
  configurePerformanceDiagnostics(null)
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  vi.useRealTimers()
})

it.each([
  ['older', '/messages', {}],
  ['newer', '/messages', { newer: true }],
  ['window', `/messages/${correlationId}/window`, {}],
  ['detail', `/messages/${correlationId}`, {}]
])('records allowlisted %s request timing without a backend correlation ID', async (variant, path, params) => {
  configurePerformanceDiagnostics('admin', send)
  startOpen({ sessionId, deepLink: false, warm: false })
  noteSessionTranscriptAvailable(sessionId)
  const firstView = { method: 'get', baseURL: '/api', url: `/sessions/${sessionId}`, params: { firstView: true } }
  const uncorrelated = { ...firstView, url: firstView.url + path, params }
  const unrelated = { ...firstView, url: `/sessions/${sessionId}/files/private-filename` }
  startDiagnosticsRequest(firstView)
  startDiagnosticsRequest(uncorrelated)
  startDiagnosticsRequest(unrelated)
  await vi.advanceTimersByTimeAsync(15)
  const headers = { 'x-request-id': correlationId }
  finishDiagnosticsRequest({ config: firstView, headers })
  finishDiagnosticsRequest({ config: uncorrelated })
  finishDiagnosticsRequest({ config: unrelated, headers })
  const open = positionedSessionCandidate(sessionId, false)
  await vi.advanceTimersByTimeAsync(5)
  reportOpen(open)
  await vi.advanceTimersByTimeAsync(10000)

  expect(send.mock.calls[0][0]).toEqual([
    { kind: 'request', variant: 'firstView', sessionId, correlationId, actionId: open.actionId, durationMs: 15, ageMs: 10000 },
    { kind: 'request', variant, sessionId, actionId: open.actionId, durationMs: 15, ageMs: 10000 },
    { kind: 'sessionOpen', variant: 'warm', sessionId, correlationId, actionId: open.actionId, durationMs: 20, ageMs: 9995, requestCount: 2 }
  ])
})

it.each([false, true])('links Home click to its request even when the cached list renders first (cached=%s)', async cached => {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', name: 'chat', component: {} }] })
  configurePerformanceDiagnostics('admin', send)
  noteHomeClick(router)
  await vi.advanceTimersByTimeAsync(20)
  await router.push('/')
  const opening = startOpen({ homeRoute: router.currentRoute.value, warm: cached })
  const config = startDiagnosticsRequest({ method: 'post', baseURL: '/api', url: '/sessions/home' })
  if (cached) reportOpen(opening)
  await vi.advanceTimersByTimeAsync(80)
  finishDiagnosticsRequest({ config, headers: { 'x-request-id': correlationId } })
  if (!cached) reportOpen(opening)
  await vi.advanceTimersByTimeAsync(10000)
  expect(send.mock.calls[0][0]).toEqual(expect.arrayContaining([
    expect.objectContaining({ kind: 'homeOpen', actionId: opening.actionId, variant: cached ? 'warm' : 'cold', durationMs: cached ? 20 : 100 }),
    expect.objectContaining({ kind: 'request', actionId: opening.actionId, correlationId, variant: 'home', durationMs: 80 })
  ]))
})

it('links a silent transport to the HTTP trace before a response and flushes before reload', async () => {
  configurePerformanceDiagnostics('admin', send)
  const action = startOpen({ sessionId, warm: false })
  const config = { method: 'get', baseURL: '/api', url: `/sessions/${sessionId}`, params: { firstView: true } }
  const pending = awaitSessionPage(sessionId, 'request', new AbortController(), () => {
    startDiagnosticsRequest(config)
    return new Promise(() => {})
  }).catch(error => error.name)
  await vi.advanceTimersByTimeAsync(5001)
  const early = send.mock.calls.length
  await vi.advanceTimersByTimeAsync(5000)
  const events = send.mock.calls.flatMap(([batch]) => batch)
  expect([early, await pending, config.headers['X-Session-Open-Id'], events]).toEqual([1, 'TimeoutError', action.actionId,
    ['slow', 'timeout'].map((outcome, i) => ({ kind: 'sessionLoad', phase: 'request', variant: 'cold', outcome,
      sessionId, actionId: action.actionId, requestCount: 1, durationMs: (i + 1) * 5000, ageMs: 1 }))])
})

it('records a session open without an action ID when secure randomness is unavailable', async () => {
  vi.stubGlobal('crypto', undefined)
  configurePerformanceDiagnostics('admin', send)
  reportOpen(startOpen({ sessionId, deepLink: false, warm: false }))
  await vi.advanceTimersByTimeAsync(10000)

  expect(send.mock.calls[0][0]).toEqual([
    { kind: 'sessionOpen', sessionId, variant: 'other', durationMs: 0, ageMs: 10000, requestCount: 0 }
  ])
})

it('aborts uploads and drops unsent work on owner revocation', async () => {
  send.mockReturnValue(new Promise(() => {}))
  configurePerformanceDiagnostics('admin', send)
  finishRenderTiming('markdown', startRenderTiming('markdown'))
  await vi.advanceTimersByTimeAsync(10000)
  const [, signal] = send.mock.calls[0]
  finishRenderTiming('markdown', startRenderTiming('markdown'))

  configurePerformanceDiagnostics(null)
  expect(startRenderTiming('markdown')).toBeNull()
  expect(signal.aborted).toBe(true)
  configurePerformanceDiagnostics('admin', send)
  await vi.advanceTimersByTimeAsync(10000)
  expect(send).toHaveBeenCalledOnce()
})

it('discards the denied upload and disables the collector until auth is resynced', async () => {
  send.mockRejectedValueOnce({ response: { status: 403 } })
  configurePerformanceDiagnostics('admin', send)
  finishRenderTiming('markdown', startRenderTiming('markdown'))
  await vi.advanceTimersByTimeAsync(10000)
  expect(startRenderTiming('markdown')).toBeNull()
})

it('records slow native clicks as coarse UI areas without exposing targets', async () => {
  let deliver
  vi.stubGlobal('PerformanceObserver', class {
    static supportedEntryTypes = ['event']
    constructor(callback) { deliver = entries => callback({ getEntries: () => entries }) }
    observe() {}
    disconnect() {}
  })
  const root = document.createElement('div')
  root.innerHTML = '<div class="chat-composer"><button>private draft</button></div><section id="control-center-panel"><button>private file</button></section><button>other</button>'
  const entries = [...root.querySelectorAll('button')].map((target, i) => ({
    target, name: 'click', interactionId: i + 1, duration: 48, startTime: 50
  }))

  configurePerformanceDiagnostics('admin', send)
  await vi.advanceTimersByTimeAsync(100)
  deliver(entries)
  await vi.advanceTimersByTimeAsync(10000)
  expect(send.mock.calls[0][0]).toEqual([
    { kind: 'interaction', variant: 'composer', durationMs: 48, ageMs: 10002 },
    { kind: 'interaction', variant: 'controlCenter', durationMs: 48, ageMs: 10002 }
  ])
})
