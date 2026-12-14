<template>
  <section>
    <header class="settings-section-header">
      <div>
        <h2 class="text-h6 text-weight-bold q-my-none">Grundeinstellungen der Instanz</h2>
        <p class="text-body2 app-muted q-mb-none q-mt-xs">Instanzweite Grundeinstellungen verwalten.</p>
      </div>
      <q-btn unelevated no-caps color="primary" icon="save" label="Speichern" :loading="settings.saving" :disable="settings.loading || !settings.loaded" @click="save" />
    </header>
    <div v-if="settings.loadFailed && !settings.loaded" class="text-body2 app-muted">
      Die Grundeinstellungen konnten nicht geladen werden.
      <q-btn flat no-caps color="primary" label="Erneut laden" @click="load" />
    </div>
    <q-form v-else ref="formRef" @submit.prevent="save">
      <q-list separator class="app-surface rounded-borders">
        <q-item class="q-py-md">
          <q-item-section avatar top><q-icon name="link" color="primary" /></q-item-section>
          <q-item-section>
            <q-item-label class="text-subtitle2">Öffentliche Adresse</q-item-label>
            <q-item-label caption>Öffentlichen Ursprung dieser Instanz für OAuth-Anmeldungen festlegen.</q-item-label>
            <q-input class="q-mt-md" dense v-model.trim="publicBaseUrl" outlined type="url" label="Öffentliche MatoLoop-URL (optional)" placeholder="https://matoloop.example.com" maxlength="2083" :disable="settings.loading || settings.saving || !settings.loaded" :rules="[originRule]" lazy-rules hide-bottom-space hint="Basisadresse ohne Pfad. Leer lassen für die Umgebungsvariable oder automatische Erkennung. Änderungen gelten sofort für neue OAuth-Anmeldungen." persistent-hint />
          </q-item-section>
        </q-item>
        <q-item class="q-py-md">
          <q-item-section avatar top><q-icon name="system_update" color="primary" /></q-item-section>
          <q-item-section>
            <q-item-label class="text-subtitle2">Agents automatisch aktualisieren</q-item-label>
            <q-item-label caption>
              Instanzstandard für alle Computer. Einzelne Computer können die Einstellung überschreiben.
              Geprüft wird beim Verbinden und nach Änderungen der Update-Einstellungen. Beschäftigte Agents warten bis zur nächsten Prüfung oder einem manuellen Update.
            </q-item-label>
          </q-item-section>
          <q-item-section side top>
            <q-toggle v-model="agentAutoUpdateEnabled" color="primary" aria-label="Agents automatisch aktualisieren" :disable="settings.loading || settings.saving || !settings.loaded" />
          </q-item-section>
        </q-item>
        <q-item class="q-py-md">
          <q-item-section avatar top><q-icon name="compress" color="primary" /></q-item-section>
          <q-item-section>
            <q-item-label class="text-subtitle2">Gesprächskontext im Hintergrund verdichten</q-item-label>
            <q-item-label caption>Bereitet Zusammenfassungen langer Gespräche für alle Benutzer im Hintergrund vor. Das kann Wartezeit sparen, aber zusätzliche Tokens kosten. Ausgeschaltet wird der Kontext weiterhin bei Bedarf verdichtet.</q-item-label>
          </q-item-section>
          <q-item-section side top>
            <q-toggle v-model="backgroundCompactionEnabled" color="primary" aria-label="Gesprächskontext im Hintergrund verdichten" :disable="settings.loading || settings.saving || !settings.loaded" />
          </q-item-section>
        </q-item>
        <q-item class="q-py-md">
          <q-item-section avatar top><q-icon name="code" color="primary" /></q-item-section>
          <q-item-section>
            <q-item-label class="text-subtitle2">Vor interaktiven Inhalten im Chat warnen</q-item-label>
            <q-item-label caption>Fragt vor der Ausführung von JavaScript nach. Ohne Warnung starten sichtbare interaktive Inhalte in eigenen aktiven Chats automatisch.</q-item-label>
          </q-item-section>
          <q-item-section side top>
            <q-toggle v-model="warnChatInteractivePreview" color="primary" aria-label="Vor interaktiven Inhalten im Chat warnen" :disable="settings.loading || settings.saving || !settings.loaded" />
          </q-item-section>
        </q-item>
        <q-item class="q-py-md">
          <q-item-section avatar top><q-icon name="code" color="primary" /></q-item-section>
          <q-item-section>
            <q-item-label class="text-subtitle2">Vor HTML-Vorschau in Dateien warnen</q-item-label>
            <q-item-label caption>Fragt beim Wechsel in die HTML-Vorschau nach. Die Vorschau bleibt in beiden Fällen verfügbar.</q-item-label>
          </q-item-section>
          <q-item-section side top>
            <q-toggle v-model="warnFileHtmlPreview" color="primary" aria-label="Vor HTML-Vorschau in Dateien warnen" :disable="settings.loading || settings.saving || !settings.loaded" />
          </q-item-section>
        </q-item>
      </q-list>
    </q-form>
    <q-list separator class="app-surface rounded-borders q-mt-md">
      <q-item class="q-py-md" clickable :to="{ name: 'admin-providers', query: { tab: 'general' } }">
        <q-item-section avatar top><q-icon name="security" color="primary" /></q-item-section>
        <q-item-section>
          <q-item-label class="text-subtitle2">Modelltrennung</q-item-label>
          <q-item-label caption>Lege für jeden Provider fest, ob seine Modelle als privat oder öffentlich gelten. Bei aktiver Modelltrennung gelten dafür getrennte Tool-Rechte, Erinnerungen und persönliche Profilangaben.</q-item-label>
        </q-item-section>
        <q-item-section side><q-icon name="chevron_right" /></q-item-section>
      </q-item>
      <q-item class="q-py-md" clickable :to="{ name: 'admin-tools', query: { tab: 'general' } }">
        <q-item-section avatar top><q-icon name="verified_user" color="primary" /></q-item-section>
        <q-item-section>
          <q-item-label class="text-subtitle2">Freigabeverhalten</q-item-label>
          <q-item-label caption>Lege fest, welche Aktionen der Agent standardmäßig automatisch ausführt und wann er um Erlaubnis fragt.</q-item-label>
        </q-item-section>
        <q-item-section side><q-icon name="chevron_right" /></q-item-section>
      </q-item>
    </q-list>
  </section>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import { useQuasar } from 'quasar'
