<template>
  <q-dialog v-model="open" :transition-duration="0" :maximized="$q.screen.lt.sm" :persistent="admin.saving"
    aria-labelledby="apple-push-title" @hide="emit('close')">
    <q-card class="app-surface column no-wrap full-width">
      <q-card-section id="apple-push-title" class="text-h6">
        {{ current.source === 'web' ? 'Apple Push bearbeiten' : 'Apple Push einrichten' }}
      </q-card-section>
      <q-card-section class="col scroll">
        <q-form id="apple-push-form" class="q-gutter-md" @submit.prevent="save">
          <q-banner v-if="current.source === 'file'" rounded class="app-surface-tonal">
            Nach dem Speichern haben diese Einstellungen Vorrang vor den Serverdateien, auch wenn du Apple Push deaktivierst. Lade den Schlüssel hier erneut hoch.
          </q-banner>
          <q-toggle v-model="enabled" color="primary" label="Apple Push aktivieren" :disable="admin.saving" />
          <AppSelect v-model="environment" outlined emit-value map-options label="Umgebung"
            :options="environments" :disable="admin.saving" />
          <q-input v-model.trim="topic" dense outlined label="Bundle-ID der iOS-App" lazy-rules
            :rules="[validTopic]" :disable="admin.saving" />
          <q-input v-model.trim="teamId" dense outlined label="Apple Team-ID" lazy-rules
            :rules="[validId]" :disable="admin.saving" />
          <q-file :model-value="file" dense outlined clearable accept=".p8" :max-file-size="4096"
            :label="canReuse ? 'APNs-Schlüssel ersetzen (.p8)' : 'APNs-Schlüssel (.p8)'"
            :hint="canReuse ? 'Ohne neue Datei bleibt der gespeicherte Schlüssel erhalten.' : 'Datei auswählen oder hier ablegen (max. 4 KiB).'"
            :disable="admin.saving" @update:model-value="selectFile" @rejected="rejectFile" />
          <q-input v-model.trim="keyId" dense outlined label="Key-ID" lazy-rules :rules="[validId]" :disable="admin.saving" />
          <p v-if="rejected" class="text-negative" role="alert">Wähle eine .p8-Datei mit höchstens 4 KiB aus.</p>
          <p v-else-if="!file && needsFile" class="text-caption app-muted" role="status">Lade die zur Key-ID gehörende .p8-Datei hoch.</p>
          <p class="text-caption app-muted">Der Server speichert den Schlüssel verschlüsselt. Ob Apple die Angaben akzeptiert, prüfst du anschließend mit einer Testbenachrichtigung.</p>
        </q-form>
      </q-card-section>
      <q-card-actions align="right">
        <q-btn flat no-caps label="Abbrechen" :disable="admin.saving" @click="open = false" />
        <q-btn unelevated no-caps color="primary" type="submit" form="apple-push-form" label="Speichern"
          :disable="!file && needsFile" :loading="admin.saving" />
      </q-card-actions>
    </q-card>
  </q-dialog>
</template>

<script setup>
import { computed, ref } from 'vue'
import { useQuasar } from 'quasar'
import { useConfirm } from 'src/composables/confirm'
import AppSelect from 'src/shared/ui/AppSelect.vue'
import { useNativePushAdminStore } from './native-push-admin-store'

const emit = defineEmits(['close'])
const $q = useQuasar()
const { confirm } = useConfirm()
const admin = useNativePushAdminStore()
const current = admin.status
const open = ref(true)
const enabled = ref(current.source === 'none' || current.enabled)
const environments = [
  { value: 'sandbox', label: 'Sandbox (Entwicklung)' },
  { value: 'production', label: 'Produktion' }
]
const environment = ref(current.environment || 'sandbox')
const topic = ref(current.topic || '')
const teamId = ref(current.teamId || '')
const keyId = ref(current.keyId || '')
const file = ref(null)
const rejected = ref(false)
const canReuse = current.source === 'web' && current.configured
const needsFile = computed(() => !canReuse || keyId.value !== current.keyId)
const validId = value => /^[A-Z0-9]{10}$/.test(value) || 'Gib zehn Großbuchstaben oder Ziffern ein.'
const validTopic = value => (value.length <= 255 && /^[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$/.test(value)) || 'Gib die Bundle-ID aus dem signierten Build ein.'

function selectFile(selected) {
  rejected.value = false
  const replacing = file.value || canReuse
  file.value = selected
  const detected = selected?.name.match(/^AuthKey_([A-Z0-9]{10})\.p8$/i)
  if (detected) keyId.value = detected[1].toUpperCase()
  else if (!selected || replacing) keyId.value = selected ? '' : current.keyId || ''
}

function rejectFile() {
  selectFile(null)
  rejected.value = true
}

async function save() {
  if (admin.saving || (!file.value && needsFile.value)) return
  if (canReuse && file.value && !await confirm('Der bisherige Schlüssel wird in MatoLoop ersetzt. Bei Apple bleibt er gültig.', 'APNs-Schlüssel ersetzen?', { okLabel: 'Ersetzen' })) return
  try {
    const saved = await admin.save({
      enabled: enabled.value, environment: environment.value, topic: topic.value,
      team_id: teamId.value, key_id: keyId.value
    }, file.value)
    if (!saved) return
    open.value = false
    $q.notify({ type: 'positive', message: 'Apple-Push-Einstellungen gespeichert.' })
  } catch {
    // Keep the draft open; the API interceptor reports the failure.
  }
}
</script>
