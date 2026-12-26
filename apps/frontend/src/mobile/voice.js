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
      const { wavBase64 } = await voicePlugin.stopRecording({ recordingId }).catch(async error => {
        await cancel()
        throw error
      })
      if (!wavBase64) throw new Error('recorder.empty')
      const data = atob(wavBase64)
      const bytes = new Uint8Array(data.length)
      for (let i = 0; i < data.length; i++) bytes[i] = data.charCodeAt(i)
      return bytes
    },
    cancel
  }
}
