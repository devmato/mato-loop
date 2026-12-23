import { createScreenWakeLock } from 'src/shared/screen-wake-lock'
import { createPcmTransport, preparePcmAudio } from './pcm'

const MAX_MIC_BUFFER_BYTES = 8_000 // 250 ms of 16 kHz PCM16.

function validPlaybackId(id) {
  return typeof id === 'string' && /^[0-9a-f]{32}$/.test(id)
}

function createVoiceMeter(context, stream, internal, onLevel) {
  if (!onLevel || window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches) return
  const samples = new Float32Array(1024)
  let source, mic, playback
  if (context?.createAnalyser) {
    try {
      if (internal) {
        playback = context.createAnalyser()
        playback.fftSize = samples.length
      }
      source = context.createMediaStreamSource(stream)
      mic = context.createAnalyser()
      mic.fftSize = samples.length
      source.connect(mic) // Local analysis only. Never connect the mic to the output path.
    } catch { mic = null } // Optional visualization must not block a call.
  }
  let frame, phase, last, level = 0
  function sample(now) {
    const elapsed = Math.max(0, now - last)
    last = now
    const analyser = phase === 'speaking' ? playback : phase === 'listening' ? mic : null
    let target = 0
    if (analyser) {
      analyser.getFloatTimeDomainData(samples)
      let sum = 0
      for (const value of samples) sum += value * value
      target = Math.min(1, Math.max(0, Math.sqrt(sum / samples.length) - 0.006) * 8)
    } else if (phase === 'speaking') {
      // WebRTC playback stays on its native audio element.
      target = .4 + .2 * Math.sin(now / 130) + .1 * Math.sin(now / 83)
    }
    const duration = target > level ? 55 : 260
    level += (target - level) * (1 - Math.exp(-elapsed / duration))
    if (!target && level < .001) level = 0
    onLevel(level)
    frame = analyser || phase === 'speaking' || level ? requestAnimationFrame(sample) : null
  }
  return {
    mic, playback,
    update(next) {
      phase = next
      if (frame == null && (phase === 'speaking' || (phase === 'listening' && mic))) {
        last = performance.now()
        frame = requestAnimationFrame(sample)
      }
    },
    close() {
      if (frame != null) cancelAnimationFrame(frame)
      source?.disconnect()
      onLevel(0)
    }
  }
}

