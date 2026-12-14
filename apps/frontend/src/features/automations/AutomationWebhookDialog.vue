<template>
  <q-dialog :model-value="true" :maximized="$q.screen.lt.sm" :persistent="busy || dirty || Boolean(secret)" @hide="emit('close')">
    <q-card class="integration-dialog app-surface column">
      <q-card-section class="row items-center justify-between">
        <h2 class="text-h6 q-my-none">Webhook</h2>
        <q-btn v-if="!secret" flat round dense icon="close" aria-label="Webhook schließen" :disable="busy" @click="close" />
      </q-card-section>
      <q-separator />
      <q-card-section class="col scroll q-gutter-y-md">
        <template v-if="!form">
          <div v-if="busy" role="status">Webhook wird geladen …</div>
          <q-btn v-else flat no-caps color="primary" label="Erneut laden" @click="load" />
        </template>
        <template v-else>
          <q-input v-if="hook" :model-value="hook.url" dense outlined readonly type="textarea" autogrow label="Webhook-URL">
            <template #append>
              <q-btn flat round dense icon="content_copy" aria-label="Webhook-URL kopieren" @click="copy(hook.url, 'Webhook-URL')" />
            </template>
          </q-input>
          <template v-if="secret">
            <q-banner rounded class="app-surface-tonal">Dieser Schlüssel wird nur einmal angezeigt. Hinterlege ihn zusammen mit der aktuellen URL beim Absender.</q-banner>
            <q-input :model-value="secret" dense outlined readonly type="textarea" autogrow :label="hook.auth === 'hmac' ? 'HMAC-Schlüssel' : 'Bearer-Token'">
              <template #append>
                <q-btn flat round dense icon="content_copy" aria-label="Schlüssel kopieren" @click="copy(secret, 'Schlüssel')" />
              </template>
            </q-input>
            <q-btn unelevated no-caps color="primary" label="Schlüssel gesichert" @click="secret = ''" />
          </template>
          <template v-else>
            <q-form class="q-gutter-y-md" @submit.prevent="save(false)">
              <AppSelect v-model="form.source" outlined emit-value map-options label="Empfang" :options="sources" :disable="busy" />
              <AppSelect v-model="form.auth" outlined emit-value map-options label="Authentifizierung" :options="authMethods" :disable="busy" />
              <AppSelect v-model="form.action" outlined emit-value map-options label="Aktion" :options="actions" :disable="busy" />
              <q-input v-model="form.match" outlined dense type="textarea" autogrow label="Filter (optional)" :disable="busy"
                hint='JSON-Objekt mit Textwerten, z. B. {"event":"push"}' :rules="[matchRule]" lazy-rules />
              <div v-if="changesRoute" class="text-body2 app-muted">Der Wechsel ersetzt URL und Schlüssel.</div>
              <q-btn unelevated no-caps color="primary" type="submit" :label="hook ? 'Speichern' : 'Webhook erstellen'"
                :disable="busy || (Boolean(hook) && !dirty)" :loading="pending === 'save'" />
            </q-form>
            <div v-if="hook" class="row items-center q-gutter-xs">
              <q-btn flat dense no-caps label="Schlüssel erneuern" :disable="busy || dirty" @click="save(true)" />
              <q-btn flat dense no-caps color="negative" label="Webhook löschen" :disable="busy" @click="remove" />
            </div>
            <template v-if="hook">
              <q-separator />
              <h3 class="text-subtitle2 text-weight-bold q-my-none">Lokale Simulation</h3>
              <div class="text-body2 app-muted">
                MatoLoop prüft die Testdaten mit dem gespeicherten Filter. Es findet keine echte Zustellung statt und die Aktion wird nicht ausgeführt.
              </div>
              <q-input v-model="testInput" outlined dense type="textarea" autogrow label="Testdaten (JSON-Objekt)" :disable="busy"
                :error="!testPayload" error-message="Gib ein gültiges JSON-Objekt ein." hide-bottom-space />
              <q-btn outline no-caps color="primary" label="Filter testen" :loading="pending === 'test'" :disable="busy || dirty || !testPayload" @click="test" />
              <div v-if="dirty" class="text-caption app-muted">Speichere die Änderungen vor dem Test.</div>
            </template>
            <template v-if="hook || history.length">
              <q-separator />
              <div class="row items-center justify-between">
                <h3 class="text-subtitle2 text-weight-bold q-my-none">Verlauf</h3>
                <q-btn flat round dense icon="refresh" aria-label="Verlauf aktualisieren" :loading="pending === 'load'" :disable="busy || dirty" @click="load" />
              </div>
              <div v-if="!history.length" class="text-body2 app-muted">Noch keine Ereignisse.</div>
              <div v-else class="text-body2">
                <div v-for="entry in history" :key="entry.id">{{ formatAbsoluteDateTime(entry.createdAt) }} · {{ automationRunStatus(entry).label }}</div>
              </div>
            </template>
          </template>
        </template>
      </q-card-section>
    </q-card>
  </q-dialog>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { copyToClipboard, useQuasar } from 'quasar'
