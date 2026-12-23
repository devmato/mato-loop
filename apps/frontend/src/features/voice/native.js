import { Capacitor, registerPlugin } from '@capacitor/core'
import { useProviderStore } from 'stores/providers'

const plugin = Capacitor.isPluginAvailable('MatoVoice') ? registerPlugin('MatoVoice') : null

// Match the server's first executable default, without opening WebKit's microphone for PCM.
export function nativePcmAvailable() {
  if (!plugin) return false
  const providers = useProviderStore()
  const id = providers.modelDefaults.realtimeModelId || providers.capabilityOptions('realtime_audio')[0]?.value
  const model = (providers.availableModels || providers.models).find(item => item.id === id)
  return (providers.availableProviders || providers.providers).some(provider =>
    provider.id === model?.providerId && provider.adapterType === 'internal-realtime')
}

export function createNativeVoiceClient({ negotiate, onError }) {
  const abort = new AbortController()
  let attached = !negotiate // A restored call already owns the native transport.
  return {
    async start(sessionId) {
      const { connectionId, transport } = await negotiate(sessionId, {}, abort.signal)
      if (abort.signal.aborted) return
      if (transport !== 'pcm') return onError('voice.bindingChanged')
      attached = true
      try {
        await plugin.start({ sessionId, connectionId, controlPath: `/api/sessions/${sessionId}/voice/${connectionId}/control` })
      } catch (error) {
        attached = false
        onError(['voice.busy', 'voice.microphoneDenied', 'voice.microphoneFailed'].includes(error?.message)
          ? error.message : 'voice.startFailed')
      }
    },
    send: message => plugin.send({ message }),
    mute: muted => plugin.setMuted({ muted }).catch(() => onError('voice.microphoneFailed')),
    interrupt: () => plugin.send({ message: { type: 'interrupt' } }).catch(() => onError('voice.connectionLost')),
    close() {
      abort.abort()
      if (attached) void plugin.stop().catch(() => {})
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
  document.addEventListener('visibilitychange', restore)
  void restore()
  return () => {
    disposed = true
    document.removeEventListener('visibilitychange', restore)
    for (const handle of handles) void handle.then(listener => listener.remove()).catch(() => {})
  }
}
