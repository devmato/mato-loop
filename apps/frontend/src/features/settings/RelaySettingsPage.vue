<template>
  <section>
    <header class="settings-section-header">
      <div>
        <h2 class="text-h6 text-weight-bold q-my-none">Relay</h2>
        <div class="text-body2 app-muted settings-list-name q-mt-xs" role="status">
          <template v-if="status?.paired">Gekoppelt mit {{ status.publicUrl }}<span v-if="status.version"> · Version {{ status.version }}</span></template>
          <template v-else-if="status">Nicht gekoppelt</template>
          <template v-else>{{ pending ? 'Status wird geladen …' : 'Status nicht verfügbar' }}</template>
        </div>
      </div>
      <q-btn flat no-caps icon="refresh" label="Status aktualisieren" :loading="pending === 'load'" :disable="busy" @click="load" />
    </header>

    <q-card v-if="status" flat class="app-surface">
      <template v-if="status.paired">
        <q-card-section>
          <div class="row items-center q-gutter-sm">
            <q-btn outline no-caps color="primary" icon="sync" label="Testen und synchronisieren" :disable="busy || dirty" :loading="pending === 'test'" @click="test" />
            <q-btn flat no-caps color="negative" icon="link_off" label="Relay trennen" :disable="busy" @click="disconnect()" />
          </div>
          <div v-if="relayUnavailable" class="q-mt-md">
            <div class="text-body2" role="status">Nur wenn das Relay dauerhaft nicht erreichbar ist: {{ remoteWarning }}</div>
            <q-btn flat no-caps color="negative" label="Relay nur lokal vergessen" :disable="busy" @click="disconnect(true)" />
          </div>
        </q-card-section>
        <q-separator />
      </template>
      <q-form @submit.prevent="save">
        <q-card-section v-if="!status.paired" class="q-gutter-y-md">
          <div class="text-body2">Kopple nur ein vertrauenswürdiges Relay. Es kann weitergeleitete Inhalte und Zugangsdaten einsehen.</div>
          <div class="text-body2">Starte in der Container-Konsole <code>matoloop-relay pair</code> und lass sie geöffnet.</div>
          <q-input v-model.trim="publicUrl" dense outlined type="url" label="Öffentliche Relay-URL" placeholder="https://relay.example.org"
            :disable="busy" :rules="[originRule]" lazy-rules hide-bottom-space />
          <q-input v-model.trim="code" dense outlined type="password" autocomplete="one-time-code" label="Einmalcode"
            hint="10 Minuten gültig · maximal 5 Fehlversuche" :disable="busy" :rules="[required]" lazy-rules />
        </q-card-section>
        <q-card-section class="q-gutter-y-md">
          <h3 class="text-subtitle2 text-weight-bold q-my-none">Weiterleitungen</h3>
          <div><q-toggle v-model="form.oauthEnabled" dense label="OAuth-Clientmetadaten für MCP" :disable="busy" /></div>
          <div>
            <q-toggle v-model="form.webhooksEnabled" dense label="Webhooks für Automationen" :disable="busy" />
            <div v-if="status.webhooksEnabled" class="text-caption app-muted q-mt-xs">{{ queueWarning }}</div>
          </div>
          <div><q-toggle v-model="form.teamsEnabled" dense label="Microsoft Teams" :disable="busy" /></div>
          <template v-if="form.teamsEnabled">
            <div class="text-body2 app-muted">
              Beim Speichern richtet MatoLoop die Zugangsdaten des Teams-Kanals automatisch ein und erzeugt den internen Relay-Token selbst.
              {{ identityWarning }}
            </div>
            <div class="row q-col-gutter-md">
              <div class="col-12 col-sm-6">
                <q-input v-model.trim="form.appId" dense outlined label="Microsoft-App-ID" :disable="busy" :rules="[uuidRule]" lazy-rules hide-bottom-space />
              </div>
              <div class="col-12 col-sm-6">
                <q-input v-model.trim="form.tenantId" dense outlined label="Microsoft-Mandanten-ID" :disable="busy" :rules="[uuidRule]" lazy-rules hide-bottom-space />
              </div>
              <div class="col-12">
                <q-input v-model="form.clientSecret" dense outlined label="Clientgeheimnis" type="password" autocomplete="new-password"
                  :disable="busy" :rules="canRetain ? [] : [required]" lazy-rules hide-bottom-space />
              </div>
            </div>
            <div v-if="canRetain" class="text-caption app-muted">Leer lassen, um das gespeicherte Clientgeheimnis zu behalten.</div>
            <div v-else class="text-caption app-muted">Gib das Microsoft-Clientgeheimnis für diese IDs ein.</div>
          </template>
          <q-btn unelevated no-caps color="primary" type="submit" :label="status.paired ? 'Speichern' : 'Relay koppeln'"
            :loading="pending === 'save' || pending === 'pair'" :disable="busy || (status.paired && !dirty)" />
        </q-card-section>
      </q-form>
    </q-card>
  </section>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { useQuasar } from 'quasar'
import { useConfirm } from 'src/composables/confirm'
import { errorDescriptor } from 'src/utils/api-errors'
import { withRemovalNotice } from 'src/utils/notifications'
import { useRelayStore } from './relay-store'