import { useGeneralSettingsStore } from 'src/features/settings/general-settings-store'

defineOptions({ name: 'GeneralSettingsPage' })
const settings = useGeneralSettingsStore()
const $q = useQuasar()
const formRef = ref(null)
const publicBaseUrl = ref(settings.publicBaseUrl || '')
const agentAutoUpdateEnabled = ref(settings.agentAutoUpdateEnabled)
const backgroundCompactionEnabled = ref(settings.backgroundCompactionEnabled)
const warnChatInteractivePreview = ref(settings.warnChatInteractivePreview)
const warnFileHtmlPreview = ref(settings.warnFileHtmlPreview)
function originRule(value) {
  if (!value) return true
  try {
    const url = new URL(value)
    if (['https:', 'http:'].includes(url.protocol) && !url.username && !url.password && !url.search && !url.hash && url.pathname === '/') return true
  } catch { /* Display the controlled validation message. */ }
  return 'Gib eine HTTP- oder HTTPS-Basisadresse ohne Zugangsdaten, Pfad, Abfrage oder Fragment ein.'
}
async function load() {
  try {
    await settings.fetchSettings()
    syncForm()
  } catch { /* Central API toast. */ }
}
function syncForm() {
  publicBaseUrl.value = settings.publicBaseUrl || ''
  agentAutoUpdateEnabled.value = settings.agentAutoUpdateEnabled
  backgroundCompactionEnabled.value = settings.backgroundCompactionEnabled
  warnChatInteractivePreview.value = settings.warnChatInteractivePreview
  warnFileHtmlPreview.value = settings.warnFileHtmlPreview
}
async function save() {
  if (settings.loading || settings.saving || !settings.loaded) return
  if (!await formRef.value?.validate()) return
  try {
    await settings.saveSettings({
      publicBaseUrl: publicBaseUrl.value, agentAutoUpdateEnabled: agentAutoUpdateEnabled.value,
      backgroundCompactionEnabled: backgroundCompactionEnabled.value,
      warnChatInteractivePreview: warnChatInteractivePreview.value, warnFileHtmlPreview: warnFileHtmlPreview.value
    })
    syncForm()
    $q.notify({ type: 'positive', message: 'Grundeinstellungen gespeichert.' })
  } catch { /* Central API toast. */ }
}
onMounted(load)
</script>
