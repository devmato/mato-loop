// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick, ref } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import { createVoiceClient } from '../src/features/voice/client'
import VoicePanel from '../src/features/voice/VoicePanel.vue'
import { useChatStore } from '../src/features/chat/store'
import { useVoiceStore, voiceViewKey } from '../src/features/voice/store'

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), delete: vi.fn() }))
vi.mock('src/boot/axios', () => ({ api }))
vi.mock('quasar', () => ({ useQuasar: () => ({ screen: { lt: { sm: false } } }) }))
vi.mock('src/composables/confirm', () => ({ useConfirm: () => ({ confirm: async () => true }) }))

let track, stream, peer, socket, audio, negotiate, onPhase, onError, onWakeLock, wakeLock, client

beforeEach(() => {
  vi.useFakeTimers()
  track = { enabled: true, stop: vi.fn() }
  stream = { getTracks: () => [track], getAudioTracks: () => [track] }
  audio = { setAttribute: vi.fn(), pause: vi.fn(), play: vi.fn().mockResolvedValue(), srcObject: null }
  vi.stubGlobal('Audio', vi.fn(function () { return audio }))
  vi.stubGlobal('isSecureContext', true)
  wakeLock = Object.assign(new EventTarget(), { released: false, release: vi.fn().mockResolvedValue() })
  vi.stubGlobal('navigator', {
    mediaDevices: { getUserMedia: vi.fn().mockResolvedValue(stream) },
    wakeLock: { request: vi.fn().mockResolvedValue(wakeLock) }
  })
  vi.stubGlobal('RTCPeerConnection', class {
    constructor() {
      peer = this
      this.connectionState = 'new'
      this.close = vi.fn()
      this.addTrack = vi.fn()
      this.createDataChannel = () => ({ close: vi.fn() })
      this.createOffer = async () => ({ sdp: 'v=0\r\n' })
      this.setLocalDescription = async () => {}
      this.setRemoteDescription = async () => {}
    }
  })
  vi.stubGlobal('WebSocket', class {
    static OPEN = 1
    constructor() {
      socket = this
      this.readyState = 1
      this.bufferedAmount = 0
      this.send = vi.fn()
      this.close = vi.fn()
    }
  })
  negotiate = vi.fn().mockResolvedValue({ connectionId: 'connection', sdpAnswer: 'v=0\r\nanswer' })
  onPhase = vi.fn()
  onError = vi.fn()
  onWakeLock = vi.fn()
  client = createVoiceClient({ negotiate, onPhase, onControl: vi.fn(), onError, onClose: vi.fn(), onWakeLock })
})

