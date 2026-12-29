// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick, ref } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import { createVoiceClient } from '../src/features/voice/client'
import { observeNativeVoice } from '../src/features/voice/native'
import VoicePanel from '../src/features/voice/VoicePanel.vue'
import { useChatStore } from '../src/features/chat/store'
import { useVoiceStore, voiceViewKey } from '../src/features/voice/store'
import { useProviderStore } from '../src/stores/providers'
import { useAgentProfileStore } from '../src/stores/agent-profiles'

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() }))
const platform = vi.hoisted(() => ({ mobile: false }))
vi.mock('src/mobile/client', async importOriginal => ({ ...await importOriginal(), get mobile() { return platform.mobile } }))
const native = vi.hoisted(() => ({
  prepare: vi.fn().mockResolvedValue({}),
  start: vi.fn().mockResolvedValue(), state: vi.fn().mockResolvedValue({ active: false }),
  send: vi.fn().mockResolvedValue(), setMuted: vi.fn().mockResolvedValue(), stop: vi.fn().mockResolvedValue(),
  addListener: vi.fn().mockResolvedValue({ remove: vi.fn() })
}))
vi.mock('@capacitor/core', () => ({ Capacitor: { isPluginAvailable: () => true }, registerPlugin: () => native }))
vi.mock('src/boot/axios', () => ({ api }))
vi.mock('quasar', () => ({ Notify: { create: vi.fn() }, useQuasar: () => ({ screen: { lt: { sm: false } } }) }))
vi.mock('src/shared/ui/AppSelect.vue', () => ({ default: {
  props: ['displayValue', 'options', 'disable'],
  emits: ['update:modelValue'],
  template: `<button :disabled="disable" @click="$emit('update:modelValue', options.at(-1).value)">{{ displayValue }}</button>`
} }))

let track, stream, peer, socket, audio, negotiate, onPhase, onError, wakeLock, client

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
  client = createVoiceClient({ negotiate, onPhase, onError, onClose: vi.fn() })
})

