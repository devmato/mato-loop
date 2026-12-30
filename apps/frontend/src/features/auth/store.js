import { defineStore } from 'pinia'
import { api } from 'src/boot/axios'
import { useAgentIdentityStore } from 'src/stores/agent-identity'
import { useChatStore } from 'src/features/chat/store'
import { useInAppNotificationStore } from 'src/stores/in-app-notifications'
import { useUserPreferencesStore } from 'src/features/settings/user-preferences-store'
import { equalJson } from 'src/utils/api-snapshot'
import { notifyError } from 'src/utils/notifications'
import { configurePerformanceDiagnostics } from 'src/utils/performance-diagnostics'

function identityFrom(data, authenticated = data.authenticated) {
  return {
    authenticated: Boolean(authenticated),
    userId: data.userId ?? data.user_id ?? null,
    username: data.username ?? null,
    isAdmin: Boolean(data.isAdmin ?? data.is_admin),
    groupId: data.groupId ?? data.group_id ?? null,
    groupPermissions: data.groupPermissions ?? data.group_permissions ?? {},
    performanceDiagnosticsEnabled: (data.performanceDiagnosticsEnabled ?? data.performance_diagnostics_enabled) === true,
    hasLocalPassword: data.hasLocalPassword ?? data.has_local_password ?? true,
    modelTrustEnabled: data.modelTrustEnabled ?? data.model_trust_enabled ?? true,
    publicModelSwitch: data.publicModelSwitch ?? data.public_model_switch ?? 'warn',
    sessionTrustOnSwitch: data.sessionTrustOnSwitch ?? data.session_trust_on_switch ?? 'private',
    hideSessionTrust: data.hideSessionTrust ?? data.hide_session_trust ?? false,
    warnChatInteractivePreview: !authenticated || (data.warnChatInteractivePreview ?? data.warn_chat_interactive_preview) !== false,
    warnFileHtmlPreview: !authenticated || (data.warnFileHtmlPreview ?? data.warn_file_html_preview) !== false
  }
}

function hardReload(path) {
  if (typeof window === 'undefined') return
  if (path) window.location.replace(path)
  else window.location.reload()
}

async function endVoice({ localOnly = false } = {}) {
  const { useVoiceStore } = await import('src/features/voice/store')
  const voice = useVoiceStore()
  if (localOnly) voice.disposeLocal()
  else await voice.end()
}

export const useAuthStore = defineStore('auth', {
  state: () => ({
    statusLoaded: false,
    setupRequired: false,
    authenticated: false,
    userId: null,
    username: null,
    isAdmin: false,
    groupId: null,
    groupPermissions: {},
    performanceDiagnosticsEnabled: false,
    hasLocalPassword: true,
    modelTrustEnabled: true,
    publicModelSwitch: 'warn',
    sessionTrustOnSwitch: 'private',
    hideSessionTrust: false,
    warnChatInteractivePreview: true,
    warnFileHtmlPreview: true
  }),
  actions: {
    setPerformanceDiagnosticsEnabled(enabled) {
      const owner = enabled && this.authenticated && this.isAdmin && this.userId ? this.userId : null
      this.performanceDiagnosticsEnabled = Boolean(owner)
      configurePerformanceDiagnostics(owner, (events, signal) => api.post('/diagnostics/frontend',
        { ownerId: owner, events }, { frontendDiagnostics: true, signal, timeout: 5000 }
      ), () => {
        if (this.userId === owner) this.performanceDiagnosticsEnabled = false
      })
    },
    async clearIdentityState() {
      useInAppNotificationStore().setDesktopOwner(null)
      this.setPerformanceDiagnosticsEnabled(false)
      useUserPreferencesStore().$reset()
      await endVoice({ localOnly: true })
      const chat = useChatStore()
      try {
        await chat.clearAllDrafts()
        return true
      } catch {
        notifyError({}, 'Vorgemerkte Nachrichten konnten nicht sicher gelöscht werden.')
        return false
      } finally {
        chat.setDraftOwner(null)
        useAgentIdentityStore().resetIdentity()
        await useInAppNotificationStore().unsubscribePushLocally()
      }
    },
    async applyIdentity(data, authenticated = data.authenticated) {
      const previous = {
        authenticated: this.authenticated,
        userId: this.userId,
        groupId: this.groupId,
        groupPermissions: this.groupPermissions,
        isAdmin: this.isAdmin
      }
      const next = identityFrom(data, authenticated)
      const accountChanged = previous.authenticated && (
        !next.authenticated || previous.userId !== next.userId
      )
      const clearing = accountChanged ? this.clearIdentityState() : null
      Object.assign(this, next)
      if (!accountChanged) useInAppNotificationStore().setDesktopOwner(next.authenticated ? next.userId : null)
      this.setPerformanceDiagnosticsEnabled(!accountChanged && next.performanceDiagnosticsEnabled)
      useChatStore().setDraftOwner(next.authenticated ? next.userId : null)
      if (accountChanged) {
        await clearing
        hardReload(next.authenticated ? null : '/login')
      } else if (previous.authenticated && (previous.isAdmin !== next.isAdmin
        || previous.groupId !== next.groupId || !equalJson(previous.groupPermissions, next.groupPermissions))) {
        hardReload()
      }
      return next
    },
    async fetchStatus() {
      const { data } = await api.get('/auth/status')
      this.statusLoaded = true
      this.setupRequired = data.setupRequired ?? data.setup_required
      await this.applyIdentity(data)
      return data
    },
    async fetchMe(config = null) {
      const { data } = await api.get('/auth/me', config || undefined)
      await this.applyIdentity(data, true)
      return data
    },
    async fetchOptions() {
      const { data } = await api.get('/auth/options')
      return data.providers || []
    },
    async invalidateSession() {
      const clearing = this.clearIdentityState()
      this.authenticated = false
      this.userId = null
      this.username = null
      this.isAdmin = false
      this.groupId = null
      this.groupPermissions = {}
      await clearing
      hardReload('/login')
    },
    async setup(credentials) {
      const { data } = await api.post('/auth/setup', credentials)
      this.setupRequired = false
      await this.applyIdentity(data, true)
    },
    async login(credentials) {
      const { data } = await api.post('/auth/login', credentials)
      await this.applyIdentity(data, true)
    },
    async changePassword(payload) {
      await api.put('/users/me/password', payload)
      await this.clearIdentityState()
      hardReload('/login')
    },
    async logout() {
      const enabled = this.performanceDiagnosticsEnabled
      const owner = this.userId
      this.setPerformanceDiagnosticsEnabled(false)
      try {
        await endVoice()
        await useInAppNotificationStore().removePushForLogout()
        await api.post('/auth/logout')
      } catch (error) {
        if (this.userId === owner) this.setPerformanceDiagnosticsEnabled(enabled)
        throw error
      }
      await this.clearIdentityState()
      this.authenticated = false
      this.userId = null
      this.username = null
      this.isAdmin = false
      this.groupId = null
      this.groupPermissions = {}
      hardReload('/login')
    }
  }
})
