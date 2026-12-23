import { defineStore } from 'pinia'
import { toRaw } from 'vue'
import { api } from 'src/boot/axios'
import { notifyError } from 'src/utils/notifications'
import { useChatStore } from 'src/features/chat/store'
import { createVoiceClient } from './client'
import { createNativeVoiceClient, nativePcmAvailable } from './native'

const clients = new WeakMap()
export const voiceViewKey = Symbol('voiceView')

export const useVoiceStore = defineStore('voice', {
  state: () => ({
    sessionId: null, connectionId: null, phase: 'ended', muted: false, generation: 0,
    native: false, carplay: false, focus: false, pendingControl: null, requestedSessionId: null, sessionChange: null
  }),
  getters: {
    active: state => state.phase !== 'ended',
    connected: state => !['starting', 'closing', 'ended'].includes(state.phase)
  },
  actions: {
    async start(sessionId, preparedAudio, onLevel) {
      if (this.active) { preparedAudio?.close(); return }
      const generation = ++this.generation
      this.sessionId = sessionId
      this.phase = 'starting'
      this.muted = false
      this.native = nativePcmAvailable()
      if (this.native) preparedAudio?.close()
      const createClient = this.native ? createNativeVoiceClient : createVoiceClient
      const client = createClient({
        negotiate: async (id, payload, signal) => {
          const { data } = await api.post(`/sessions/${id}/voice`, payload, { signal })
          if (generation !== this.generation) {
            await api.delete(`/sessions/${id}/voice/${data.connectionId}`)
          } else this.connectionId = data.connectionId
          return data
        },
        onControl: event => { if (generation === this.generation) this.receiveControl(event) },
        onPhase: phase => { if (generation === this.generation) this.updatePhase(phase) },
        onLevel,
        onError: (code) => {
          if (generation !== this.generation) return
          notifyError({ error: { code } })
          void this.end()
        },
        onClose: () => { if (generation === this.generation) void this.end() }
      })
      clients.set(toRaw(this.$state), client)
      try { await client.start(sessionId, preparedAudio) } catch (error) {
        if (generation !== this.generation) return
        if (!error?.isAxiosError) notifyError({ error: { code: 'voice.startFailed' } })
        await this.end()
      }
    },
    restoreNative(state) {
      if (!this.native || this.connectionId !== state.connectionId) {
        const generation = ++this.generation
        this.native = true
        this.connectionId = state.connectionId
        this.requestedSessionId = null
        clients.set(toRaw(this.$state), createNativeVoiceClient({ onError: code => {
          if (generation === this.generation) this.receiveControl({ errorCode: code })
        } }))
      }
      this.pendingControl = null
      this.carplay = Boolean(state.carplay)
      this.sessionId = state.sessionId
      this.sessionChange = { sessionId: state.sessionId }
      this.muted = Boolean(state.muted)
      this.focus = Boolean(state.focus)
      this.updatePhase(state.phase || 'listening')
    },
    updatePhase(phase) {
      this.phase = phase
      this.flushSwitch()
    },
    switchSession(sessionId) {
      if (!this.active || this.phase === 'closing' || !sessionId) return
      if (this.carplay && sessionId !== this.sessionId) {
        notifyError({}, 'Während eines CarPlay-Gesprächs kannst du die Session nicht wechseln.')
        this.sessionChange = { sessionId: this.sessionId }
        return
      }
      this.requestedSessionId = sessionId
      this.flushSwitch()
    },
    flushSwitch() {
      const sessionId = this.requestedSessionId
      if (!this.connected || this.pendingControl || !sessionId) return
      this.requestedSessionId = null
      if (sessionId !== this.sessionId) void this.sendControl({ type: 'session.switch', sessionId })
    },
    toggleFocus() {
      if (this.connected && !this.pendingControl) return this.sendControl({ type: 'focus', enabled: !this.focus })
    },
    async sendControl(message) {
      if (!this.connected || this.pendingControl || (this.carplay && message.type === 'session.switch')) return
      // Serialize requests: error frames don't carry an ID. Only the server confirms effective state.
      this.pendingControl = message
      const pending = this.pendingControl
      try {
        const client = clients.get(toRaw(this.$state))
        if (client && await client.send(message) !== false) return
      } catch { /* Treat a rejected native send like a nonfatal control error. */ }
      if (this.pendingControl === pending) this.receiveControl({ type: 'control.error' })
    },
    receiveControl(event) {
      if (!this.active || this.phase === 'closing' || (event.connectionId && event.connectionId !== this.connectionId)) return
      const pending = this.pendingControl?.type
      if (event.type === 'control.error') {
        this.pendingControl = null
        notifyError({}, event.message || 'Die Änderung konnte nicht übernommen werden.')
        if (pending === 'session.switch' && !this.requestedSessionId) this.sessionChange = { sessionId: this.sessionId }
      } else if (event.type === 'session.changed' && event.sessionId) {
        // An event for the previous chat does not acknowledge the pending switch.
        if (pending === 'session.switch' && event.sessionId === this.sessionId
          && event.sessionId !== this.pendingControl.sessionId) return
        if (pending === 'session.switch') this.pendingControl = null
        this.sessionId = event.sessionId
        if (!this.requestedSessionId || this.requestedSessionId === event.sessionId) this.sessionChange = event
      } else if (event.type === 'focus' && typeof event.enabled === 'boolean') {
        if (pending === 'focus') this.pendingControl = null
        this.focus = event.enabled
      } else if (this.native) {
        if (event.errorCode || ['closing', 'ended'].includes(event.phase)) {
          if (event.errorCode) notifyError({ error: { code: event.errorCode } })
          void this.end()
          return
        }
        if (event.phase) this.updatePhase(event.phase)
        if (typeof event.muted === 'boolean') this.muted = event.muted
      }
      this.flushSwitch()
    },
    toggleMute() {
      this.muted = !this.muted
      clients.get(toRaw(this.$state))?.mute(this.muted)
    },
    interrupt() { clients.get(toRaw(this.$state))?.interrupt() },
    disposeLocal() {
      this.generation += 1
      clients.get(toRaw(this.$state))?.close()
      clients.delete(toRaw(this.$state))
      this.phase = 'ended'
      this.sessionId = null
      this.connectionId = null
      this.muted = false
      this.native = false
      this.carplay = false
      this.focus = false
      this.pendingControl = this.requestedSessionId = this.sessionChange = null
    },
    async end() {
      if (this.phase === 'closing' || (!this.active && !this.connectionId)) return
      const sessionId = this.sessionId, connectionId = this.connectionId
      this.disposeLocal()
      const generation = this.generation
      this.sessionId = sessionId
      this.phase = 'closing'
      try {
        if (sessionId && connectionId) await api.delete(`/sessions/${sessionId}/voice/${connectionId}`)
      } catch (error) {
        if (!error?.isAxiosError) notifyError(error)
      } finally {
        const chat = useChatStore()
        if (generation === this.generation && sessionId && chat.current?.id === sessionId) {
          void chat.refreshPendingInputs()
          try {
            const run = (await chat.refreshSession(sessionId))?.activeRun
            if (run && generation === this.generation && chat.runSessionId === sessionId && chat.runId === run.id) {
              chat.runAgentProfileId = run.agentProfileId ?? chat.runAgentProfileId
              chat.streamModelName = run.modelName ?? chat.streamModelName
            }
          } catch (error) {
            if (!error?.isAxiosError) notifyError(error)
          }
        }
        if (generation === this.generation) {
          this.phase = 'ended'
          this.sessionId = null
        }
      }
    }
  }
})
