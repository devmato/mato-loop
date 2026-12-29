<template>
  <Teleport to="body">
    <div ref="noticeArea" class="app-notices">
      <AppNotice v-if="backendUnavailable && !outageDismissed" icon="wifi_off" tone="warning" title="Verbindung unterbrochen" @dismiss="outageDismissed = true">
        MatoLoop prüft die Verbindung automatisch.
      </AppNotice>
      <AppNotice
        v-if="updateAvailable && !changelog.open" icon="system_update" tone="info"
        :title="desktop ? 'Update für MatoLoop Desktop verfügbar' : 'Update für MatoLoop Web verfügbar'"
        :dismiss-disabled="restarting" @dismiss="snoozeUpdate"
      >
        <div v-if="comparison" class="app-muted">{{ buildLabel(currentBuild) }} → {{ buildLabel(targetBuild) }}</div>
        <div v-if="desktop" role="status">{{ desktopStatus }}</div>
        <q-checkbox v-if="auth.authenticated && (comparison || !desktop)" v-model="showChanges" dense label="Neuerungen nach dem Update anzeigen" />
        <template #actions>
          <q-btn v-if="auth.authenticated && comparison" flat dense no-caps color="primary" label="Was ist neu?" :disable="restarting" @click="changelog.show(comparison)" />
          <q-btn flat dense no-caps color="primary" label="Später" :disable="restarting" @click="snoozeUpdate" />
          <q-btn flat dense no-caps color="primary" :label="updateLabel" :loading="restarting" @click="applyUpdate" />
        </template>
      </AppNotice>
      <AutomaticAgentUpdateNotice v-if="auth.authenticated" />
      <CopyJobNotices v-if="auth.authenticated && auth.userId" :owner="auth.userId" />
    </div>
  </Teleport>
  <div v-if="!auth.statusLoaded" class="startup-view column items-center justify-center">
    <AppLogo :size="56" />
    <div class="text-h6 text-weight-bold q-mt-md">{{ appearance.appName }}</div>
    <q-spinner-dots color="primary" size="32px" class="q-mt-sm" />
    <q-btn
      v-if="startupSlow"
      flat
      no-caps
      color="primary"
      label="Erneut versuchen"
      class="q-mt-md"
      @click="reload"
    />
    <q-btn v-if="startupSlow && device" flat no-caps label="Serveradresse ändern" @click="device.open({ screen: 'settings' })" />
  </div>
  <router-view v-else />
  <ChangelogDialog v-if="auth.authenticated && changelog.open" />
</template>

<script setup>
import { device } from 'src/mobile/client'
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Notify } from 'quasar'
import AppNotice from 'src/shared/ui/AppNotice.vue'
import { useChangelogStore } from 'src/features/changelog/store'
import AutomaticAgentUpdateNotice from 'src/features/computers/AutomaticAgentUpdateNotice.vue'
import CopyJobNotices from 'src/features/files/components/CopyJobNotices.vue'
import AppLogo from 'src/shared/ui/AppLogo.vue'
import { useAppearanceStore } from 'src/features/settings/appearance-store'
import { useAuthStore } from 'stores/auth'
import { useOneDriveStore } from 'stores/onedrive'
import { backendUnavailable, notifyError } from 'src/utils/notifications'
import { enableToastSwipe } from 'src/app/toast-swipe'
import {
  PWA_UPDATE_EVENT,
  browserUpdate,
  consumeDesktopChangelog,
  consumePwaChangelog,
  currentBuild,
  pwaUpdateSnoozeRemaining,
  rememberDesktopChangelog,
  requestPwaUpdate,
  snoozePwaUpdate,
  updateComparison,
  waitingBuild
} from 'src/app/pwa-update'

defineOptions({ name: 'App' })

