<template>
  <q-dialog :model-value="modelValue" :maximized="$q.screen.lt.sm" :persistent="saving || testing" @hide="close">
    <q-card class="integration-dialog app-surface column">
      <q-card-section class="row items-center no-wrap">
        <div class="text-h6 col">Teams-Relay konfigurieren</div>
        <q-btn flat round dense icon="close" aria-label="Dialog schließen" :disable="saving || testing" @click="close" />
      </q-card-section>
      <q-separator />
      <q-form ref="formRef" class="col column no-wrap" @submit.prevent="save">
        <q-card-section class="col scroll q-gutter-md">
          <q-banner rounded class="app-surface-tonal">
            MatoLoop verbindet sich ausgehend mit einem separat betriebenen HTTPS-Relay.
            Microsoft und das Relay können die übertragenen Inhalte sehen.
            <div v-if="saved?.managed">Die Verbindungsdaten änderst du unter Administration → Kommunikation → Relay.</div>
          </q-banner>
          <div v-if="loadFailed" class="text-body2 app-muted" role="status">
            <span v-if="!saved">Die Konfiguration konnte nicht geladen werden.</span>
            <q-btn flat dense no-caps color="primary" label="Konfiguration erneut laden" @click="load" />
          </div>
          <q-input v-model="form.relayUrl" dense outlined label="Relay-URL" placeholder="https://teams.example.org" :rules="[required]" :disable="loading" :readonly="saved?.managed" />
          <q-input v-model="form.tenantId" dense outlined label="Microsoft-Mandanten-ID" :rules="[uuidRule]" :disable="loading" :readonly="saved?.managed" />
          <q-input v-model="form.appId" dense outlined label="Microsoft-App-ID" :rules="[uuidRule]" :disable="loading" :readonly="saved?.managed" />
          <q-input v-if="!saved?.managed"
            v-model="form.token" dense outlined type="password"
            :label="saved?.hasCredential ? 'Neuer Relay-Token (optional)' : 'Relay-Token'"
            hint="Mindestens 43 Zeichen. Bei einer neuen Relay-URL ist ein neuer Token erforderlich."
            :rules="[tokenRule]" :disable="loading"
          />
          <q-toggle v-model="form.streamingEnabled" label="Live-Antworten in Teams" :disable="loading || saving" />
          <div v-if="bindingChanged" class="text-body2 app-muted">
            Änderungen an Relay-URL, Microsoft-IDs oder Token setzen vorhandene Teams-Kopplungen zurück.
          </div>
          <q-banner v-if="connection" rounded class="app-surface-tonal" role="status">
            Relay erreichbar. {{ connection.receiverOnline ? 'MatoLoop-Empfänger verbunden.' : 'Noch kein MatoLoop-Empfänger verbunden. Prüfe die globale Kanal- und Teams-Freigabe.' }}
            <div v-if="!connection.pairingLinkConfigured">
              Kopplungsbutton fehlt. {{ saved?.managed ? 'Hinterlege die HTTPS-Adresse von MatoLoop in den Grundeinstellungen.' : 'Setze MATO_TEAMS_MATOLOOP_URL auf dem Relay.' }}
            </div>
          </q-banner>
          <div>
            <q-btn outline no-caps icon="download" label="Teams-App-Paket exportieren"
              :disable="!saved?.appId || bindingChanged || loading || loadFailed || saving || testing"
              @click="showPackage = true" />
            <div class="text-caption app-muted q-mt-xs">Verwendet die gespeicherte Microsoft-App-ID.</div>
          </div>
        </q-card-section>
        <q-separator />
        <q-card-actions class="q-pa-md">
          <q-btn flat no-caps label="Abbrechen" :disable="saving || testing" @click="close" />
          <q-btn outline no-caps label="Gespeicherte Verbindung testen" :disable="!saved?.hasCredential || saving || loading" :loading="testing" @click="test" />
          <q-space />
          <q-btn unelevated no-caps color="primary" type="submit" label="Speichern" :loading="saving" :disable="loading || loadFailed || testing" />
        </q-card-actions>
      </q-form>
      <q-inner-loading :showing="loading" />
    </q-card>
  </q-dialog>
  <TeamsPackageDialog v-if="showPackage" @close="showPackage = false" />
</template>

<script setup>
import { computed, reactive, ref, watch } from 'vue'
import { useQuasar } from 'quasar'
import { useConfirm } from 'src/composables/confirm'
import { useChannelStore } from 'stores/channels'
import TeamsPackageDialog from './TeamsPackageDialog.vue'

defineOptions({ name: 'TeamsRelayDialog' })
const props = defineProps({ modelValue: { type: Boolean, required: true } })
const emit = defineEmits(['update:modelValue'])
const $q = useQuasar()
const { confirm } = useConfirm()
const channels = useChannelStore()
const formRef = ref(null)
const form = reactive({ relayUrl: '', tenantId: '', appId: '', token: '', streamingEnabled: true })
const saved = ref(null)
const connection = ref(null)
const loading = ref(false)
const loadFailed = ref(false)
const saving = ref(false)
const testing = ref(false)
const showPackage = ref(false)
const normalizedRelayUrl = computed(() => form.relayUrl.trim().replace(/\/+$/, ''))
const bindingChanged = computed(() => saved.value?.hasCredential && (
  Boolean(form.token) || normalizedRelayUrl.value !== saved.value.relayUrl ||
  form.appId.toLowerCase() !== saved.value.appId || form.tenantId.toLowerCase() !== saved.value.tenantId
))

const required = (value) => Boolean(String(value || '').trim()) || 'Pflichtfeld'
const uuidRule = (value) => /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value) || 'Gültige UUID erforderlich'
const tokenRule = (value) => ((!value && saved.value?.hasCredential && saved.value.relayUrl === normalizedRelayUrl.value) || value.length >= 43) || 'Mindestens 43 Zeichen erforderlich'

function close() {
  if (!saving.value && !testing.value) {
    form.token = ''
    emit('update:modelValue', false)
  }
}

async function load() {
  loading.value = true
  loadFailed.value = false
  try {
    saved.value = await channels.fetchTeamsConfiguration()
    Object.assign(form, {
      relayUrl: saved.value.relayUrl || '', tenantId: saved.value.tenantId || '',
      appId: saved.value.appId || '', token: '', streamingEnabled: saved.value.streamingEnabled ?? true
    })
  } catch {
    loadFailed.value = true
  } finally {
    loading.value = false
  }
}

async function save() {
  if (loading.value || loadFailed.value || saving.value || testing.value) return
  if (!await formRef.value?.validate()) return
  if (bindingChanged.value && !await confirm(
    'Die Konfiguration ändern und alle vorhandenen Teams-Kopplungen zurücksetzen?',
    'Teams-Konfiguration ändern', { okLabel: 'Ändern' }
  )) return
  saving.value = true
  connection.value = null
  try {
    const payload = { ...form, relayUrl: form.relayUrl.trim() }
    if (!payload.token) delete payload.token
    saved.value = await channels.saveTeamsConfiguration(payload)
    form.token = ''
    $q.notify({ type: 'positive', message: 'Teams-Relay gespeichert' })
  } catch {
    // The central Axios interceptor displays the error.
  } finally {
    saving.value = false
  }
}

async function test() {
  testing.value = true
  connection.value = null
  try {
    connection.value = await channels.testTeamsConfiguration()
  } catch {
    // The central Axios interceptor displays the error.
  } finally {
    testing.value = false
  }
}

watch(() => props.modelValue, (open) => {
  connection.value = null
  if (open) void load()
  else {
    form.token = ''
    showPackage.value = false
  }
})
</script>
