import { afterEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  create: vi.fn()
}))

vi.mock('quasar', () => ({
  Notify: { create: mocks.create }
}))

import {
  backendUnavailable, createAutomaticAgentUpdateNotices, notifyBackendReachable,
  notifyBackendUnavailable, notifyError, withRemovalNotice
} from '../src/utils/notifications'

it('announces automatic updates without spamming expected disconnect errors', async () => {
  vi.useFakeTimers()
  const notices = createAutomaticAgentUpdateNotices(60_000)
  const agent = { id: 'mac', displayName: 'Mac' }
  const job = { automatic: true, jobId: 'update', status: 'running', startedAt: new Date().toISOString() }
  const unavailable = { error: { code: 'executionAgent.unavailable' } }
  try {
    notices.sync([agent])
    notices.sync([{ ...agent, maintenance: job }])
    await vi.advanceTimersByTimeAsync(500)
    notifyError(unavailable, undefined, 'mac')
    notifyError(unavailable, undefined, 'linux')
    const finished = { ...agent, maintenance: { ...job, status: 'succeeded' } }
    notices.sync([finished])
    notices.sync([finished])
    expect(mocks.create.mock.calls.map(([notice]) => notice)).toEqual([
      expect.objectContaining({ spinner: true, message: expect.stringContaining('Mac: Agent-Update wird installiert') }),
      expect.objectContaining({ type: 'negative' }),
      expect.objectContaining({ type: 'positive', message: 'Mac: Agent-Update abgeschlossen.' })
    ])
  } finally {
    notices.dispose()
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
