import { voicePlugin as plugin } from 'src/mobile/voice'
import { mobile } from 'src/mobile/client'
import { randomUuid } from 'src/utils/random-id'
import { useProviderStore } from 'stores/providers'

export function nativeVoiceAvailable() {
  return mobile && Boolean(plugin)
}

// Skip peer creation for PCM. The server still selects the actual transport.
function pcmDefault() {
  const providers = useProviderStore()
  const id = providers.modelDefaults.realtimeModelId || providers.capabilityOptions('realtime_audio')[0]?.value
  const model = (providers.availableModels || providers.models).find(item => item.id === id)
  return model?.voiceTransport === 'pcm' || (providers.availableProviders || providers.providers).some(provider =>
    provider.id === model?.providerId && provider.adapterType === 'internal-realtime')
}

export function createNativeVoiceClient({ negotiate, onError, connectionId }) {
  const abort = new AbortController()
  let attemptId
  return {
    async start(sessionId) {
      attemptId = randomUuid()
      try {
        const { sdpOffer } = await plugin.prepare({ sessionId, attemptId, webrtc: !pcmDefault() })
        if (abort.signal.aborted) return
        const result = await negotiate(sessionId, sdpOffer ? { sdp_offer: sdpOffer } : {}, abort.signal)
        if (abort.signal.aborted) return
        connectionId = result.connectionId
        const pcm = result.transport === 'pcm'
        if (!pcm && (!sdpOffer || !result.sdpAnswer || (result.transport && result.transport !== 'webrtc'))) {
          return onError('voice.bindingChanged')
        }
        await plugin.start({ sessionId, attemptId, connectionId, ...(pcm ? {} : { sdpAnswer: result.sdpAnswer }),
          controlPath: `/api/sessions/${sessionId}/voice/${connectionId}/control` })
      } catch (error) {
        if (abort.signal.aborted) return
        if (error?.isAxiosError) throw error
        onError(['voice.busy', 'voice.microphoneDenied', 'voice.microphoneFailed'].includes(error?.message)
          ? error.message : 'voice.startFailed')
      }
    },
    send: message => plugin.send({ connectionId, message }),
    mute: muted => plugin.setMuted({ connectionId, muted }).catch(() => onError('voice.microphoneFailed')),
    interrupt: () => plugin.send({ connectionId, message: { type: 'interrupt' } }).catch(() => onError('voice.connectionLost')),
    close() {
      abort.abort()
      if (attemptId || connectionId) void plugin.stop({ attemptId, connectionId }).catch(() => {})
    }
  }
}

// CarPlay can start a call before the web view exists or while it is suspended.
export function observeNativeVoice(voice, router) {
  if (!plugin) return
  let disposed = false, revision = 0
  function showCall() {
    // Inside chat, ChatPage already tracks the active voice session.
    if (!document.hidden && router.currentRoute.value.name !== 'chat') {
      void router.push({ name: 'chat', query: { session: voice.sessionId } })
    }
  }
  async function restore() {
    if (document.hidden || (voice.active && !voice.native) || voice.phase === 'closing') return
    const generation = voice.generation, request = ++revision
    const state = await plugin.state().catch(() => null)
    if (!state || disposed || request !== revision || generation !== voice.generation) return
    if (!state.active) {
      if (voice.native && voice.phase !== 'starting') void voice.end()
      return
    }
    if (!state.sessionId || !state.connectionId) return
    voice.restoreNative(state)
    showCall()
  }
  function visibilityChanged() {
    revision++
    void restore()
  }
  const handles = [
    plugin.addListener('control', event => {
      if (disposed || voice.phase === 'closing') return
      if (!voice.active) { void restore(); return }
      if (!voice.native || (event.connectionId && event.connectionId !== voice.connectionId)) return
      revision++
      voice.receiveControl(event)
      if (event.type === 'session.changed') showCall()
    }),
    plugin.addListener('ended', event => {
      if (disposed || (voice.active && event?.connectionId && event.connectionId !== voice.connectionId)) return
      revision++
      if (voice.native) void voice.end()
    })
  ]
  document.addEventListener('visibilitychange', visibilityChanged)
  void restore()
  return () => {
    disposed = true
    document.removeEventListener('visibilitychange', visibilityChanged)
    for (const handle of handles) void handle.then(listener => listener.remove()).catch(() => {})
  }
}
