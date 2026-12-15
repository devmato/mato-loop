<template>
  <q-card flat class="app-surface">
    <q-card-section class="row items-center q-gutter-md">
      <q-avatar color="primary" text-color="white" icon="phone_iphone" />
      <div class="col">
        <div class="row items-center q-gutter-sm">
          <h3 class="text-subtitle1 text-weight-bold q-my-none">Apple Push für iOS</h3>
          <q-badge v-if="admin.status" :color="statusColor" :label="statusLabel" />
        </div>
        <div class="text-caption app-muted">
          Sendet native Mitteilungen direkt über Apple. Auf dem Sperrbildschirm werden keine Titel oder Inhalte aus MatoLoop angezeigt.
        </div>
      </div>
    </q-card-section>
    <q-separator />
    <q-card-section>
      <q-banner v-if="admin.loadFailed" rounded class="bg-negative text-white q-mb-md">
        Der Apple-Push-Status konnte nicht geladen werden.
      </q-banner>
      <dl v-if="admin.status" class="q-mt-none q-mb-md">
        <div v-if="admin.status.source === 'web' || admin.status.source === 'file'" class="row q-col-gutter-sm">
          <dt class="text-weight-medium">Konfiguration:</dt>
          <dd class="q-ml-none">{{ admin.status.source === 'web' ? 'Weboberfläche' : 'Serverdateien' }}</dd>
        </div>
        <div v-if="admin.status.environment" class="row q-col-gutter-sm">
          <dt class="text-weight-medium">Umgebung:</dt>
          <dd class="q-ml-none">{{ admin.status.environment === 'sandbox' ? 'Sandbox (Entwicklung)' : 'Produktion' }}</dd>
        </div>
        <div v-if="admin.status.topic" class="row q-col-gutter-sm">
          <dt class="text-weight-medium">Bundle-ID:</dt>
          <dd class="q-ml-none text-break">{{ admin.status.topic }}</dd>
        </div>
        <div v-if="ready" class="row q-col-gutter-sm">
          <dt class="text-weight-medium">Registrierte Geräte deines Kontos:</dt>
          <dd class="q-ml-none">{{ admin.status.registeredDevices }}</dd>
        </div>
      </dl>
      <q-banner v-if="admin.status && !admin.status.configured" rounded class="app-surface-tonal">
        Für Apple Push brauchst du die Team-ID, die Bundle-ID deiner iOS-App und einen APNs-Schlüssel (.p8) mit Key-ID aus deinem Apple-Developer-Konto.
      </q-banner>
      <p v-else-if="ready && !admin.status.registeredDevices" class="text-body2 app-muted q-mb-none">
        Melde dich mit diesem Konto in der iOS-App an und erlaube Mitteilungen, um ein Gerät für den Test zu registrieren.
      </p>
    </q-card-section>
    <q-card-actions class="q-px-md q-pb-md q-gutter-sm">
      <q-btn v-if="admin.status" no-caps outline color="primary" icon="settings"
        :label="admin.status.source === 'web' ? 'Apple Push bearbeiten' : 'Apple Push einrichten'"
        :disable="admin.loading || admin.testing || admin.saving" @click="editing = true" />
      <q-btn flat no-caps icon="refresh" label="Status aktualisieren" :loading="admin.loading" :disable="admin.testing || admin.saving" @click="admin.load" />
      <q-btn
        unelevated no-caps color="primary" icon="send" label="Testbenachrichtigung senden"
        :disable="!ready || !admin.status.registeredDevices || admin.loading || admin.saving"
        :loading="admin.testing" @click="testPush"
      />
    </q-card-actions>
    <NativePushSettingsDialog v-if="editing" @close="editing = false" />
  </q-card>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { useQuasar } from 'quasar'
import NativePushSettingsDialog from './NativePushSettingsDialog.vue'
import { useNativePushAdminStore } from './native-push-admin-store'

const $q = useQuasar()
const admin = useNativePushAdminStore()
const editing = ref(false)
const ready = computed(() => Boolean(admin.status?.enabled && admin.status?.configured))
const statusColor = computed(() => ready.value ? 'positive' : admin.status?.invalid ? 'negative' : 'grey-7')
const statusLabel = computed(() => {
  if (ready.value) return 'Aktiv'
  if (admin.status?.invalid) return 'Konfiguration unvollständig oder ungültig'
  if (admin.status?.configured) return 'Deaktiviert'
  return 'Nicht eingerichtet'
})

async function testPush() {
  try {
    const result = await admin.sendTest()
    if (!result) return
    $q.notify({
      type: result.accepted === result.attempted ? 'positive' : 'warning',
      message: `Apple hat ${result.accepted} von ${result.attempted} Testmitteilungen angenommen. Prüfe die Anzeige auf deinem Gerät.`
    })
  } catch {
    // The central API interceptor displays the error.
  }
}

onMounted(admin.load)
</script>
