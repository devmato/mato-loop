<template>
  <section>
    <header class="settings-section-header">
      <div>
        <h2 class="text-h6 text-weight-bold q-my-none">Computer</h2>
        <p class="text-body2 app-muted q-mb-none q-mt-xs">Änderungen gelten sofort für die gesamte Instanz.</p>
      </div>
      <q-btn flat no-caps color="primary" icon="refresh" label="Erneut laden" :loading="settings.loading" :disable="settings.saving" @click="load" />
    </header>
    <div v-if="settings.loadFailed" class="text-body2 app-muted" role="status">Die Computereinstellungen konnten nicht geladen werden.</div>
    <q-list v-else-if="settings.loaded" separator class="app-surface rounded-borders">
      <q-item v-for="field in fields" :key="field.key" class="q-py-md">
        <q-item-section avatar top><q-icon :name="field.icon" color="primary" /></q-item-section>
        <q-item-section>
          <q-item-label class="text-subtitle2">{{ field.label }}</q-item-label>
          <q-item-label caption>{{ field.caption }}</q-item-label>
          <q-input
            v-if="field.key === 'integratedComputerEnabled'"
            v-model.number="idleMinutes" dense outlined type="number" min="0" max="10080" step="1"
            class="q-mt-sm" hide-bottom-space label="Leerlauf (Min.)" hint="Danach Ruhezustand und Start bei Bedarf. 0 = immer an."
            :disable="settings.loading || settings.saving" :error="!idleValid" error-message="Ganze Zahl von 0 bis 10080 eingeben."
            @keyup.enter="saveIdleMinutes"
          >
            <template #append>
              <q-btn flat round dense icon="save" color="primary" aria-label="Leerlaufzeit speichern"
                :disable="!idleValid || idleMinutes === settings.integratedComputerIdleMinutes" @click="saveIdleMinutes" />
            </template>
          </q-input>
        </q-item-section>
        <q-item-section side top>
          <q-toggle
            :model-value="settings[field.key]" color="primary" :aria-label="field.label"
            :disable="settings.loading || settings.saving || field.disabled"
            @update:model-value="save(field, $event)"
          />
        </q-item-section>
      </q-item>
      <q-item class="q-py-md">
        <q-item-section avatar top><q-icon name="computer" :color="settings.personalComputersAllowed ? 'primary' : 'negative'" /></q-item-section>
        <q-item-section>
          <q-item-label class="text-subtitle2">Technischer Not-Aus für eigene Computer</q-item-label>
          <q-item-label caption>
            {{ settings.personalComputersAllowed ? 'Nicht aktiv. Es gelten die Gruppenrechte.' : 'Aktiv. Eigene Computer sind für alle Benutzer gesperrt.' }}
            Der integrierte Computer bleibt davon unberührt.
          </q-item-label>
          <div class="q-mt-sm">
            <q-btn outline no-caps :color="settings.personalComputersAllowed ? 'negative' : 'primary'"
              :label="settings.personalComputersAllowed ? 'Not-Aus auslösen' : 'Sperre aufheben'"
              :disable="settings.loading || settings.saving" @click="toggleEmergencyLock" />
          </div>
        </q-item-section>
      </q-item>
    </q-list>
  </section>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { useQuasar } from 'quasar'
import { useConfirm } from 'src/composables/confirm'
import { useGeneralSettingsStore } from 'src/features/settings/general-settings-store'
import { useExecutionAgentStore } from 'stores/execution-agents'
import { errorDescriptor } from 'src/utils/api-errors'

const $q = useQuasar()
const { confirm } = useConfirm()
const settings = useGeneralSettingsStore()
const agents = useExecutionAgentStore()
const idleMinutes = ref(settings.integratedComputerIdleMinutes)
const idleValid = computed(() => Number.isInteger(idleMinutes.value) && idleMinutes.value >= 0 && idleMinutes.value <= 10080)
function saveIdleMinutes() {
  if (idleValid.value) void save({ key: 'integratedComputerIdleMinutes' }, idleMinutes.value)
}
const status = {
  online: 'Dienst online. Jeder Benutzer erhält ein eigenes, privates Linux-Home-Verzeichnis ohne sudo-Rechte. Alle Benutzer teilen sich das Netzwerk, auch localhost.',
  offline: 'Dienst offline. Du kannst die Bereitstellung erst wieder ändern, wenn der Dienst online ist.',
  missing: 'Dienst nicht installiert. Du kannst die Bereitstellung nur ändern, wenn der Dienst online ist.'
}
const fields = computed(() => [
  {
    key: 'integratedComputerEnabled', icon: 'dns', label: 'Integrierten Computer bereitstellen',
    caption: status[settings.integratedComputerStatus], disabled: settings.integratedComputerStatus !== 'online',
    warning: 'Alle laufenden Prozesse aller Benutzer auf dem integrierten Computer werden beendet. Ungespeicherte Arbeit kann verloren gehen.',
    title: 'Integrierten Computer deaktivieren?'
  },
  {
    key: 'agentAutoUpdateEnabled', icon: 'system_update', label: 'Agents automatisch aktualisieren',
    caption: 'Standard für eigene Computer. Einzelne Computer können die Einstellung überschreiben. Geprüft wird beim Verbinden und nach Änderungen der Update-Einstellungen. Beschäftigte Agents warten bis zur nächsten Prüfung oder einem manuellen Update.'
  }
])

async function load() {
  try {
    await settings.fetchSettings()
    idleMinutes.value = settings.integratedComputerIdleMinutes
  } catch { /* Central API toast. */ }
}

async function toggleEmergencyLock() {
  const lock = settings.personalComputersAllowed
  if (!await confirm(
    lock
      ? 'Alle Verbindungen zu eigenen Computern werden getrennt und neue Verbindungen gesperrt. Laufende Vorgänge können abbrechen und ungespeicherte Arbeit kann verloren gehen.'
      : 'Benutzer mit dem entsprechenden Gruppenrecht können ihre Computer wieder verbinden und nutzen.',
    lock ? 'Not-Aus für eigene Computer auslösen?' : 'Sperre für eigene Computer aufheben?',
    lock ? { okLabel: 'Not-Aus auslösen' } : { okLabel: 'Sperre aufheben', okColor: 'primary' }
  )) return
  await save({ key: 'personalComputersAllowed' }, !lock)
}

async function save({ key, disabled, warning, title }, value) {
  if (disabled || settings.loading || settings.saving || settings[key] === value) return
  if (!value && warning && !await confirm(warning, title, { okLabel: 'Deaktivieren' })) return
  try {
    await settings.saveSettings({ [key]: value })
    $q.notify({ type: 'positive', message: 'Einstellung gespeichert.' })
    if (agents.loaded) void agents.fetchAll({ suppressErrorToast: true }, { reconcile: true }).catch(() => {})
  } catch (error) {
    if (errorDescriptor(error)?.code === 'executionAgent.integratedOffline') await load()
  }
}

onMounted(load)
</script>