import AppSelect from 'src/shared/ui/AppSelect.vue'
import { useConfirm } from 'src/composables/confirm'
import { formatAbsoluteDateTime } from 'src/utils/date-time'
import { withRemovalNotice } from 'src/utils/notifications'
import { useAutomationStore } from 'stores/automations'
import { automationRunStatus } from './status'

const props = defineProps({ automationId: { type: String, required: true } })
const emit = defineEmits(['close'])
const $q = useQuasar()
const { confirm } = useConfirm()
const automations = useAutomationStore()
const sources = [{ label: 'Lokal', value: 'local' }, { label: 'Über Relay', value: 'relay' }]
const authMethods = [{ label: 'HMAC-Signatur', value: 'hmac' }, { label: 'Bearer-Token', value: 'bearer' }]
const actions = [{ label: 'Nur benachrichtigen', value: 'notify' }, { label: 'Agent starten', value: 'agent' }]
const pending = ref('')
const busy = computed(() => Boolean(pending.value))
const hook = ref(null)
const history = ref([])
const secret = ref('')
const form = ref(null)
const changesRoute = computed(() => hook.value && (form.value.source !== hook.value.source || form.value.auth !== hook.value.auth))
const dirty = computed(() => Boolean(form.value) && JSON.stringify(form.value) !== JSON.stringify(draft(hook.value)))

function draft(saved) {
  return {
    source: saved?.source || 'local', auth: saved?.auth || 'hmac', action: saved?.action || 'notify',
    match: saved && Object.keys(saved.match).length ? JSON.stringify(saved.match, null, 2) : ''
  }
}

function parseObject(text) {
  try {
    const value = JSON.parse(text)
    if (value && typeof value === 'object' && !Array.isArray(value)) return value
  } catch { /* Show a controlled validation message on the field. */ }
  return null
}

const testInput = ref(null)
const testPayload = computed(() => parseObject(testInput.value))
const match = computed(() => {
  const value = parseObject(form.value.match.trim() || '{}')
  return value && Object.values(value).every(item => typeof item === 'string') ? value : null
})
const matchRule = () => Boolean(match.value) || 'Nur ein JSON-Objekt mit Textwerten ist zulässig.'

async function update(action, request) {
  if (busy.value) return
  pending.value = action
  try {
    const data = await request()
    hook.value = data.hook
    history.value = data.history
    form.value = draft(data.hook)
    if (!data.hook) testInput.value = null
    else if (testInput.value === null) testInput.value = '{}'
    if (action === 'save') {
      secret.value = data.secret || ''
      $q.notify({ type: 'positive', message: 'Webhook gespeichert' })
    } else if (action === 'test') {
      const { matched } = data.test
      const result = matched ? 'Filter passt' : 'Filter passt nicht'
      $q.notify({ type: matched ? 'positive' : 'warning', message: `Simulation: ${result}. Keine Zustellung oder Ausführung.` })
    }
  } catch {
    // The Axios interceptor reports errors. Keep the current draft.
  } finally { pending.value = '' }
}

function load() {
  return update('load', () => automations.fetchWebhook(props.automationId))
}

function test() {
  if (dirty.value || !testPayload.value) return
  return update('test', () => automations.testWebhook(props.automationId, testPayload.value))
}

const queueWarning = computed(() => hook.value?.source === 'relay' ? ' Das Relay löscht ausstehende Zustellungen für diese URL.' : '')

async function save(rotate) {
  if (busy.value || !match.value) return
  if ((rotate || changesRoute.value) && !await confirm(
    `Die bisherige URL und der Schlüssel werden ungültig.${queueWarning.value} Aktualisiere anschließend beides beim Absender.`,
    'URL und Schlüssel ersetzen?', { okLabel: 'Ersetzen' }
  )) return
  const payload = { ...form.value, match: match.value }
  if (rotate) payload.rotate = true
  await update('save', () => automations.saveWebhook(props.automationId, payload))
}

async function remove() {
  if (!await confirm(`Der Absender kann keine Ereignisse mehr zustellen.${queueWarning.value}`, 'Webhook löschen?', { okLabel: 'Löschen', okColor: 'negative' })) return
  await update('delete', () => withRemovalNotice(() => automations.deleteWebhook(props.automationId), { success: 'Webhook gelöscht' }))
}

async function close() {
  if (dirty.value && !await confirm('Ungespeicherte Eingaben verwerfen?', 'Webhook schließen?', { okLabel: 'Verwerfen' })) return
  emit('close')
}

async function copy(value, label) {
  try {
    await copyToClipboard(value)
    $q.notify({ type: 'positive', message: `${label} kopiert` })
  } catch {
    $q.notify({ type: 'negative', message: `${label} konnte nicht kopiert werden` })
  }
}

onMounted(load)
</script>
