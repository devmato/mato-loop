import { Capacitor, registerPlugin } from '@capacitor/core'
import { randomUuid } from 'src/utils/random-id'

export const voicePlugin = Capacitor.isPluginAvailable('MatoVoice') ? registerPlugin('MatoVoice') : null

export function createNativeCapture(maxDurationMs, onEnded) {
  if (!voicePlugin) throw new Error('recorder.failed')
  const recordingId = randomUuid()
  let listener, cancelled = false

  function detach() {
    if (listener) void listener.remove().catch(() => {})
    listener = null
  }

  async function cancel() {
    cancelled = true
    detach()
    await voicePlugin.cancelRecording({ recordingId }).catch(() => {})
  }

  return {
    async start() {
      listener = await voicePlugin.addListener('recordingEnded', event => {
        if (event.recordingId === recordingId) onEnded(event.reason)
      })
      if (cancelled) return detach()
      await voicePlugin.startRecording({ recordingId, maxDurationMs })
    },
    async stop() {
      detach()
      try {
        await voicePlugin.stopRecording({ recordingId })
        const chunks = []
        let size = 0
        while (!cancelled) {
          const { pcmBase64, done } = await voicePlugin.readRecording({ recordingId })
          if (cancelled) return null
          if (typeof pcmBase64 !== 'string' || typeof done !== 'boolean') throw new Error('recorder.invalid')
          const data = atob(pcmBase64)
          size += data.length
          if (data.length % 2 || size > maxDurationMs * 32 || (!data.length && !done)) throw new Error('recorder.invalid')
          const bytes = new Uint8Array(data.length)
          for (let i = 0; i < data.length; i++) bytes[i] = data.charCodeAt(i)
          chunks.push(bytes)
          if (done) {
            if (!size) throw new Error('recorder.empty')
            return new Blob(chunks)
          }
        }
        return null
      } catch (error) {
        if (cancelled) return null
        await cancel()
        throw error
      }
    },
    cancel
  }
}