export function createVoiceClient({ negotiate, onPhase, onError, onClose, onLevel, onControl }) {
  let peer = null, stream = null, channel = null, control = null, timer = null, startup = null
  const wakeLock = createScreenWakeLock()
  let closed = false, ready = false, muted = false, connected = false
  let phase = 'starting'
  const abort = new AbortController()
  let audio, receiver, pcmAudio, pcm, meter
  let trace, lastTraceId

  function updateMicrophone() {
    const enabled = !closed && ready && connected && !muted
    for (const track of stream?.getAudioTracks() || []) track.enabled = enabled
    pcm?.setCapturing(enabled)
    meter?.update(enabled ? phase : null)
  }
  function sendControl(text) {
    if (closed || control?.readyState !== WebSocket.OPEN) return false
    control.send(text)
    return true
  }
  function stopTrace() {
    if (!trace) return
    clearInterval(trace.timer)
    trace = null
  }
  function remoteAudioPlaying(since, mediaTime) {
    // A WebRTC track is continuous. Require both advancing playback and a fresh, non-silent source.
    if (!receiver || receiver.track.muted || !receiver.track.enabled) return false
    if (audio.paused || audio.muted || !audio.volume || audio.currentTime <= mediaTime) return false
    return receiver.getSynchronizationSources?.().some(({ timestamp, audioLevel }) =>
      timestamp > since && timestamp <= performance.now() && audioLevel > .006)
  }
  function tracePlayback(id) {
    if (!validPlaybackId(id) || id === lastTraceId) return
    stopTrace()
    lastTraceId = id
    const since = performance.now(), mediaTime = audio?.currentTime
    const timer = setInterval(() => {
      if (performance.now() - since > 15_000) { stopTrace(); return }
      try {
        const started = pcm ? pcm.hasRendered(trace.when) : remoteAudioPlaying(since, mediaTime)
        if (!started) return
        stopTrace()
        sendControl(`playback_started:${id}`)
      } catch { stopTrace() } // Optional diagnostics must never interrupt playback.
    }, 10)
    trace = { id, timer }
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
  function visibilityChanged() {
    // Never finish opening a microphone in the background. An active call keeps its mute state.
    if (document.hidden) {
      if (!ready || !connected) pagehide()
    } else if (ready && connected) {
      sendControl('heartbeat')
      void wakeLock.request()
    }
  }
  function pagehide() { close(); onClose() }
  function close() {
    if (closed) return
    closed = true
    stopTrace()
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
    document.removeEventListener('visibilitychange', visibilityChanged)
    window.removeEventListener('pagehide', pagehide)
  }
  return {
    close,
    send(message) { return sendControl(JSON.stringify(message)) },
    mute(value) { muted = value; updateMicrophone() },
    interrupt() { stopTrace(); sendControl('interrupt') },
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
      document.addEventListener('visibilitychange', visibilityChanged)
      window.addEventListener('pagehide', pagehide)
      try {
        stream = await navigator.mediaDevices.getUserMedia({
          audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: false }, video: false
        })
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
        meter = createVoiceMeter(pcmAudio?.context, stream, result.transport === 'pcm', onLevel)
        startup = setTimeout(() => fail('voice.startFailed'), 45_000)
        if (result.transport === 'pcm') {
          closePeer()
          if (!supportsPcm) {
            fail('voice.browserUnsupported')
            return
          }
          pcm = createPcmTransport(pcmAudio, {
            playbackAnalyser: meter?.playback,
            onMicFrame: (frame) => {
              // Keep capture live without piling up obsolete microphone audio on a slow connection.
              if (!closed && control?.readyState === WebSocket.OPEN
                && control.bufferedAmount + frame.byteLength <= MAX_MIC_BUFFER_BYTES) control.send(frame)
            },
            onPlaybackDone: (id) => {
              if (trace?.id === id) stopTrace()
              sendControl(`playback_done:${id}`)
            },
            onError: fail
          })
          if (!await pcm.start(stream)) {
            if (!closed) fail('voice.playbackFailed')
            return
          }
        } else {
          if (!meter?.mic) pcmAudio?.close()
          if (!peer) { fail('voice.browserUnsupported'); return }
          audio = new Audio()
          audio.autoplay = true
          audio.setAttribute('playsinline', '')
          peer.ontrack = (event) => {
            if (closed) return
            receiver = event.receiver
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
            try {
              const when = pcm.play(data)
              if (trace) trace.when ??= when
            } catch { fail('voice.playbackFailed') }
            return
          }
          let state
          try {
            state = JSON.parse(data)
            if (!state || typeof state !== 'object' || Array.isArray(state)) throw new Error('Invalid control frame')
          } catch { fail('voice.protocolError'); return }
          if (state.type === 'playback.trace') { tracePlayback(state.playbackId); return }
          if (state.audio === 'clear') { stopTrace(); pcm?.clear(); return }
          if (state.audio === 'done') {
            // End of input can precede the first output sample. Keep only the matching scheduled trace until drain.
            if (trace?.when == null || trace.id !== state.playbackId) stopTrace()
            if (pcm && !validPlaybackId(state.playbackId)) fail('voice.protocolError')
            else pcm?.done(state.playbackId)
            return
          }
          if (state.type) onControl?.(state)
          if (state.type === 'control.error') return
          if (state.errorCode) { fail(state.errorCode); return }
          if (state.phase === 'ended' || state.phase === 'closing') { close(); onClose(); return }
          if (state.phase) {
            if (!pcm && state.phase !== 'speaking' && (phase === 'speaking' || state.phase === 'listening')) stopTrace()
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
