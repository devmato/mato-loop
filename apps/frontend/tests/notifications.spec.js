import { afterEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  create: vi.fn()
}))

vi.mock('quasar', () => ({
  Notify: { create: mocks.create }
}))

import {
  backendUnavailable, notifyBackendReachable,
  notifyBackendUnavailable, notifyError, withRemovalNotice
} from '../src/utils/notifications'
import { createAutomaticAgentUpdateSummary } from '../src/features/computers/automatic-updates'

it('combines parallel automatic updates without spamming expected disconnect errors', async () => {
  vi.useFakeTimers()
  const updates = createAutomaticAgentUpdateSummary(60_000)
  const job = { automatic: true, jobId: 'update', status: 'running', startedAt: new Date().toISOString() }
  const agents = ['mac', 'linux', 'server'].map(id => ({ id, maintenance: job }))
  const unavailable = { error: { code: 'executionAgent.unavailable' } }
  try {
    updates.sync(agents)
    await vi.advanceTimersByTimeAsync(500)
    notifyError(unavailable, undefined, 'mac')
    notifyError(unavailable, undefined, 'unrelated')
    const snapshot = (status) => agents.map((agent, index) => ({
      ...agent, maintenance: { ...job, status: status[index] }
    }))
    updates.sync(snapshot(['running', 'running', 'succeeded']))
    const progress = updates.summary.value
    updates.sync(snapshot(['succeeded', 'failed', 'succeeded']))
    expect([progress, updates.summary.value, mocks.create.mock.calls.map(([notice]) => notice.type)]).toEqual([
      expect.objectContaining({ total: 3, finished: 1, failed: 0 }),
      expect.objectContaining({ total: 3, finished: 3, failed: 1 }),
      ['negative']
    ])
  } finally {
    updates.dispose()
    vi.useRealTimers()
    vi.clearAllMocks()
  }
})

describe('backend availability notification', () => {
  afterEach(() => {
    notifyBackendReachable()
    vi.useRealTimers()
    vi.clearAllMocks()
  })

  it('ignores brief failures and clears a confirmed outage only after recovery', async () => {
    vi.useFakeTimers()
    const probe = vi.fn().mockResolvedValueOnce(true).mockResolvedValueOnce(false).mockResolvedValueOnce(true)
    notifyBackendUnavailable(probe)
    await vi.advanceTimersByTimeAsync(1500)
    expect(backendUnavailable.value).toBe(false)

    notifyBackendUnavailable(probe)
    notifyBackendUnavailable(probe)
    await vi.advanceTimersByTimeAsync(1499)
    expect(backendUnavailable.value).toBe(false)
    await vi.advanceTimersByTimeAsync(1)
    expect(backendUnavailable.value).toBe(true)
    await vi.advanceTimersByTimeAsync(5000)
    expect(backendUnavailable.value).toBe(false)
    expect(probe).toHaveBeenCalledTimes(3)
    expect(mocks.create).not.toHaveBeenCalled()
  })

  it('reports an unconfirmed write after a proxy timeout when the server is still reachable', async () => {
    vi.useFakeTimers()
    notifyBackendUnavailable(async () => true, { response: { status: 504 }, config: { method: 'post' } })
    await vi.advanceTimersByTimeAsync(1500)
    expect(mocks.create.mock.calls).toEqual([[{
      type: 'negative',
      message: 'Der Ausgang der Aktion ist unklar. Prüfe zuerst, ob die Änderung übernommen wurde, bevor du es erneut versuchst.'
    }]])
  })
})

it('keeps slow progress visible until rejection, without duplicating the API error', async () => {
  vi.useFakeTimers()
  const dismiss = vi.fn()
  mocks.create.mockReturnValueOnce(dismiss)
  let rejectRemoval
  const request = new Promise((resolve, reject) => { rejectRemoval = reject })
  try {
    const removal = withRemovalNotice(() => request, { success: 'Gelöscht' })
    const outcome = expect(removal).rejects.toThrow('failed')
    expect(mocks.create).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1000)
    expect(mocks.create).toHaveBeenCalledWith(expect.objectContaining({ spinner: true, timeout: 0 }))
    expect(dismiss).not.toHaveBeenCalled()
    rejectRemoval(new Error('failed'))
    await outcome
    expect(dismiss).toHaveBeenCalledOnce()
    expect(mocks.create).toHaveBeenCalledOnce()
  } finally {
    vi.useRealTimers()
    vi.clearAllMocks()
  }
})
