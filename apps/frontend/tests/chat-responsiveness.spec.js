import { createPinia, setActivePinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import { api } from 'src/boot/axios'
import { useChatStore } from '../src/features/chat/store'
import { useSessionTabsStore } from '../src/features/chat/session-tabs-store'

vi.mock('src/boot/axios', () => ({ api: { get: vi.fn(), post: vi.fn() } }))

class RunStream extends EventTarget {
  static instances = []

  constructor(url) {
    super()
    this.url = url
    RunStream.instances.push(this)
  }

  emit(type, payload) {
    this.dispatchEvent(new MessageEvent(type, { data: JSON.stringify(payload) }))
  }

  close() {}
}

afterEach(() => {
  const chat = useChatStore()
  chat.cancelQueueDrain()
  chat.eventSource?.close()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.resetAllMocks()
  RunStream.instances = []
})

it('reconciles from the confirmed page, never from a locally mutated or invalidated transcript', async () => {
  vi.useFakeTimers()
  setActivePinia(createPinia())
  const chat = useChatStore()
  chat.draftOwnerUserId = 'owner'
  const page = { id: 'tab', firstView: true, contextSummaries: [] }
  const message = { id: 'one', role: 'user', content: 'saved' }
  api.get.mockResolvedValueOnce({ data: { ...page, messages: [message], historyCursor: 'a' } })
    .mockResolvedValueOnce({ data: { ...page, messages: [{ id: 'two', role: 'assistant', content: 'reply' }], historyBase: 'a', historyCursor: 'b' } })
    .mockResolvedValueOnce({ data: { ...page, messages: [], historyBase: 'b', historyCursor: 'b' } })
    .mockResolvedValueOnce({ data: { ...page, messages: [], historyBase: 'b', historyCursor: 'b' } })
    .mockResolvedValueOnce({ data: { ...page, messages: [] } })
  await chat.loadSession('tab')
  chat.current.messages[0].content = 'local'
  for (let i = 0; i < 2; i++) {
    await chat.loadSession(null)
    await chat.loadSession('tab')
  }
  const verified = chat.current.messages.map(row => row.content)
  await chat.loadSession(null)
  const pending = chat.loadSession('tab')
  chat.invalidateSessionHistory('tab')
  await pending
  expect([api.get.mock.calls.map(([, options]) => options.params.historyCursor), verified, chat.current.messages])
    .toEqual([[undefined, 'a', 'b', 'b', undefined], ['saved', 'reply'], []])
})

it.each(['offline', 'timeout'])('restores older cached pages if verification fails: %s', async reason => {
  vi.useFakeTimers()
  setActivePinia(createPinia())
  const chat = useChatStore()
  chat.draftOwnerUserId = 'owner'
  const saved = { id: 'tab', messages: [{ id: 'last', role: 'user' }], contextSummaries: [], historyCursor: 'a' }
  api.get.mockResolvedValueOnce({ data: saved }).mockImplementationOnce(() =>
    reason === 'offline' ? Promise.reject(new Error('offline')) : new Promise(() => {}))
  await chat.loadSession('tab')
  chat.current.messages.unshift({ id: 'older', role: 'user' })
  chat.cacheSessionWindow(chat.current)
  await chat.loadSession(null)
  const opening = chat.loadSession('tab')
  const preview = chat.current.messages.map(row => row.id)
  if (reason === 'timeout') await vi.advanceTimersByTimeAsync(10000)
  await opening
  expect([preview, chat.cachedTranscript, chat.current.messages.map(row => row.id)])
    .toEqual([['last'], true, ['older', 'last']])
})

it('keeps the correct long transcript and local draft across a cold switch and active stream recovery with ten tabs', async () => {
  vi.useFakeTimers()
  vi.stubGlobal('EventSource', RunStream)
  setActivePinia(createPinia())
  const chat = useChatStore()
  const tabs = useSessionTabsStore()
  chat.draftOwnerUserId = 'performance-test-owner'

  const sessions = Object.fromEntries(Array.from({ length: 10 }, (_, index) => {
    const id = `tab-${index + 1}`
    const activeRun = index < 3 ? { id: `run-${id}`, status: 'running' } : null
    const messages = Array.from({ length: 80 }, (_, row) => ({
      id: `${id}-${321 + row}`, role: row % 2 ? 'assistant' : 'user', content: `${id} message ${321 + row}`,
      createdAt: new Date(Date.UTC(2026, 0, 1, 0, 0, row)).toISOString()
    }))
    return [id, { id, title: id, projectId: null, archived: false, readOnly: false,
      activeRun, activeRunStatus: activeRun?.status, messages, contextSummaries: [], nextMessageCursor: messages[0].id }]
  }))
  const first = sessions['tab-1']
  const cold = sessions['tab-10']
  for (const { id, title } of Object.values(sessions)) tabs.visit({ id, title }, { keep: true })
  tabs.summaries = Object.fromEntries(Object.values(sessions).map(({ id, title, activeRunStatus }) =>
    [id, { id, title, activeRunStatus }]))
  const responses = new Map()
  api.get.mockImplementation(path => {
    if (responses.has(path)) return responses.get(path)
    if (path === `/sessions/${first.id}/runs/${first.activeRun.id}`) return Promise.resolve({ data: first.activeRun })
    const session = sessions[path.split('/').at(-1)]
    return Promise.resolve({ data: session ? structuredClone(session) : { items: [] } })
  })
  api.post.mockResolvedValue({ data: {} })

  await chat.loadSession(first.id)
  const disconnected = RunStream.instances[0]
  disconnected.emit('message.delta', { delta: 'Start ' })
  await disconnected.onerror()
  await vi.advanceTimersByTimeAsync(1000)
  const reconnected = RunStream.instances[1]
  reconnected.emit('run.snapshot', { content: 'Start recovered', events: [] })
  disconnected.emit('message.delta', { delta: ' stale' })
  reconnected.emit('message.delta', { delta: ' once' })
  await vi.advanceTimersByTimeAsync(50)
  const replay = chat.streamContent

  let releaseCold
  responses.set(`/sessions/${cold.id}`, new Promise(resolve => { releaseCold = resolve }))
  const opening = chat.loadSession(cold.id)
  const coldPending = chat.current
  chat.setDraft('Do not lose this draft', { sessionId: cold.id })
  releaseCold({ data: structuredClone(cold) })
  await opening
  const coldTail = chat.current?.messages.at(-1)?.content

  let releaseWarm
  responses.set(`/sessions/${first.id}`, new Promise(resolve => { releaseWarm = resolve }))
  const returning = chat.loadSession(first.id)
  const warmPendingTail = chat.current?.messages.at(-1)?.content
  releaseWarm({ data: structuredClone(first) })
  await returning

  expect({
    keptTabs: tabs.items.length,
    runningTabs: Object.values(tabs.summaries).filter(summary => summary.activeRunStatus === 'running').length,
    replay, coldPending, coldTail, warmPendingTail, activeDraft: chat.activeDraft,
    savedDraft: chat.drafts.sessionMessages[cold.id],
    activeStream: RunStream.instances.at(-1)?.url
  }).toEqual({
    keptTabs: 10, runningTabs: 3, replay: 'Start recovered once', coldPending: null,
    coldTail: 'tab-10 message 400', warmPendingTail: 'tab-1 message 400', activeDraft: '',
    savedDraft: 'Do not lose this draft', activeStream: '/api/sessions/tab-1/runs/run-tab-1/events'
  })
})