const auth = useAuthStore()
const oneDrive = useOneDriveStore()
const appearance = useAppearanceStore()
const changelog = useChangelogStore()
const route = useRoute()
const router = useRouter()
const ChangelogDialog = defineAsyncComponent(() => import('src/features/changelog/ChangelogDialog.vue'))
const noticeArea = ref(null)
const showChanges = ref(true)
const startupSlow = ref(false)
const updateAvailable = ref(false)
const desktop = !device && window.matoDesktop?.onUpdate ? window.matoDesktop : null
const targetBuild = ref(null)
const comparison = computed(() => updateComparison(targetBuild.value))
let stopUpdates
const outageDismissed = ref(false)
const restarting = ref(false)
const updateLabel = computed(() => {
  if (!desktop) return 'Jetzt neu laden'
  if (['setup', 'download'].includes(targetBuild.value?.action)) return 'Jetzt aktualisieren'
  if (targetBuild.value?.action === 'restart') return 'Jetzt neu starten'
  return 'Download öffnen'
})
const desktopStatus = computed(() => {
  if (targetBuild.value?.action === 'setup') return restarting.value
    ? 'Das Setup bereitet das Update vor. Ein lokaler Build kann einige Minuten dauern …'
    : 'Das Setup verwendet deine Installationsquelle. Erst beim bestätigten Neustart wird die App ersetzt.'
  if (targetBuild.value?.action === 'restart') return 'Update bereit. Beim Neustart wird es installiert.'
  if (targetBuild.value?.action === 'download') return restarting.value
    ? 'Update wird heruntergeladen und geprüft …' : 'Nicht signiert. Installation erst nach deiner Bestätigung beim Neustart.'
  return 'Nicht signiert. Prüfe den GitHub-Download vor der manuellen Installation.'
})
let startupTimer = null
let updateTimer = null
let stopToastSwipe

if (device) {
  watch(() => auth.authenticated && auth.userId && route.matched.length > 0, async (ready, _, onCleanup) => {
    if (!ready) return
    let disposed = false, stop
    onCleanup(() => { disposed = true; stop?.() })
    const { useVoiceStore } = await import('src/features/voice/store')
    const { observeNativeVoice } = await import('src/features/voice/native')
    if (!disposed) stop = observeNativeVoice(useVoiceStore(), router)
  }, { immediate: true })
}

watch(backendUnavailable, (unavailable) => {
  if (!unavailable) outageDismissed.value = false
})

function reload() {
  window.location.reload()
}

function buildLabel(build) {
  return build.version || build.revision.slice(0, 8)
}

function showUpdate() {
  window.clearTimeout(updateTimer)
  const snoozeRemaining = pwaUpdateSnoozeRemaining()
  if (snoozeRemaining) {
    updateTimer = window.setTimeout(desktop ? showUpdate : detectWaitingUpdate, snoozeRemaining)
    return
  }
  updateAvailable.value = !desktop || Boolean(targetBuild.value && auth.authenticated)
}

function snoozeUpdate() {
  snoozePwaUpdate()
  updateAvailable.value = false
  showUpdate()
}

async function detectWaitingUpdate() {
  try {
    const direct = browserUpdate()
    const registration = direct ? null : await navigator.serviceWorker?.getRegistration?.()
    const worker = registration?.waiting
    targetBuild.value = direct
    if (direct) return showUpdate()
    if (!worker) {
      updateAvailable.value = false
      return
    }
    showUpdate()
    const build = await waitingBuild(worker)
    if (registration.waiting === worker) targetBuild.value = build
  } catch {
    // Keep the current prompt; the next check can reconcile it.
  }
}

const desktopUpdateErrors = {
  lock: 'Das Setup ist gesperrt. Prüfe, ob noch eine Installation läuft. Bleibt die Sperre bestehen, prüfe das Setup im Terminal.',
  state: 'Die Desktop-Installation passt nicht mehr zur Instanz. Prüfe die Installationsdetails im Setup.',
  target: 'Die Serverversion hat sich geändert oder ist nicht erreichbar. Prüfe die Verbindung und warte auf die nächste Updateprüfung.',
  download: 'Das Updatepaket konnte nicht geladen werden. Prüfe die Verbindung zu GitHub.',
  build: 'Der lokale Build ist fehlgeschlagen. Prüfe die Build-Werkzeuge und starte das Desktop-Update im Terminal.',
  verify: 'Die Installation oder das Updatepaket konnte nicht verifiziert werden. Die App wurde nicht ersetzt.',
  setup: 'Das Desktop-Setup ist fehlgeschlagen. Starte das Update im Terminal, um die Ursache zu prüfen.'
}