afterEach(() => {
  client.close()
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

describe('Internal Realtime PCM', () => {
  let context, capture, sources

  beforeEach(() => {
    sources = []
    vi.stubGlobal('AudioContext', class {
      constructor() { context = this }
      currentTime = 0
      outputLatency = 0.02
      destination = {}
      resume = vi.fn().mockResolvedValue()
      close = vi.fn().mockResolvedValue()
      audioWorklet = { addModule: vi.fn().mockResolvedValue() }
      createMediaStreamSource = vi.fn(() => ({ connect: vi.fn(), disconnect: vi.fn() }))
      createAnalyser() { return { getFloatTimeDomainData: samples => samples.fill(.08) } }
      createBuffer = vi.fn((_channels, size, rate) => ({
        duration: size / rate, getChannelData: () => new Float32Array(size)
      }))
      createBufferSource() {
        const source = { start: vi.fn(), stop: vi.fn(), connect: vi.fn(), disconnect: vi.fn() }
        sources.push(source)
        return source
      }
    })
    vi.stubGlobal('AudioWorkletNode', class {
      constructor() { capture = this }
      port = { postMessage: vi.fn(), close: vi.fn() }
      connect() {}
      disconnect() {}
    })
    negotiate.mockResolvedValue({ connectionId: 'connection', transport: 'pcm' })
  })

  const control = (message) => socket.onmessage({ data: JSON.stringify(message) })
  const play = () => socket.onmessage({ data: new ArrayBuffer(960) }) // 20 ms at 24 kHz.

  it.each(['pcm', 'webrtc'])('meters the existing %s mic only while listening and disconnects on close', async (transport) => {
    setActivePinia(createPinia())
    const voice = useVoiceStore()
    api.post.mockResolvedValue({ data: { connectionId: 'connection', transport, sdpAnswer: 'answer' } })
    await voice.start('chat')
    socket.onopen()
    if (transport === 'webrtc') {
      peer.connectionState = 'connected'
      peer.onconnectionstatechange()
    }
    control({ phase: 'listening' })
    await vi.advanceTimersByTimeAsync(100)
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledOnce()
    expect(context.createMediaStreamSource).toHaveBeenCalledWith(stream)
    expect(voice.micLevel).toBeGreaterThan(0)
    voice.toggleMute()
    await vi.advanceTimersByTimeAsync(100)
    expect(voice.micLevel).toBe(0)
    await voice.end()
    for (const { value } of context.createMediaStreamSource.mock.results) expect(value.disconnect).toHaveBeenCalledOnce()
    expect(context.close).toHaveBeenCalledOnce()
  })

  it.each([true, false])('uses binary PCM with or without a WebRTC offer (WebRTC=%s)', async (webRtc) => {
    if (!webRtc) vi.stubGlobal('RTCPeerConnection', undefined)
    await client.start('session')
    expect(negotiate).toHaveBeenCalledWith('session', webRtc ? { sdp_offer: 'v=0\r\n' } : {}, expect.any(AbortSignal))
    if (webRtc) expect(peer.close).toHaveBeenCalledOnce()
    expect(socket.binaryType).toBe('arraybuffer')
    socket.onopen()
    expect(track.enabled).toBe(false)
    control({ phase: 'speaking' })
    expect(track.enabled).toBe(true)
    const [{ epoch }] = capture.port.postMessage.mock.lastCall
    const frame = new ArrayBuffer(640)
    const mic = () => capture.port.onmessage({ data: { epoch, buffer: frame } })
    mic()
    expect(socket.send).toHaveBeenLastCalledWith(frame)
    socket.bufferedAmount = 15_999
    mic()
    socket.bufferedAmount = 0
    client.mute(true)
    expect(track.enabled).toBe(false)
    client.mute(false)
    mic() // A frame captured before mute must not be sent after unmute.
    expect(socket.send.mock.calls).toEqual([['heartbeat'], [frame]])
    client.interrupt()
    expect(socket.send).toHaveBeenLastCalledWith('interrupt')
    window.dispatchEvent(new Event('pagehide'))
    expect(track.stop).toHaveBeenCalledOnce()
    expect(capture.port.close).toHaveBeenCalledOnce()
    expect(context.close).toHaveBeenCalledOnce()
  })

  it('cancels scheduled audio and a pending ACK on clear, then acknowledges the next turn after output drain', async () => {
    await client.start('session')
    socket.onopen()
    play()
    play()
    expect(context.createBuffer).toHaveBeenCalledWith(1, 480, 24_000)
    expect(sources[1].start.mock.lastCall[0]).toBeCloseTo(0.06)
    control({ audio: 'done', playbackId: '1'.repeat(32) })
    sources[0].onended()
    control({ audio: 'clear' })
    expect(sources[1].stop).toHaveBeenCalledOnce()

    play()
    control({ audio: 'done', playbackId: '2'.repeat(32) })
    context.currentTime = 0.06
    sources[2].onended()
    control({ audio: 'clear' })
    await vi.advanceTimersByTimeAsync(30)
    expect(socket.send.mock.calls).toEqual([['heartbeat']])

    play()
    control({ audio: 'done', playbackId: '3'.repeat(32) })
    context.currentTime = 0.13
    sources[3].onended()
    await vi.advanceTimersByTimeAsync(19)
    expect(socket.send.mock.calls).toEqual([['heartbeat']])
    await vi.advanceTimersByTimeAsync(1)
    expect(socket.send.mock.calls).toEqual([['heartbeat'], [`playback_done:${'3'.repeat(32)}`]])
  })

  it('fails closed instead of silently acknowledging audio beyond the playback limit', async () => {
    await client.start('session')
    socket.onopen()
    play()
    socket.onmessage({ data: new ArrayBuffer(30 * 24_000 * 2) })
    expect(onError).toHaveBeenCalledWith('voice.playbackOverflow')
    expect(sources[0].stop).toHaveBeenCalledOnce()
    expect(socket.close).toHaveBeenCalledOnce()
    expect(socket.send.mock.calls).toEqual([['heartbeat']])
  })
})

describe('Realtime microphone and media lifecycle', () => {
  it.each([false, true])('starts voice directly with the server default without fetching models (new chat=%s)', async (newChat) => {
    const pinia = createPinia()
    setActivePinia(pinia)
    const chat = useChatStore(), voice = useVoiceStore()
    chat.current = newChat ? null : { id: 'chat', messages: [] }
    let finishCreate
    const resume = vi.fn().mockResolvedValue()
    const close = vi.fn().mockResolvedValue()
    vi.stubGlobal('AudioContext', class { resume = resume; close = close })
    vi.spyOn(chat, 'createEmptySession').mockImplementation(async () => {
      await new Promise((resolve) => { finishCreate = resolve })
      chat.current = { id: 'chat', messages: [] }
      return chat.current
    })
    vi.spyOn(chat, 'refreshSession').mockResolvedValue()
    api.get.mockResolvedValue({ data: { tasks: [] } })
    api.post.mockResolvedValue({ data: { connectionId: 'connection', sdpAnswer: 'v=0\r\nanswer' } })
    const root = document.createElement('div')
    const app = createApp(VoicePanel)
    app.use(pinia)
    const target = ref(null)
    app.provide(voiceViewKey, { target })
    app.component('QBtn', { render: () => null })
    try {
      const panel = app.mount(root)
      target.value = document.createElement('div')
      await nextTick()
      api.get.mockClear()
      const start = panel.start()
      expect(resume).toHaveBeenCalledOnce()
      if (newChat) finishCreate()
      await start
      expect(close).toHaveBeenCalledOnce() // No analyser support: WebRTC needs no audio context.
      expect(target.value.querySelector('[aria-label="Sprachmodus"]')).not.toBeNull()
      expect(api.get).not.toHaveBeenCalled()
      expect(api.post).toHaveBeenCalledWith(
        '/sessions/chat/voice', { sdp_offer: 'v=0\r\n' }, { signal: expect.any(AbortSignal) }
      )
    } finally { await voice.end(); app.unmount() }
  })

  it('clears previous chat tasks before starting a new voice session', async () => {
    setActivePinia(createPinia())
    const voice = useVoiceStore()
    voice.$patch({ sessionId: 'chat-a', tasks: [{ taskId: 'task-a', sessionId: 'chat-a', runId: 'run-a', active: true }] })
    api.post.mockResolvedValue({ data: { connectionId: 'connection', sdpAnswer: 'v=0\r\nanswer' } })
    try {
      await voice.start('chat-b')
      expect(voice.tasks).toEqual([])
    } finally { await voice.end() }
  })

  it('shows only actionable task hints and reloads the target chat on navigation', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    useChatStore().current = { id: 'chat', messages: [] }
    const voice = useVoiceStore()
    voice.$patch({
      sessionId: 'chat', phase: 'listening', wakeLockActive: false,
      tasks: [
        { taskId: 'task', sessionId: 'chat', runId: 'run', status: 'waiting_approval', active: true, requiresUi: true },
        {
          taskId: 'voice-task', sessionId: 'chat', runId: 'voice-run',
          status: 'waiting_approval', active: true, requiresUi: false, approvalVoiceAllowed: true
        },
        { taskId: 'completed', sessionId: 'chat', status: 'completed', active: false },
        { taskId: 'unknown', sessionId: 'chat', status: 'outcome_unknown', active: false }
      ]
    })
    api.post.mockResolvedValue({})
    const root = document.createElement('div')
    const app = createApp(VoicePanel)
    app.use(pinia)
    app.component('QBtn', { props: ['label'], render() { return h('button', this.label) } })
    try {
      const panel = app.mount(root)
      expect(root.textContent).toContain('Entscheide über diese Freigabe im Chat.')
      expect(root.textContent).toContain('per Sprache oder im Chat entscheiden')
      expect(root.textContent).toContain('Der Ausgang einer Aufgabe ist unklar')
      expect(root.textContent).not.toMatch(/Sprachauftrag|Abgeschlossen/)
      const buttons = [...root.querySelectorAll('button')]
      expect(buttons.some((button) => button.textContent === 'Öffnen')).toBe(false)
      buttons.find((button) => button.textContent === 'Aufgabe stoppen').click()
      await nextTick()
      expect(api.post).toHaveBeenCalledWith('/sessions/chat/runs/run/cancel')
      let finishEnd
      api.delete.mockReturnValue(new Promise((resolve) => { finishEnd = resolve }))
      api.get.mockResolvedValue({ data: { tasks: [
        { taskId: 'next-task', sessionId: 'next-chat', runId: 'next-run', status: 'running', active: true }
      ] } })
      useChatStore().current = { id: 'next-chat', messages: [] }
      await nextTick()
      finishEnd({})
      await vi.waitFor(() => expect(panel.canStartWhileRunning).toBe(true))
      expect(root.textContent).toBe('Aufgabe stoppen')
    } finally { app.unmount() }
  })

  it('keeps the microphone disabled until both WebRTC and backend initialization are ready', async () => {
    await client.start('session')
    expect(navigator.wakeLock.request).toHaveBeenCalledWith('screen')
    expect(onWakeLock).toHaveBeenLastCalledWith(true)
    expect(track.enabled).toBe(false)
    peer.connectionState = 'connected'
    peer.onconnectionstatechange()
    expect(track.enabled).toBe(false)
    socket.onopen()
    socket.onmessage({ data: JSON.stringify({ phase: 'listening' }) })
    expect(track.enabled).toBe(true)
    client.mute(true)
    expect(track.enabled).toBe(false)
    client.close()
    expect(track.stop).toHaveBeenCalledOnce()
    expect(socket.close).toHaveBeenCalledOnce()
    expect(peer.close).toHaveBeenCalledOnce()
    expect(wakeLock.release).toHaveBeenCalledOnce()
  })

  it('finishes starting immediately when WebRTC connects after backend initialization', async () => {
    await client.start('session')
    socket.onmessage({ data: JSON.stringify({ phase: 'listening' }) })
    peer.connectionState = 'connected'
    peer.onconnectionstatechange()
    expect(onPhase).toHaveBeenLastCalledWith('listening')
  })

  it('mutes the active microphone across Pinia action proxies and control updates', async () => {
    setActivePinia(createPinia())
    const voice = useVoiceStore()
    api.post.mockResolvedValue({ data: { connectionId: 'connection', sdpAnswer: 'v=0\r\nanswer' } })
    try {
      await voice.start.call(new Proxy(voice, {}), 'chat')
      peer.connectionState = 'connected'
      peer.onconnectionstatechange()
      socket.onmessage({ data: JSON.stringify({ phase: 'listening' }) })
      voice.toggleMute()
      socket.onmessage({ data: JSON.stringify({ phase: 'speaking' }) })
      expect(track.enabled).toBe(false)
    } finally { await voice.end() }
  })

  it.each(['unsupported', 'denied', 'released'])('keeps voice usable and reports an %s screen wake lock', async (state) => {
    if (state === 'unsupported') delete navigator.wakeLock
    if (state === 'denied') navigator.wakeLock.request.mockRejectedValue(new DOMException('Denied', 'NotAllowedError'))
    await client.start('session')
    if (state === 'released') wakeLock.dispatchEvent(new Event('release'))
    peer.connectionState = 'connected'
    peer.onconnectionstatechange()
    socket.onmessage({ data: JSON.stringify({ phase: 'listening' }) })
    expect(onWakeLock).toHaveBeenLastCalledWith(false)
    expect(track.enabled).toBe(true)
    expect(onError).not.toHaveBeenCalled()
  })

  it('releases a screen wake lock granted after the conversation ends', async () => {
    let resolve
    navigator.wakeLock.request.mockReturnValue(new Promise((done) => { resolve = done }))
    await client.start('session')
    client.close()
    resolve(wakeLock)
    await Promise.resolve()
    expect(wakeLock.release).toHaveBeenCalledOnce()
    expect(onWakeLock).not.toHaveBeenCalled()
  })

  it('releases a microphone permission result arriving after the conversation was closed', async () => {
    let resolve
    navigator.mediaDevices.getUserMedia.mockReturnValue(new Promise((done) => { resolve = done }))
    const pending = client.start('session')
    client.close()
    resolve(stream)
    await pending
    expect(track.stop).toHaveBeenCalledOnce()
    expect(negotiate).not.toHaveBeenCalled()
  })

  it('stops local audio on control loss or playback denial rather than reconnecting silently', async () => {
    await client.start('session')
    audio.play.mockRejectedValue(new Error('autoplay blocked'))
    peer.ontrack({ streams: [stream], track })
    await Promise.resolve()
    expect(onError).toHaveBeenCalledWith('voice.playbackFailed')
    expect(track.stop).toHaveBeenCalledOnce()
    expect(audio.srcObject).toBeNull()
  })
})
