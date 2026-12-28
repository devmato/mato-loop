import { onBeforeUnmount, ref } from 'vue'
import { isPwaUpdateReload } from 'src/app/pwa-update'
import { mobile } from 'src/mobile/client'
import { createNativeCapture } from 'src/mobile/voice'
import { createScreenWakeLock } from 'src/shared/screen-wake-lock'
import { apiErrorMessage } from 'src/utils/api-errors'

const TARGET_SAMPLE_RATE = 16_000
export const MAX_RECORDING_DURATION_MS = 5 * 60 * 1000

function resample(samples, inputSampleRate, outputSampleRate) {
  if (inputSampleRate === outputSampleRate) return samples
  const outputLength = Math.max(1, Math.round(samples.length * outputSampleRate / inputSampleRate))
  const output = new Float32Array(outputLength)
  const ratio = inputSampleRate / outputSampleRate
  for (let index = 0; index < outputLength; index += 1) {
    const position = index * ratio
    const left = Math.floor(position)
    const right = Math.min(left + 1, samples.length - 1)
    const fraction = position - left
    output[index] = samples[left] + (samples[right] - samples[left]) * fraction
  }
  return output
}

function pcmWavHeader(byteLength, outputSampleRate = TARGET_SAMPLE_RATE) {
  const view = new DataView(new ArrayBuffer(44))
  const writeText = (offset, value) => {
    for (let index = 0; index < value.length; index += 1) {
      view.setUint8(offset + index, value.charCodeAt(index))
    }
  }
  writeText(0, 'RIFF')
  view.setUint32(4, 36 + byteLength, true)
  writeText(8, 'WAVE')
  writeText(12, 'fmt ')
  view.setUint32(16, 16, true)
  view.setUint16(20, 1, true)
  view.setUint16(22, 1, true)
  view.setUint32(24, outputSampleRate, true)
  view.setUint32(28, outputSampleRate * 2, true)
  view.setUint16(32, 2, true)
  view.setUint16(34, 16, true)
  writeText(36, 'data')
  view.setUint32(40, byteLength, true)
  return new Uint8Array(view.buffer)
}

export function encodePcmWav(samples, inputSampleRate, outputSampleRate = TARGET_SAMPLE_RATE) {
  if (!(samples instanceof Float32Array) || samples.length === 0) {
    throw new Error('recorder.empty')
  }
  if (!Number.isFinite(inputSampleRate) || inputSampleRate <= 0) {
    throw new Error('recorder.invalidSampleRate')
  }
  const pcm = resample(samples, inputSampleRate, outputSampleRate)
  const buffer = new ArrayBuffer(44 + pcm.length * 2)
  new Uint8Array(buffer).set(pcmWavHeader(pcm.length * 2, outputSampleRate))
  const view = new DataView(buffer)
  for (let index = 0; index < pcm.length; index += 1) {
    const value = Math.max(-1, Math.min(1, pcm[index]))
    view.setInt16(44 + index * 2, value < 0 ? value * 0x8000 : value * 0x7fff, true)
  }
  return buffer
}

export function createAudioContext(AudioContextClass) {
  try {
    return new AudioContextClass({ sampleRate: TARGET_SAMPLE_RATE })
  } catch (error) {
    if (error?.name !== 'NotSupportedError') throw error
    return new AudioContextClass()
  }
}

export function recorderErrorMessage(error) {
  if (mobile) {
    const denied = error?.message === 'recorder.denied' || error?.code === 'recorder.denied'
    return apiErrorMessage({ code: denied ? 'voice.microphoneDenied' : 'voice.microphoneFailed' })
  }
  if (typeof navigator === 'undefined' || !navigator.mediaDevices?.getUserMedia) {
    return 'Dieser Browser unterstützt keine Mikrofonaufnahme.'
  }
  if (['NotAllowedError', 'SecurityError'].includes(error?.name)) {
    if (globalThis.window?.matoDesktop?.nativeMicrophone) return apiErrorMessage({ code: 'voice.microphoneDenied' })
    return 'Der Mikrofonzugriff wurde nicht erlaubt. Prüfe die Browserberechtigung.'
  }
  if (['NotFoundError', 'DevicesNotFoundError'].includes(error?.name)) {
    return 'Es wurde kein verfügbares Mikrofon gefunden.'
  }
  if (['NotReadableError', 'TrackStartError'].includes(error?.name)) {
    return 'Das Mikrofon wird bereits verwendet oder konnte nicht geöffnet werden.'
  }
  return 'Die Mikrofonaufnahme konnte nicht gestartet werden.'
}

function createWebCapture(maxDurationMs, onEnded, {
  mediaDevices = globalThis.navigator?.mediaDevices,
  AudioContextClass = globalThis.window?.AudioContext || globalThis.window?.webkitAudioContext
}) {
  if (!mediaDevices?.getUserMedia || !AudioContextClass) throw new Error('recorder.unsupported')
  let stream, context, source, processor, silentGain
  let closed = false
  let sampleCount = 0
  const chunks = []

  async function close() {
    closed = true
    if (processor) processor.onaudioprocess = null
    for (const node of [processor, source, silentGain]) {
      try {
        node?.disconnect()
      } catch {
        // Already disconnected Web Audio nodes need no further handling.
      }
    }
    stream?.getTracks().forEach((track) => track.stop())
    if (context && context.state !== 'closed') await context.close().catch(() => {})
  }

  async function start() {
    stream = await mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true }
    })
    if (closed) return close()
    context = createAudioContext(AudioContextClass)
    await context.resume()
    if (closed) return

    source = context.createMediaStreamSource(stream)
    processor = context.createScriptProcessor(4096, source.channelCount || 1, 1)
    silentGain = context.createGain()
    silentGain.gain.value = 0
    const maxSamples = Math.floor(context.sampleRate * maxDurationMs / 1000)
    processor.onaudioprocess = ({ inputBuffer }) => {
      if (closed) return
      const length = Math.min(inputBuffer.length, maxSamples - sampleCount)
      const mono = new Float32Array(length)
      for (let channel = 0; channel < inputBuffer.numberOfChannels; channel += 1) {
        const values = inputBuffer.getChannelData(channel)
        for (let index = 0; index < length; index += 1) {
          mono[index] += values[index] / inputBuffer.numberOfChannels
        }
      }
      chunks.push(mono)
      sampleCount += length
      if (sampleCount >= maxSamples) onEnded('limit')
    }
    source.connect(processor)
    processor.connect(silentGain)
    silentGain.connect(context.destination)
  }

  async function stop() {
    await close()
    const samples = new Float32Array(sampleCount)
    let offset = 0
    for (const chunk of chunks) {
      samples.set(chunk, offset)
      offset += chunk.length
    }
    return encodePcmWav(samples, context.sampleRate)
  }

  return { start, stop, cancel: close }
}

