import { createScreenWakeLock } from 'src/shared/screen-wake-lock'
import { createPcmTransport, preparePcmAudio } from './pcm'

const MAX_MIC_BUFFER_BYTES = 8_000 // 250 ms of 16 kHz PCM16.

function createMicMeter(context, stream, onLevel) {
  if (!context?.createAnalyser || !onLevel || window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches) return
  try {
    const analyser = context.createAnalyser()
    analyser.fftSize = 1024
    const samples = new Float32Array(analyser.fftSize)
    const source = context.createMediaStreamSource(stream)
    source.connect(analyser) // Local analysis only. Never connect this branch to the speakers.
    let timer
    const sample = () => {
      analyser.getFloatTimeDomainData(samples)
      let sum = 0
      for (const value of samples) sum += value * value
      const rms = Math.sqrt(sum / samples.length)
      onLevel(Math.min(1, Math.max(0, rms - 0.006) * 8))
    }
    return {
      listen(enabled) {
        if (enabled) timer ??= setInterval(sample, 50)
        else if (timer != null) { clearInterval(timer); timer = null; onLevel(0) }
      },
      close() { clearInterval(timer); source.disconnect() }
    }
  } catch { /* Optional visualization must not block a call. */ }
}

export function createVoiceClient({ negotiate, onPhase, onControl, onError, onClose, onLevel, onWakeLock = () => {} }) {
  let peer = null, stream = null, channel = null, control = null, timer = null, startup = null
  const wakeLock = createScreenWakeLock(onWakeLock)
  let closed = false, ready = false, muted = false, connected = false
  let phase = 'starting'
  const abort = new AbortController()
  let audio, pcmAudio, pcm, meter

  function updateMicrophone() {
    const enabled = !closed && ready && connected && !muted
    for (const track of stream?.getAudioTracks() || []) track.enabled = enabled
    pcm?.setCapturing(enabled)
    meter?.listen(enabled && phase === 'listening')
  }
  function sendControl(text) {
    if (control?.readyState === WebSocket.OPEN) control.send(text)
  }
  function closePeer() {
    if (peer) peer.onconnectionstatechange = peer.ontrack = null
    if (channel) channel.onclose = null
    channel?.close()
    peer?.close()
    channel = peer = null
    connected = false
  }
  function updatePhase() {
    updateMicrophone()
    if (ready && connected) clearTimeout(startup)
    onPhase(ready && connected ? phase : 'starting')
  }
  function fail(code) {
    if (closed) return
    close()
    onError(code)
  }
  function hidden() {
    if (document.hidden) { close(); onClose() }
  }
  function pagehide() { close(); onClose() }
  function close() {
    if (closed) return
    closed = true
    abort.abort()
    clearInterval(timer)
    clearTimeout(startup)
    wakeLock.release()
    meter?.close()
    for (const track of stream?.getTracks() || []) track.stop()
    if (audio) {
      audio.pause()
      audio.srcObject = null
    }
    pcm?.close()
    pcmAudio?.close()
    closePeer()
    control?.close()
    document.removeEventListener('visibilitychange', hidden)
    window.removeEventListener('pagehide', pagehide)
  }
  return {
    close,
    mute(value) { muted = value; updateMicrophone() },
    interrupt() { sendControl('interrupt') },
    async start(sessionId, preparedAudio) {
      pcmAudio = preparedAudio
      if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
        fail('voice.browserUnsupported')
        return
      }
      if (preparedAudio === undefined) pcmAudio = preparePcmAudio()
      const supportsPcm = Boolean(pcmAudio?.context.audioWorklet && window.AudioWorkletNode)
      if (!window.RTCPeerConnection && !supportsPcm) {
        fail('voice.browserUnsupported')
        return
      }
      document.addEventListener('visibilitychange', hidden)
      window.addEventListener('pagehide', pagehide)
      try {
        stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true }, video: false })
        if (closed) { for (const track of stream.getTracks()) track.stop(); return }
        for (const track of stream.getAudioTracks()) {
          track.enabled = false
          track.onended = () => fail('voice.microphoneFailed')
        }
        void wakeLock.request()
        const payload = {}
        if (window.RTCPeerConnection) {
          peer = new RTCPeerConnection()
          channel = peer.createDataChannel('oai-events')
          for (const track of stream.getAudioTracks()) peer.addTrack(track, stream)
          // The backend owns transcripts, instructions and tools; never dispatch browser tool events.
          const offer = await peer.createOffer()
          if (closed) return
          await peer.setLocalDescription(offer)
          if (closed) return
          payload.sdp_offer = offer.sdp
        }
        const result = await negotiate(sessionId, payload, abort.signal)
        if (closed) return
        meter = createMicMeter(pcmAudio?.context, stream, onLevel)
        startup = setTimeout(() => fail('voice.startFailed'), 45_000)
        if (result.transport === 'pcm') {
          closePeer()
          if (!supportsPcm) {
            fail('voice.browserUnsupported')
            return
          }
          pcm = createPcmTransport(pcmAudio, {
            onMicFrame: (frame) => {
              // Keep capture live without piling up obsolete microphone audio on a slow connection.
              if (!closed && control?.readyState === WebSocket.OPEN
                && control.bufferedAmount + frame.byteLength <= MAX_MIC_BUFFER_BYTES) control.send(frame)
            },
            onPlaybackDone: (id) => sendControl(`playback_done:${id}`),
            onError: fail
          })
          if (!await pcm.start(stream)) {
            if (!closed) fail('voice.playbackFailed')
            return
          }
        } else {
          if (!meter) pcmAudio?.close()
          if (!peer) { fail('voice.browserUnsupported'); return }
          audio = new Audio()
          audio.autoplay = true
          audio.setAttribute('playsinline', '')
          peer.ontrack = (event) => {
            if (closed) return
            audio.srcObject = event.streams[0] || new MediaStream([event.track])
            void audio.play().catch(() => fail('voice.playbackFailed'))
          }
          peer.onconnectionstatechange = () => {
            if (closed) return
            connected = peer.connectionState === 'connected'
            updateMicrophone()
            if (connected && ready) updatePhase()
            if (['failed', 'disconnected', 'closed'].includes(peer.connectionState)) fail('voice.connectionLost')
          }
          channel.onclose = () => { if (!closed) fail('voice.connectionLost') }
          await peer.setRemoteDescription({ type: 'answer', sdp: result.sdpAnswer })
        }
        if (closed) return
        const url = new URL(`sessions/${sessionId}/voice/${result.connectionId}/control`, new URL('/api/', window.location.href))
        url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
        control = new WebSocket(url)
        if (pcm) control.binaryType = 'arraybuffer'
        control.onopen = () => {
          if (closed) return
          sendControl('heartbeat')
          timer = setInterval(() => sendControl('heartbeat'), 5000)
          if (pcm) {
            connected = true
            updatePhase()
          }
        }
        control.onmessage = ({ data }) => {
          if (closed) return
          if (pcm && typeof data !== 'string') {
            try { pcm.play(data) } catch { fail('voice.playbackFailed') }
            return
          }
          let state
          try {
            state = JSON.parse(data)
            if (!state || typeof state !== 'object' || Array.isArray(state)) throw new Error('Invalid control frame')
          } catch { fail('voice.protocolError'); return }
          if (pcm && state.audio === 'clear') { pcm.clear(); return }
          if (pcm && state.audio === 'done') {
            if (typeof state.playbackId !== 'string' || !/^[0-9a-f]{32}$/.test(state.playbackId)) {
              fail('voice.protocolError')
            } else pcm.done(state.playbackId)
            return
          }
          onControl(state)
          if (state.errorCode) { fail(state.errorCode); return }
          if (state.phase === 'ended' || state.phase === 'closing') { close(); onClose(); return }
          if (state.phase) {
            phase = state.phase
            ready = phase !== 'starting'
            updatePhase()
          }
        }
        control.onerror = () => fail('voice.connectionLost')
        control.onclose = () => { if (!closed) fail('voice.connectionLost') }
      } catch (error) {
        if (closed) return
        if (error?.isAxiosError) { close(); throw error }
        fail(error?.name === 'NotAllowedError' ? 'voice.microphoneDenied' : 'voice.microphoneFailed')
      }
    }
  }
}
