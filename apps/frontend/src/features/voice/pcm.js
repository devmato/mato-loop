import captureModule from './pcm-capture.worklet.js?url&no-inline'

const PLAYBACK_RATE = 24_000
const MAX_PLAYBACK_SECONDS = 30
const MAX_PLAYBACK_NODES = 2048

export function preparePcmAudio() {
  const AudioContext = window.AudioContext || window.webkitAudioContext
  if (!AudioContext) return null
  let context
  try {
    context = new AudioContext()
    // Unlock playback inside the user gesture, before microphone permission or signaling.
    const resumed = context.resume().then(() => true, () => false)
    let closed = false
    return {
      context,
      resumed,
      close() {
        if (closed) return
        closed = true
        void context.close().catch(() => {})
      }
    }
  } catch {
    if (context) void context.close().catch(() => {})
    return null
  }
}

export function createPcmTransport(audio, { onMicFrame, onPlaybackDone, onError, playbackAnalyser }) {
  const { context } = audio
  const playback = new Set()
  let closed = false, capturing = false, epoch = 0, source, capture
  let nextStart = 0, pendingPlaybackId, doneTimer

  function acknowledgeWhenDrained() {
    if (!pendingPlaybackId || playback.size || doneTimer != null) return
    // `ended` tracks graph rendering, not the samples still buffered by the output device.
    const delay = Math.max(0, nextStart - context.currentTime)
      + (nextStart ? (context.baseLatency || 0) + (context.outputLatency || 0.025) : 0)
    doneTimer = setTimeout(() => {
      doneTimer = undefined
      if (closed || !pendingPlaybackId || playback.size) return
      const id = pendingPlaybackId
      pendingPlaybackId = undefined
      onPlaybackDone(id)
    }, Math.ceil(delay * 1000))
  }

  function clear() {
    clearTimeout(doneTimer)
    doneTimer = undefined
    pendingPlaybackId = undefined
    nextStart = 0
    for (const node of playback) {
      node.onended = null
      node.stop()
      node.disconnect()
    }
    playback.clear()
  }

  return {
    async start(stream) {
      if (!await audio.resumed || closed) return false
      await context.audioWorklet.addModule(captureModule)
      if (closed) return false
      capture = new AudioWorkletNode(context, 'voice-pcm-capture', { channelCount: 1, channelCountMode: 'explicit' })
      capture.onprocessorerror = () => onError('voice.microphoneFailed')
      capture.port.onmessage = ({ data }) => {
        if (closed) return
        // Return a worklet credit even if this frame was invalidated by mute or dropped by the socket limit.
        capture.port.postMessage({ credit: true })
        if (capturing && data.epoch === epoch) onMicFrame(data.buffer)
      }
      source = context.createMediaStreamSource(stream)
      // The worklet leaves its output silent: never monitor the local mic.
      source.connect(capture)
      capture.connect(context.destination)
      return true
    },
    setCapturing(enabled) {
      if (enabled === capturing) return
      capturing = enabled
      epoch += 1
      capture?.port.postMessage({ epoch: enabled ? epoch : 0 })
    },
    play(data) {
      if (!(data instanceof ArrayBuffer) || !data.byteLength || data.byteLength % 2 !== 0) {
        onError('voice.protocolError')
        return
      }
      const pcm = new DataView(data)
      const now = context.currentTime
      const when = nextStart > now ? nextStart : now + 0.04
      const sampleCount = pcm.byteLength / 2
      if (playback.size >= MAX_PLAYBACK_NODES || when - now + sampleCount / PLAYBACK_RATE > MAX_PLAYBACK_SECONDS) {
        // WebSocket has no receive-side flow control. Fail rather than silently skip spoken audio and ACK it.
        onError('voice.playbackOverflow')
        return
      }
      const buffer = context.createBuffer(1, sampleCount, PLAYBACK_RATE)
      const samples = buffer.getChannelData(0)
      for (let i = 0; i < samples.length; i++) samples[i] = pcm.getInt16(i * 2, true) / 32768
      const node = context.createBufferSource()
      node.buffer = buffer
      node.connect(context.destination)
      if (playbackAnalyser) node.connect(playbackAnalyser)
      node.onended = () => {
        if (!playback.delete(node)) return
        node.disconnect()
        acknowledgeWhenDrained()
      }
      node.start(when)
      playback.add(node)
      nextStart = when + buffer.duration
      return when
    },
    hasRendered(when) {
      // Prefer the device output clock. Without it, only the graph render position is observable.
      return when != null && context.state === 'running'
        && (context.getOutputTimestamp?.().contextTime ?? context.currentTime) > when
    },
    clear,
    done(id) {
      pendingPlaybackId = id
      acknowledgeWhenDrained()
    },
    close() {
      closed = true
      capturing = false
      clear()
      source?.disconnect()
      capture?.disconnect()
      capture?.port.close()
      audio.close()
    }
  }
}