export function createAudioRecorder({
  now = () => performance.now(),
  maxDurationMs = MAX_RECORDING_DURATION_MS,
  onAutoStopped = null,
  onAutoStopError = null,
  setTimer = globalThis.setInterval,
  clearTimer = globalThis.clearInterval,
  ...webOptions
} = {}) {
  const starting = ref(false)
  const recording = ref(false)
  const finalizing = ref(false)
  const durationMs = ref(0)
  const limitReached = ref(false)
  let generation = 0
  let disposed = false
  let active = null
  let stoppingPromise = null
  let nativeTransfer = null

  function release(resources) {
    resources.wakeLock.release()
    clearTimer(resources.durationTimer)
  }

  async function stopRecording() {
    if (stoppingPromise) return stoppingPromise
    const resources = active
    if (!recording.value || !resources) return null
    finalizing.value = true
    recording.value = false
    starting.value = false
    active = null
    release(resources)
    durationMs.value = limitReached.value ? maxDurationMs : Math.min(maxDurationMs, now() - resources.startedAt)

    if (mobile) nativeTransfer = resources.capture
    stoppingPromise = (async () => {
      const audio = await resources.capture.stop()
      if (!audio) return null
      const parts = mobile ? [pcmWavHeader(audio.size), audio] : [audio]
      return new File(parts, `sprachnachricht-${new Date().toISOString().replace(/[:.]/g, '-')}.wav`, {
        type: 'audio/wav'
      })
    })()

    try {
      return await stoppingPromise
    } finally {
      stoppingPromise = null
      nativeTransfer = null
      finalizing.value = false
    }
  }

  function autoStop(resources, reason) {
    if (active !== resources) return
    if (!recording.value) {
      // The bridge can deliver an interruption before the start promise settles.
      resources.pendingEnd ??= reason
      return
    }
    if (reason === 'error') {
      void cancelRecording()
      onAutoStopError?.()
      return
    }
    const ownGeneration = generation
    limitReached.value = reason === 'limit'
    void stopRecording().then((file) => {
      if (file && generation === ownGeneration) onAutoStopped?.(file)
    }).catch(() => {
      if (!disposed && generation === ownGeneration) onAutoStopError?.()
    })
  }

  async function startRecording() {
    if (disposed || starting.value || recording.value || stoppingPromise) return false
    const resources = { wakeLock: createScreenWakeLock() }
    const ended = reason => autoStop(resources, reason)
    resources.capture = mobile
      ? createNativeCapture(maxDurationMs, ended)
      : createWebCapture(maxDurationMs, ended, webOptions)

    starting.value = true
    durationMs.value = 0
    limitReached.value = false
    const ownGeneration = ++generation
    active = resources

    try {
      await resources.capture.start()
      if (active !== resources) return false
      resources.startedAt = now()
      recording.value = true
      resources.durationTimer = setTimer(() => {
        if (active !== resources || !recording.value) return
        durationMs.value = Math.min(maxDurationMs, now() - resources.startedAt)
        if (durationMs.value >= maxDurationMs) ended('limit')
      }, 200)
      void resources.wakeLock.request()
      if (resources.pendingEnd) ended(resources.pendingEnd)
      return true
    } catch (error) {
      if (active !== resources) return false
      active = null
      recording.value = false
      release(resources)
      await resources.capture.cancel()
      if (generation !== ownGeneration) return false
      throw error
    } finally {
      if (generation === ownGeneration) starting.value = false
    }
  }

  async function cancelRecording() {
    generation += 1
    const resources = active
    active = null
    starting.value = false
    recording.value = false
    durationMs.value = 0
    limitReached.value = false
    if (resources) {
      release(resources)
      await resources.capture.cancel()
    } else if (nativeTransfer) {
      await nativeTransfer.cancel()
    }
  }

  async function dispose() {
    disposed = true
    // A stop already in progress still belongs to the original draft after unmount.
    if (!stoppingPromise) await cancelRecording()
  }

  return {
    starting,
    recording,
    finalizing,
    durationMs,
    limitReached,
    startRecording,
    stopRecording,
    cancelRecording,
    dispose
  }
}

export function useAudioRecorder(options) {
  const recorder = createAudioRecorder(options)
  const preventUnload = (event) => {
    if (isPwaUpdateReload() || (!recorder.starting.value && !recorder.recording.value && !recorder.finalizing.value)) return
    event.preventDefault()
    event.returnValue = ''
  }
  window.addEventListener('beforeunload', preventUnload)
  onBeforeUnmount(() => {
    window.removeEventListener('beforeunload', preventUnload)
    void recorder.dispose()
  })
  return recorder
}