afterEach(() => {
  platform.mobile = false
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
      state = 'running'
      currentTime = 0
      outputLatency = 0.02
      destination = {}
      resume = vi.fn().mockResolvedValue()
      close = vi.fn().mockResolvedValue()
      audioWorklet = { addModule: vi.fn().mockResolvedValue() }
      createMediaStreamSource = vi.fn(() => ({ connect: vi.fn(), disconnect: vi.fn() }))
      createAnalyser() { return { amplitude: .08, getFloatTimeDomainData(samples) { samples.fill(this.amplitude) } } }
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

  it.each(['pcm', 'webrtc'])('updates the orb on the first frame from the existing %s stream and disconnects on close', async (transport) => {
    const pinia = createPinia()
    setActivePinia(pinia)
    const voice = useVoiceStore()
    useChatStore().current = { id: 'chat', messages: [] }
    const root = document.createElement('div')
    const app = createApp(VoicePanel).use(pinia).component('QBtn', { render: () => null })
    api.post.mockResolvedValue({ data: { connectionId: 'connection', transport, sdpAnswer: 'answer' } })
    await app.mount(root).start()
    const orb = root.querySelector('.voice-orb')
    const scale = () => Number(orb.style.scale)
    socket.onopen()
    if (transport === 'webrtc') {
      peer.connectionState = 'connected'
      peer.onconnectionstatechange()
    }
    control({ phase: 'listening' })
    await vi.advanceTimersByTimeAsync(16)
    expect(scale()).toBeGreaterThan(1)
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledOnce()
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledWith({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: false }, video: false
    })
    expect(context.createMediaStreamSource).toHaveBeenCalledWith(stream)
    if (transport === 'pcm') {
      control({ phase: 'speaking' })
      play()
      expect(sources[0].connect).toHaveBeenCalledWith(context.destination)
      const output = sources[0].connect.mock.calls.find(([node]) => node !== context.destination)[0]
      output.amplitude = .2
      await vi.advanceTimersByTimeAsync(100)
      const peak = scale()
      expect(peak).toBeGreaterThan(1.11)
      output.amplitude = 0
      await vi.advanceTimersByTimeAsync(100)
      expect(scale()).toBeLessThan(peak)
      expect(scale()).toBeGreaterThan(1 + (peak - 1) / 2)
    }
    voice.toggleMute()
    await vi.advanceTimersByTimeAsync(2000)
    expect(scale()).toBe(1)
    await voice.end()
    app.unmount()
    for (const { value } of context.createMediaStreamSource.mock.results) expect(value.disconnect).toHaveBeenCalledOnce()
    expect(context.close).toHaveBeenCalledOnce()
  })

  it.each(['pcm', 'webrtc'])('keeps the active %s call and mute state across tab changes, not page exit', async transport => {
    if (transport === 'webrtc') negotiate.mockResolvedValue({ connectionId: 'live', sdpAnswer: 'v=0\r\nanswer' })
    await client.start('session')
    socket.onopen()
    if (transport === 'webrtc') {
      peer.connectionState = 'connected'
      peer.onconnectionstatechange()
    }
    control({ phase: 'listening' })
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true)
    try {
      document.dispatchEvent(new Event('visibilitychange'))
      expect(track.enabled).toBe(true)
      expect(track.stop).not.toHaveBeenCalled()
      await vi.advanceTimersByTimeAsync(5000)
      expect(socket.send).toHaveBeenCalledTimes(2)
      client.mute(true)
      wakeLock.dispatchEvent(new Event('release'))
      hidden.mockReturnValue(false)
      document.dispatchEvent(new Event('visibilitychange'))
      expect(navigator.wakeLock.request).toHaveBeenCalledTimes(2)
      expect(track.enabled).toBe(false)
      expect(socket.close).not.toHaveBeenCalled()
      window.dispatchEvent(new Event('pagehide'))
      expect(track.stop).toHaveBeenCalledOnce()
    } finally { hidden.mockRestore() }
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

  it('reports the first PCM output once, not the schedule, timer, or end of input', async () => {
    await client.start('session')
    const playbackId = 'a'.repeat(32)
    const output = { contextTime: .03 }
    context.getOutputTimestamp = () => output
    control({ type: 'playback.trace', playbackId })
    play()
    play()
    control({ audio: 'done', playbackId })
    context.currentTime = .07
    await vi.advanceTimersByTimeAsync(100)
    expect(socket.send).not.toHaveBeenCalled()
    output.contextTime = .05 // Past the first frame start, before the second.
    await vi.advanceTimersByTimeAsync(30)
    expect(socket.send.mock.calls).toEqual([[`playback_started:${playbackId}`]])
  })

  it('requires fresh non-silent WebRTC audio and advancing playback for a trace', async () => {
    negotiate.mockResolvedValue({ connectionId: 'live', sdpAnswer: 'answer' })
    await client.start('session')
    const playbackId = 'b'.repeat(32)
    const source = { timestamp: performance.now(), audioLevel: .2 }
    const receiver = { track: { enabled: true }, getSynchronizationSources: () => [source] }
    peer.ontrack({ streams: [stream], receiver })
    Object.assign(audio, { volume: 1, currentTime: 1 })
    control({ type: 'playback.trace', playbackId })
    audio.currentTime = 1.01
    await vi.advanceTimersByTimeAsync(20)
    Object.assign(source, { timestamp: performance.now(), audioLevel: 0 })
    await vi.advanceTimersByTimeAsync(20)
    expect(socket.send).not.toHaveBeenCalled()
    Object.assign(source, { timestamp: performance.now(), audioLevel: .2 })
    await vi.advanceTimersByTimeAsync(30)
    expect(socket.send.mock.calls).toEqual([[`playback_started:${playbackId}`]])
  })

  it('cancels scheduled audio and a pending ACK on clear, then acknowledges the next turn after output drain', async () => {
    await client.start('session')
    socket.onopen()
    control({ type: 'playback.trace', playbackId: '1'.repeat(32) })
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
    api.get.mockClear()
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

  it('saves the next voice selection without changing the running profile or an unrelated text draft', async () => {
    const pinia = createPinia()
    const chat = useChatStore(pinia), voice = useVoiceStore(pinia)
    chat.selectedSessionId = 'chat'
    chat.current = { id: 'chat', agentProfileId: 'work', sessionProfile: { agentModels: {} } }
    chat.drafts.sessionAgentProfiles.chat = 'draft'
    chat.$patch({ runSessionId: 'chat', runId: 'run', runAgentProfileId: 'work', streamModelName: 'Laufzeitmodell' })
    useAgentProfileStore(pinia).agents = [{ id: 'work', name: 'Build' }, { id: 'next', name: 'Plan' }]
    useProviderStore(pinia).$patch({ providers: [{ id: 'p', enabled: true }], models: [
      { id: 'model', providerId: 'p', name: 'Modell A', enabled: true, capabilities: ['chat'], reasoningEfforts: ['high'] }
    ] })
    voice.$patch({ sessionId: 'chat', connectionId: 'connection', phase: 'listening' })
    api.patch.mockImplementation(async (_, patch) => ({ data: {
      id: 'chat', agentProfileId: patch.agent_profile_id ?? chat.current.agentProfileId,
      sessionProfile: patch.session_profile ?? chat.current.sessionProfile
    } }))
    const root = document.createElement('div')
    const app = createApp(VoicePanel).use(pinia).component('QBtn', { render: () => null })
    try {
      app.mount(root)
      for (const field of ['agent-mode', 'model', 'reasoning']) {
        root.querySelector(`.voice-settings .composer-${field}`).click()
        await chat.sessionSettingsPromise
        await nextTick()
      }
      expect(api.patch).toHaveBeenLastCalledWith('/sessions/chat', {
        session_profile: { agentModels: { next: { modelId: 'model', reasoningEffort: 'high' } } }
      }, { params: { voice_connection_id: 'connection' } })
      expect([chat.current.agentProfileId, chat.runAgentProfileId, chat.activeAgentProfileId, voice.active])
        .toEqual(['next', 'work', 'draft', true])
    } finally { voice.disposeLocal(); app.unmount() }
  })

  it('filters brief voice phases without leaving the orb stuck on speaking', async () => {
    const pinia = createPinia()
    const voice = useVoiceStore(pinia)
    useChatStore(pinia).current = { id: 'chat', messages: [] }
    voice.$patch({ sessionId: 'chat', phase: 'listening' })
    const root = document.createElement('div')
    const app = createApp(VoicePanel).use(pinia).component('QBtn', { render: () => null })
    const phase = async (value, ms = 0) => {
      voice.phase = value
      await nextTick()
      await vi.advanceTimersByTimeAsync(ms)
      return root.querySelector('[role="status"]').textContent
    }
    try {
      app.mount(root)
      expect([
        await phase('speaking'), await phase('listening', 100), await phase('thinking', 399),
        await phase('thinking', 1), await phase('listening', 100), await phase('listening', 60)
      ]).toEqual(['MatoLoop spricht', 'MatoLoop spricht', 'Ich höre zu', 'Ich denke nach', 'Ich denke nach', 'Ich höre zu'])
    } finally { voice.disposeLocal(); app.unmount() }
  })

  it('keeps the transport open until hangup on the last acknowledged session and ignores stale focus', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    const chat = useChatStore(), voice = useVoiceStore()
    chat.current = { id: 'chat', messages: [] }
    api.post.mockResolvedValue({ data: { connectionId: 'connection', sdpAnswer: 'answer' } })
    await voice.start('chat')
    peer.connectionState = 'connected'
    peer.onconnectionstatechange()
    const control = event => socket.onmessage({ data: JSON.stringify(event) })
    control({ phase: 'listening' })
    const root = document.createElement('div')
    const app = createApp(VoicePanel).use(pinia).component('QBtn', { template: '<button />' })
    try {
      app.mount(root)
      root.querySelector('[aria-label="Fokusmodus"]').click()
      expect(socket.send).toHaveBeenLastCalledWith(JSON.stringify({ type: 'focus', enabled: true }))
      control({ type: 'control.error', message: 'Nicht verfügbar.' })
      expect(voice.focus).toBe(false)
      control({ type: 'focus', enabled: true })
      voice.switchSession('next')
      voice.switchSession('last')
      chat.current = null
      await nextTick()
      control({ type: 'session.changed', sessionId: 'next' })
      expect(socket.send).toHaveBeenLastCalledWith(JSON.stringify({ type: 'session.switch', sessionId: 'last' }))
      control({ type: 'session.changed', sessionId: 'last' })
      expect([voice.focus, track.enabled]).toEqual([true, true])
      expect(socket.close).not.toHaveBeenCalled()
      await voice.end()
      control({ type: 'focus', enabled: true })
      expect(voice.focus).toBe(false)
      expect(api.delete).toHaveBeenLastCalledWith('/sessions/last/voice/connection')
    } finally { voice.disposeLocal(); app.unmount() }
  })

  it('starts internal PCM natively and restores CarPlay without the web microphone', async () => {
    native.stop.mockClear()
    native.prepare.mockClear()
    platform.mobile = true
    const pinia = createPinia()
    setActivePinia(pinia)
    const app = createApp(VoicePanel).use(pinia).component('QBtn', { render: () => null })
    const voice = useVoiceStore()
    useProviderStore().$patch({ modelDefaults: { realtimeModelId: 'voice' },
      models: [{ id: 'voice', providerId: 'p' }],
      providers: [{ id: 'p', adapterType: 'internal-realtime' }] })
    api.post.mockResolvedValueOnce({ data: { connectionId: 'live', transport: 'pcm' } })
    const dispose = observeNativeVoice(voice, { currentRoute: { value: { name: 'chat' } } })
    const listeners = Object.fromEntries(native.addListener.mock.calls)
    try {
      await voice.start('home')
      expect(native.prepare).toHaveBeenCalledWith({ sessionId: 'home', attemptId: expect.any(String), webrtc: false })
      expect(native.start).toHaveBeenCalledWith({ sessionId: 'home', attemptId: expect.any(String), connectionId: 'live', controlPath: '/api/sessions/home/voice/live/control' })
      expect(navigator.mediaDevices.getUserMedia).not.toHaveBeenCalled()
      listeners.control({ connectionId: 'live', phase: 'listening' })
      voice.interrupt()
      expect(native.send).toHaveBeenCalledWith({ connectionId: 'live', message: { type: 'interrupt' } })
      await voice.end()
      expect(native.stop).toHaveBeenCalledOnce()
      native.state.mockResolvedValueOnce({ active: true, sessionId: 'car', connectionId: 'car-call', carplay: true, muted: true, focus: true })
      document.dispatchEvent(new Event('visibilitychange'))
      await vi.waitFor(() => expect([voice.sessionId, voice.muted, voice.focus]).toEqual(['car', true, true]))
      useChatStore().current = { id: 'car', messages: [] }
      const root = document.createElement('div')
      app.mount(root)
      expect(root.querySelector('.voice-settings')).not.toBeNull()
      voice.switchSession('authorized')
      expect(native.send).toHaveBeenLastCalledWith({ connectionId: 'car-call', message: { type: 'session.switch', sessionId: 'authorized' } })
      expect(voice.sessionId).toBe('car')
      listeners.control({ connectionId: 'car-call', type: 'session.changed', sessionId: 'authorized' })
      expect([voice.phase, voice.sessionId]).toEqual(['listening', 'authorized'])
      listeners.ended({ connectionId: 'car-call' })
      await vi.waitFor(() => expect(voice.active).toBe(false))
    } finally { app.unmount(); dispose(); voice.disposeLocal() }
  })

  it('negotiates external iOS audio without a WebKit microphone and leaves the native call running while hidden', async () => {
    platform.mobile = true
    setActivePinia(createPinia())
    useProviderStore().$patch({ modelDefaults: { realtimeModelId: 'voice' },
      models: [{ id: 'voice', providerId: 'p', capabilities: ['realtime_audio'] }],
      providers: [{ id: 'p', adapterType: 'openai-compatible' }] })
    const voice = useVoiceStore(), chat = useChatStore()
    chat.current = { id: 'chat', messages: [] }
    const refresh = vi.spyOn(chat, 'refreshSession').mockResolvedValue()
    native.prepare.mockResolvedValueOnce({ sdpOffer: 'native offer' })
    native.stop.mockClear()
    api.post.mockResolvedValueOnce({ data: { connectionId: 'live', sdpAnswer: 'answer' } })
    const dispose = observeNativeVoice(voice, { currentRoute: { value: { name: 'chat' } } })
    const { control } = Object.fromEntries(native.addListener.mock.calls)
    const hidden = vi.spyOn(document, 'hidden', 'get')
    try {
      await voice.start('chat')
      const { attemptId } = native.prepare.mock.lastCall[0]
      expect(native.prepare).toHaveBeenLastCalledWith({ sessionId: 'chat', attemptId, webrtc: true })
      expect(api.post).toHaveBeenLastCalledWith('/sessions/chat/voice', { sdp_offer: 'native offer' }, expect.anything())
      expect(native.start).toHaveBeenLastCalledWith({ sessionId: 'chat', attemptId, connectionId: 'live',
        controlPath: '/api/sessions/chat/voice/live/control', sdpAnswer: 'answer' })
      expect(navigator.mediaDevices.getUserMedia).not.toHaveBeenCalled()
      control({ connectionId: 'live', phase: 'listening' })
      control({ connectionId: 'live', type: 'preferences.changed', sessionId: 'chat' })
      expect(refresh).toHaveBeenCalledWith('chat')
      voice.toggleMute()
      expect(native.setMuted).toHaveBeenCalledWith({ connectionId: 'live', muted: true })
      hidden.mockReturnValue(true)
      document.dispatchEvent(new Event('visibilitychange'))
      expect(native.stop).not.toHaveBeenCalled()
      voice.disposeLocal()
      expect(native.stop).toHaveBeenCalledWith({ attemptId, connectionId: 'live' })
    } finally {
      hidden.mockRestore()
      dispose()
      voice.disposeLocal()
    }
  })

  it('cancels the pending native peer and ignores a late offer after hangup', async () => {
    platform.mobile = true
    setActivePinia(createPinia())
    const voice = useVoiceStore()
    let resolve
    native.prepare.mockReturnValueOnce(new Promise(done => { resolve = done }))
    api.post.mockClear()
    const pending = voice.start('chat')
    await voice.end()
    resolve({ sdpOffer: 'late' })
    await pending
    expect(native.stop).toHaveBeenLastCalledWith({ attemptId: native.prepare.mock.lastCall[0].attemptId })
    expect(api.post).not.toHaveBeenCalled()
  })

  it('keeps the microphone disabled until both WebRTC and backend initialization are ready', async () => {
    await client.start('session')
    expect(navigator.wakeLock.request).toHaveBeenCalledWith('screen')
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

  it.each(['unsupported', 'denied', 'released'])('keeps voice usable when the screen wake lock is %s', async (state) => {
    if (state === 'unsupported') delete navigator.wakeLock
    if (state === 'denied') navigator.wakeLock.request.mockRejectedValue(new DOMException('Denied', 'NotAllowedError'))
    await client.start('session')
    if (state === 'released') wakeLock.dispatchEvent(new Event('release'))
    peer.connectionState = 'connected'
    peer.onconnectionstatechange()
    socket.onmessage({ data: JSON.stringify({ phase: 'listening' }) })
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
