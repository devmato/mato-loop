<template>
  <q-dialog :model-value="true" :persistent="saving" :transition-duration="0" @hide="emit('close')">
    <q-card class="file-create-dialog">
      <q-card-section>
        <div class="text-h6">Persönlicher Speicher</div>
        <div class="text-caption app-muted">
          Der Speicher gilt für alle Sessions. Vorhandene Dateien werden beim Wechsel nicht übertragen.
        </div>
      </q-card-section>
      <q-card-section class="q-pt-none q-gutter-y-md">
        <AppSelect v-model="provider" outlined dense emit-value map-options label="Speicherort" :options="providers" />
        <template v-if="provider === 'onedrive'">
          <AppSelect v-model="integrationId" outlined dense emit-value map-options label="OneDrive-Verbindung"
            :options="accounts" :loading="oneDrive.accountsLoading" />
          <div v-if="!oneDrive.accountsLoading && !accounts.length" class="text-caption" role="status">
            Richte unter „Integrationen“ eine persönliche Microsoft-365-Verbindung mit Dateizugriff ein.
          </div>
          <q-input v-model="folder" outlined dense label="OneDrive-Ordner" hint="Absoluter Pfad, z. B. /MatoLoop" />
        </template>
        <div v-if="workspace.hasDirtyEditors" role="alert">
          Speichere oder verwirf deine Dateiänderungen, bevor du den Speicher wechselst.
        </div>
      </q-card-section>
      <q-card-actions align="right" class="q-pa-md q-pt-none">
        <q-btn flat no-caps label="Abbrechen" :disable="saving" v-close-popup />
        <q-btn unelevated no-caps color="primary" label="Speichern" :disable="!valid" :loading="saving" @click="save" />
      </q-card-actions>
    </q-card>
  </q-dialog>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { useQuasar } from 'quasar'
import AppSelect from 'src/shared/ui/AppSelect.vue'
import { useOneDriveStore } from 'stores/onedrive'
import { useWorkspaceStore } from 'stores/workspace'

const emit = defineEmits(['close', 'saved'])
const $q = useQuasar()
const workspace = useWorkspaceStore()
const oneDrive = useOneDriveStore()
const providers = [{ value: 'builtin', label: 'Integrierter Speicher' }, { value: 'onedrive', label: 'OneDrive' }]
const provider = ref(workspace.storageSettings.provider)
const integrationId = ref(workspace.storageSettings.integrationId)
const folder = ref(workspace.storageSettings.folder || '/')
const saving = ref(false)
const accounts = computed(() => oneDrive.accounts.map(account => ({ label: account.name, value: account.id })))
const valid = computed(() => !workspace.hasDirtyEditors && (provider.value === 'builtin'
  || (accounts.value.some(account => account.value === integrationId.value) && folder.value.trim().startsWith('/'))))

watch(provider, value => {
  if (value === 'onedrive') void oneDrive.fetchAccounts().catch(() => {})
}, { immediate: true })

async function save() {
  if (!valid.value || saving.value) return
  saving.value = true
  try {
    await workspace.saveStorageSettings({
      provider: provider.value,
      integrationId: provider.value === 'onedrive' ? integrationId.value : null,
      folder: provider.value === 'onedrive' ? folder.value.trim() : '/'
    })
    $q.notify({ type: 'positive', message: 'Speicherort gespeichert.' })
    emit('saved')
    emit('close')
  } catch {
    // Keep the draft open; API failures are reported centrally.
  } finally {
    saving.value = false
  }
}
</script>