const $q = useQuasar()
const { confirm } = useConfirm()
const relay = useRelayStore()
const relayUnavailable = ref(false)
const remoteWarning = 'Beim lokalen Vergessen bleiben Zugangsdaten, Daten in der Warteschlange und Endpunkte auf dem Relay bestehen. Widerrufe die Zugänge und lösche die Daten dort separat.'
const queueWarning = 'Beim Deaktivieren löscht das Relay alle noch nicht zugestellten Webhook-Ereignisse.'
const identityWarning = 'Bestehende Teams-Kopplungen müssen zur Relay-URL, App und zum Mandanten passen.'
const teamsRemoval = 'MatoLoop entfernt die verwalteten Teams-Zugangsdaten und pausiert die Kopplungen.'
const status = ref(null)
const publicUrl = ref('')
const code = ref('')
const form = ref(null)
const pending = ref('')
const busy = computed(() => Boolean(pending.value))
const canRetain = computed(() => Boolean(status.value?.teams) &&
  form.value.appId.toLowerCase() === status.value.teams.appId && form.value.tenantId.toLowerCase() === status.value.teams.tenantId)
const required = value => Boolean(value?.trim()) || 'Pflichtfeld'
const uuidRule = value => /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value) || 'Gültige UUID erforderlich'

function originRule(value) {
  try {
    const url = new URL(value)
    if (/^https:\/\/[^/\\@?#\s]+\/?$/i.test(value) && url.protocol === 'https:') return true
  } catch { /* Use the same message for malformed and insecure addresses. */ }
  return 'Gib eine HTTPS-Basisadresse ohne Zugangsdaten, Pfad, Abfrage oder Fragment ein.'
}

function draft({ oauthEnabled, webhooksEnabled, teams }) {
  return {
    oauthEnabled, webhooksEnabled, teamsEnabled: Boolean(teams),
    appId: teams?.appId || '', tenantId: teams?.tenantId || '', clientSecret: ''
  }
}
const dirty = computed(() => {
  if (!status.value) return false
  if (publicUrl.value || code.value) return true
  const saved = draft(status.value)
  return Object.keys(saved).some(key => saved[key] !== form.value[key])
})

async function update(action, request, message) {
  if (busy.value) return
  pending.value = action
  try {
    status.value = await request()
    relayUnavailable.value = false
    form.value = draft(status.value)
    code.value = publicUrl.value = ''
    if (message) $q.notify({ type: 'positive', message })
  } catch (error) {
    // The Axios interceptor reports errors. Keep the current draft.
    relayUnavailable.value = errorDescriptor(error)?.code === 'relay.unavailable'
  } finally { pending.value = '' }
}

async function load() {
  if (dirty.value && !await confirm('Ungespeicherte Eingaben verwerfen?', 'Status aktualisieren?', { okLabel: 'Verwerfen' })) return
  await update('load', relay.fetchStatus)
}

function test() {
  return update('test', relay.test, 'Relay erreichbar und Konfiguration synchronisiert')
}

async function save() {
  if (busy.value || (status.value.paired && !dirty.value)) return
  const { oauthEnabled, webhooksEnabled, teamsEnabled, appId, tenantId, clientSecret } = form.value
  const teams = teamsEnabled ? { appId, tenantId } : null
  if (teams && clientSecret) teams.clientSecret = clientSecret
  const config = { oauthEnabled, webhooksEnabled, teams }
  if (!status.value.paired) {
    return update('pair', () => relay.pair(new URL(publicUrl.value).origin, code.value, config),
      'Relay gekoppelt, Verbindung geprüft und Konfiguration synchronisiert')
  }
  const warnings = []
  if (status.value.webhooksEnabled && !webhooksEnabled) warnings.push(queueWarning)
  if (status.value.teams && !teamsEnabled) warnings.push(teamsRemoval)
  if (teamsEnabled && !canRetain.value) warnings.push(`MatoLoop richtet die Zugangsdaten des Teams-Kanals neu ein. ${identityWarning}`)
  if (status.value.teams && (!teamsEnabled || !canRetain.value)) {
    warnings.push('Das Relay löscht ausstehende Teams-Übertragungen.')
  }
  if (warnings.length && !await confirm(warnings.join(' '), 'Weiterleitungen ändern?', { okLabel: 'Speichern' })) return
  await update('save', () => relay.saveConfig(config), 'Relay-Konfiguration gespeichert')
}

async function disconnect(localOnly = false) {
  if (localOnly && !relayUnavailable.value) return
  const effects = ['MatoLoop löscht die Kopplung und alle Webhook-Konfigurationen für dieses Relay. Lokale Webhooks bleiben erhalten.']
  if (status.value.teams) effects.push(teamsRemoval)
  effects.push(localOnly ? remoteWarning : 'Das Relay löscht auch ausstehende Zustellungen.')
  const title = localOnly ? 'Relay nur lokal vergessen?' : 'Relay trennen?'
  if (!await confirm(effects.join(' '), title, { okLabel: localOnly ? 'Nur lokal vergessen' : 'Trennen' })) return
  await update('disconnect', () => withRemovalNotice(() => relay.disconnect(localOnly), {
    pending: localOnly ? 'Kopplung wird lokal entfernt …' : 'Relay wird getrennt …',
    success: localOnly ? 'Relay nur lokal vergessen' : 'Relay getrennt'
  }))
}

onMounted(load)
</script>