async function applyUpdate() {
  if (restarting.value) return
  const action = targetBuild.value?.action
  if ((!desktop || action === 'restart') && Object.keys(oneDrive.drafts).length) {
    notifyError({}, 'Speichere oder verwirf deine OneDrive-Entwürfe vor dem Neustart.')
    return
  }
  if (desktop) {
    const revision = targetBuild.value.revision
    const owner = auth.userId
    let accepted
    restarting.value = true
    try {
      // The app may close before the restart IPC response reaches this page.
      if (action === 'restart') rememberDesktopChangelog(owner, showChanges.value ? comparison.value : null)
      accepted = await desktop.applyUpdate(revision, action)
      if (revision !== targetBuild.value?.revision || owner !== auth.userId) return
      if (action === 'setup' && accepted === null) return
      if (accepted !== true) throw new Error('Desktop update unavailable')
      if (action === 'manual') {
        rememberDesktopChangelog(owner, showChanges.value ? comparison.value : null)
        snoozeUpdate()
      }
    } catch (error) {
      if (action === 'restart') rememberDesktopChangelog(owner, null)
      notifyError(error, desktopUpdateErrors[accepted?.error] || 'Das Update konnte nicht abgeschlossen werden. Versuche es erneut.')
    } finally { restarting.value = false }
    return
  }
  restarting.value = true
  try {
    if (!await requestPwaUpdate({ showChanges: showChanges.value, userId: auth.userId })) await detectWaitingUpdate()
  } catch (error) {
    notifyError(error, 'Die Aktualisierung konnte nicht abgeschlossen werden. Versuche es erneut.')
    await detectWaitingUpdate()
  } finally {
    restarting.value = false
  }
}

// Quasar dismisses open dialogs on navigation, including the initial route.
watch(() => route.matched.length > 0 && auth.authenticated && auth.userId, (userId) => {
  if (!userId || device) return
  const changes = desktop ? consumeDesktopChangelog(userId) : consumePwaChangelog(userId)
  if (changes) void changelog.show(changes)
}, { immediate: true })

if (desktop) {
  stopUpdates = desktop.onUpdate(target => {
    targetBuild.value = auth.authenticated ? target : null
    showUpdate()
  })
  watch(() => auth.userId, () => {
    targetBuild.value = null
    updateAvailable.value = false
  })
}

watch(() => route.query.authLinked || route.query.authError, async (value) => {
  if (!value || !auth.authenticated) return
  if (route.query.authLinked) {
    Notify.create({ type: 'positive', message: 'Der Anmeldeanbieter wurde mit deinem Konto verknüpft.' })
  } else {
    const messages = {
      'auth.externalAccountUnavailable': 'Dieses externe Konto ist keinem aktiven MatoLoop-Konto zugeordnet.',
      'auth.externalIdentityConflict': 'Dieses externe Konto ist bereits einem anderen Konto zugeordnet.',
      'auth.externalLoginFailed': 'Die Verknüpfung mit dem Anmeldeanbieter konnte nicht abgeschlossen werden.'
    }
    notifyError({}, messages[value] || messages['auth.externalLoginFailed'])
  }
  const query = { ...route.query }
  delete query.authLinked
  delete query.authError
  await router.replace({ query })
}, { immediate: true })

onMounted(() => {
  // Keep Quasar's notification lifecycle while sharing the overlay with app notices.
  const notifyHost = document.getElementById('q-notify')
  if (notifyHost) {
    noticeArea.value.append(notifyHost)
    stopToastSwipe = enableToastSwipe(notifyHost)
  }
  startupTimer = window.setTimeout(() => { startupSlow.value = true }, 3000)
  if (!device && !desktop) {
    window.addEventListener(PWA_UPDATE_EVENT, detectWaitingUpdate)
    void detectWaitingUpdate()
  }
})

onBeforeUnmount(() => {
  stopToastSwipe?.()
  const notifyHost = noticeArea.value?.querySelector('#q-notify')
  if (notifyHost) document.body.append(notifyHost)
  window.clearTimeout(startupTimer)
  window.clearTimeout(updateTimer)
  stopUpdates?.()
  window.removeEventListener(PWA_UPDATE_EVENT, detectWaitingUpdate)
})
</script>

<style scoped>
.startup-view {
  min-height: 100dvh;
  background: var(--app-shell-bg);
  color: var(--app-text);
}

</style>
