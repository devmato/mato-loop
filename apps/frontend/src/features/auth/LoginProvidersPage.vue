<template>
  <section>
    <header class="settings-section-header">
      <div>
        <h2 class="text-h6 text-weight-bold q-my-none">Anmeldeanbieter</h2>
        <p class="text-body2 app-muted q-mb-none q-mt-xs">Verwalte die Anmeldung an dieser Instanz.</p>
      </div>
    </header>

    <q-banner v-if="testResult" rounded :class="testResult === 'success' ? 'bg-positive text-white' : 'bg-negative text-white'" class="q-mb-md">
      {{ testResult === 'success' ? 'Die Anmeldung beim Anbieter war erfolgreich. Der Test prüft nicht, ob dein MatoLoop-Konto verknüpft ist, und erstellt keine neue MatoLoop-Sitzung.' : 'Der Anmeldetest ist fehlgeschlagen. Prüfe die Konfiguration und versuche es erneut.' }}
    </q-banner>

    <q-list separator class="app-surface rounded-borders">
      <q-item class="q-py-md">
        <q-item-section>
          <q-item-label class="text-subtitle2">Lokales Konto</q-item-label>
          <q-item-label caption>Immer aktiv, damit die lokale Administratoranmeldung verfügbar bleibt.</q-item-label>
        </q-item-section>
        <q-item-section side>Aktiv</q-item-section>
      </q-item>
    </q-list>

    <div v-if="!settings.loaded && !settings.loading" class="q-mt-md">
      Die Anmeldeanbieter konnten nicht geladen werden.
      <q-btn flat no-caps color="primary" label="Erneut laden" @click="load" />
    </div>
    <q-card v-for="provider in settings.providers" :key="provider.type" flat class="app-surface q-mt-md">
      <q-form v-if="providerForms[provider.type] && forms[provider.type]" @submit.prevent="save(provider)">
        <q-card-section>
          <div class="text-subtitle1 text-weight-medium">{{ provider.name }}</div>
          <div class="text-body2 app-muted">{{ providerForms[provider.type].description }}</div>
          <div class="text-body2 app-muted q-mt-sm">Umleitungs-URI: {{ callbackUrl(provider) }}</div>
        </q-card-section>
        <q-card-section class="q-gutter-md q-pt-none">
          <q-banner v-if="provider.secretConfigured && !provider.configured" rounded class="bg-warning text-dark">
            Die gespeicherte Konfiguration ist nicht verwendbar. Prüfe die IDs und hinterlege das Secret erneut.
          </q-banner>
          <q-input v-for="field in providerForms[provider.type].fields" :key="field.key" v-model.trim="forms[provider.type].configuration[field.key]" outlined dense :label="field.label" :rules="field.rules" lazy-rules />
          <q-input v-model="forms[provider.type].clientSecret" outlined dense type="password" autocomplete="new-password" label="Client Secret" :hint="provider.secretConfigured ? 'Leer lassen, um das gespeicherte Secret zu behalten.' : 'Der Secret-Wert wird verschlüsselt gespeichert.'" persistent-hint />
          <q-toggle v-model="forms[provider.type].autoCreateUsers" label="Neue Konten bei der ersten Anmeldung anlegen" />
          <div class="text-caption app-muted">Neue Konten erhalten weder Administratorrechte noch ein lokales Passwort.</div>
          <q-toggle v-model="forms[provider.type].enabled" label="Anmeldung aktivieren" />
        </q-card-section>
        <q-card-actions class="q-px-md q-pb-md">
          <q-btn outline no-caps color="primary" label="Anmeldung testen" :href="provider.testUrl" :disable="!provider.configured || dirty(provider) || settings.saving" />
          <q-space />
          <q-btn unelevated no-caps color="primary" type="submit" label="Speichern" :loading="settings.saving" />
        </q-card-actions>
      </q-form>
      <q-banner v-else class="bg-warning text-dark">Dieser Anmeldeanbieter kann hier nicht konfiguriert werden.</q-banner>
    </q-card>
  </section>
</template>

<script setup>
import { serverOrigin } from 'src/mobile/client'
import { onMounted, reactive, ref } from 'vue'
import { useQuasar } from 'quasar'
import { useRoute, useRouter } from 'vue-router'
import { useLoginProvidersStore } from './login-providers-store'
import { useGeneralSettingsStore } from 'src/features/settings/general-settings-store'
import { useConfirm } from 'src/composables/confirm'

defineOptions({ name: 'LoginProvidersPage' })
const settings = useLoginProvidersStore()
const general = useGeneralSettingsStore()
const $q = useQuasar()
const { confirm } = useConfirm()
const route = useRoute()
const router = useRouter()
const forms = reactive({})
const testResult = ref(null)
const uuidRule = (value) => /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value || '') || 'Gib eine gültige ID ein.'
const providerForms = {
  entra: {
    description: 'Registriere eine Web-Anwendung in Microsoft Entra ID und hinterlege ihre Zugangsdaten.',
    callbackPath: '/api/auth/entra/callback',
    fields: [
      { key: 'tenantId', label: 'Verzeichnis-ID (Tenant-ID)', rules: [uuidRule], identityScope: true },
      { key: 'clientId', label: 'Anwendungs-ID (Client-ID)', rules: [uuidRule] }
    ]
  }
}
const callbackUrl = (provider) => `${general.effectivePublicBaseUrl || serverOrigin()}${providerForms[provider.type].callbackPath}`

function apply(provider) {
  if (!providerForms[provider.type]) return
  forms[provider.type] = {
    configuration: Object.fromEntries(providerForms[provider.type].fields.map((field) => [field.key, provider.configuration[field.key] || ''])),
    clientSecret: '',
    enabled: provider.enabled, autoCreateUsers: provider.autoCreateUsers
  }
}
function dirty(provider) {
  const form = forms[provider.type]
  return Boolean(form.clientSecret)
    || providerForms[provider.type].fields.some((field) => form.configuration[field.key] !== (provider.configuration[field.key] || ''))
    || form.enabled !== provider.enabled || form.autoCreateUsers !== provider.autoCreateUsers
}
async function load() {
  try {
    await Promise.all([settings.fetchProviders(), general.fetchSettings()])
    settings.providers.forEach(apply)
  } catch { /* The central API interceptor displays the error. */ }
}
async function save(provider) {
  const form = forms[provider.type]
  const identityScopeChanged = providerForms[provider.type].fields.some((field) => (
    field.identityScope && provider.configuration[field.key]
      && provider.configuration[field.key].toLowerCase() !== form.configuration[field.key].toLowerCase()
  ))
  if (identityScopeChanged && !await confirm(
    'Bestehende Verknüpfungen funktionieren nach dem Wechsel möglicherweise nicht mehr. Bei automatischer Kontoanlage können neue Konten entstehen. Möchtest du die Änderung speichern?',
    'Verzeichnis wechseln',
    { okLabel: 'Trotzdem speichern' }
  )) return
  try {
    const data = await settings.saveProvider(provider.type, {
      ...form, clientSecret: form.clientSecret || null
    })
    apply(data)
    testResult.value = null
    $q.notify({ type: 'positive', message: 'Anmeldeanbieter gespeichert.' })
  } catch { /* The central API interceptor displays the error. */ }
}
onMounted(async () => {
  if (['success', 'failed'].includes(route.query.providerTest)) {
    testResult.value = route.query.providerTest
    const query = { ...route.query }
    delete query.providerTest
    await router.replace({ query })
  }
  await load()
})
</script>
