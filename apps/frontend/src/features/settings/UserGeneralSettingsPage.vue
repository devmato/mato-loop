<template>
  <section>
    <header class="settings-section-header">
      <div>
        <h2 class="text-h6 text-weight-bold q-my-none">Grundeinstellungen</h2>
        <p class="text-body2 app-muted q-mb-none q-mt-xs">Persönliche Vorgaben für Sprache, Anzeige, Benachrichtigungen, Navigation und Papierkorb.</p>
      </div>
      <q-btn color="primary" unelevated no-caps icon="save" label="Speichern" :loading="settings.saving" :disable="!canSave" @click="save" />
    </header>
    <div v-if="settings.loadFailed" class="text-body2 app-muted q-mb-md">
      Die Grundeinstellungen konnten nicht geladen werden.
      <q-btn flat no-caps color="primary" label="Erneut laden" @click="load" />
    </div>
    <q-card flat class="app-surface">
      <q-card-section>
        <h3 class="text-subtitle1 text-weight-medium q-my-none q-mb-md"><q-icon name="language" color="primary" class="q-mr-sm" />Sprache</h3>
        <AppSelect v-model="language" outlined emit-value map-options use-input label="Bevorzugte Sprache" :options="languageOptions" :disable="disabled" @new-value="addLanguage" />
        <p class="text-body2 app-muted q-mb-none q-mt-md">Vorgabe für Chatantworten, Transkriptionen und die Browser-Sprache von Jina Reader. Eine ausdrücklich angegebene Sprache hat Vorrang. Bei „Automatisch“ folgt der Chat deinem persönlichen Sprachprofil, sonst deiner Anfrage; Dienste verwenden ihre Erkennung oder Vorgabe. Keine Übersetzung abgerufener Inhalte oder Änderung der Oberflächensprache.</p>
        <p class="text-caption app-muted q-mb-none">Weitere Sprachen können als BCP-47-Kürzel eingegeben werden, zum Beispiel de-CH. Die Unterstützung hängt vom Dienst ab.</p>
      </q-card-section>
    </q-card>
    <q-card flat class="app-surface q-mt-md">
      <q-card-section>
        <h3 class="text-subtitle1 text-weight-medium q-my-none q-mb-md"><q-icon name="chat_bubble_outline" color="primary" class="q-mr-sm" />Chat &amp; Anzeige</h3>
        <AppSelect v-model="messageSize" outlined emit-value map-options label="Nachrichtengröße" :options="[{ label: 'Standard', value: 'standard' }, { label: 'Klein', value: 'small' }]" :disable="disabled" />
        <p class="text-body2 app-muted q-mb-none q-mt-md">Gilt für alle Sessions deines Kontos. „Klein“ reduziert Schriftgröße und Abstände der Nachrichten sowie die Schriftgröße im Eingabefeld am Desktop.</p>
      </q-card-section>
      <q-separator />
      <q-card-section>
        <q-toggle v-model="composerStatusEnabled" label="Statuszeile im Composer anzeigen" :disable="disabled" />
        <p class="text-body2 app-muted q-mb-none q-mt-sm">Zeigt Kontextbelegung, Cache-Quote und verfügbares Codex-Kontingent. Auf dem Handy bleibt die Zeile ausgeblendet.</p>
      </q-card-section>
      <q-separator />
      <q-card-section>
        <q-toggle v-model="chatEventsEnabled" label="Ereignisse im Chatverlauf anzeigen" :disable="disabled" />
        <p class="text-body2 app-muted q-mb-none q-mt-sm">Trennlinien markieren Modell- und Profilwechsel, die Modellauswahl durch Adaptive und Kontextverdichtungen.</p>
      </q-card-section>
    </q-card>
    <q-card flat class="app-surface q-mt-md">
      <q-card-section>
        <h3 class="text-subtitle1 text-weight-medium q-my-none q-mb-sm"><q-icon name="notifications" color="primary" class="q-mr-sm" />Benachrichtigungen</h3>
        <AppSelect v-model="notificationMode" outlined emit-value map-options label="In-App-Benachrichtigungen" :options="notificationModeOptions" :disable="disabled" />
        <p class="text-body2 app-muted q-mb-none q-mt-sm">MatoLoop blendet Antworten, Rückfragen und Freigabeanfragen aus anderen Chats ein. Die Einstellung gilt für dein Konto.</p>
        <div v-if="draft.inAppNotificationsEnabled" class="q-ml-md q-mt-md">
          <AppSelect v-model="inAppNotificationSeconds" outlined emit-value map-options label="Anzeigedauer" :options="notificationDurationOptions" :disable="disabled" />
          <q-toggle v-model="inAppRequestsPersistent" class="q-mt-md" label="Offene Anfragen eingeblendet lassen" :disable="disabled" />
          <p class="text-body2 app-muted q-mb-none q-mt-sm">Rückfragen und Freigabeanfragen bleiben unabhängig von der Anzeigedauer sichtbar, bis du die Benachrichtigung schließt oder die Anfrage erledigt ist.</p>
        </div>
      </q-card-section>
    </q-card>
    <q-card flat class="app-surface q-mt-md">
      <q-card-section>
        <h3 class="text-subtitle1 text-weight-medium q-my-none q-mb-md"><q-icon name="tab" color="primary" class="q-mr-sm" />Sessions &amp; Navigation</h3>
        <AppSelect v-model="sessionsPosition" outlined emit-value map-options label="Position der Sessions" :options="sessionsPositionOptions" :disable="disabled" />
        <p class="text-body2 app-muted q-mb-none q-mt-md">Zeige den Bereich Sessions über oder unter den Projekten in der Seitenleiste. Sessions innerhalb eines Projekts bleiben beim jeweiligen Projekt.</p>
      </q-card-section>
      <q-separator />
      <q-card-section>
        <q-input v-model.number="sessionsPageSize" outlined type="number" min="1" max="100" step="1" label="Sessions pro Ladeschritt" :rules="[() => validSessionsPageSize || 'Bitte eine ganze Zahl von 1 bis 100 eingeben.']" :disable="disabled" />
        <p class="text-body2 app-muted q-mb-none">Anzahl beim ersten Laden und bei „Mehr anzeigen“ in der Seitenleiste, auch innerhalb von Projekten. Standard: 8. Änderungen gelten ab dem nächsten Laden; bereits geladene Sessions bleiben sichtbar.</p>
      </q-card-section>
      <q-separator />
      <q-card-section>
        <q-toggle v-model="sessionTabsEnabled" label="Session-Tab-Leiste anzeigen" :disable="disabled" />
        <p class="text-body2 app-muted q-mb-none q-mt-sm">Optional auf Desktop und Tablet, auf dem Handy ausgeblendet. Ein Klick öffnet eine Vorschau; Doppelklick, „In neuem Tab öffnen“ oder die erste Eingabe behalten den Tab. Das Schließen eines Tabs löscht weder Session noch Entwurf.</p>
        <div v-if="sessionTabsEnabled" class="q-ml-md q-mt-md">
          <div class="row q-col-gutter-md">
            <AppSelect v-model="sessionTabsPosition" class="col-12 col-sm-6" outlined emit-value map-options label="Position der Session-Tab-Leiste" :options="[{ label: 'Oben', value: 'top' }, { label: 'Unten', value: 'bottom' }]" :disable="disabled" />
            <AppSelect v-model="sessionTabsOrder" class="col-12 col-sm-6" outlined emit-value map-options label="Session-Tabs sortieren" :options="[{ label: 'Nach Projekt', value: 'project' }, { label: 'Nach Hinzufügen', value: 'added' }]" :disable="disabled" />
          </div>
          <q-input v-model.number="sessionTabsLimit" class="q-mt-md" outlined type="number" min="1" :max="MAX_SESSION_TABS_LIMIT" step="1" label="Maximal offene Session-Tabs" :rules="[() => validSessionTabsLimit || `Bitte eine ganze Zahl von 1 bis ${MAX_SESSION_TABS_LIMIT} eingeben.`]" :disable="disabled" />
          <p class="text-body2 app-muted q-mb-none">Standard: {{ DEFAULT_SESSION_TABS_LIMIT }}. Beim Öffnen eines neuen Tabs machen die am längsten nicht genutzten Tabs Platz. Laufende Sessions und Entwürfe bleiben erhalten.</p>
        </div>
      </q-card-section>
    </q-card>
    <q-card flat class="app-surface q-mt-md">
      <q-card-section>
        <h3 class="text-subtitle1 text-weight-medium q-my-none q-mb-sm"><q-icon name="delete_outline" color="primary" class="q-mr-sm" />Papierkorb</h3>
        <q-toggle v-model="trashEnabled" label="Papierkorb verwenden" :disable="disabled" />
        <q-input v-if="trashEnabled" v-model.number="trashRetentionDays" class="q-ml-md q-mt-md" outlined type="number" min="1" max="3650" step="1" label="Aufbewahrung in Tagen" :rules="[() => validRetention || 'Bitte eine ganze Zahl von 1 bis 3650 eingeben.']" :disable="disabled" />
        <p class="text-body2 app-muted q-mb-none q-mt-sm">Standardmäßig ausgeschaltet; Vorgabe für die Aufbewahrung: 30 Tage. Änderungen gelten nur für künftige Löschvorgänge. Deaktivieren leert den Papierkorb nicht; vorhandene Einträge bleiben über die Seitenleiste bis zu ihrer festen Frist wiederherstellbar.</p>
      </q-card-section>
    </q-card>
  </section>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { useQuasar } from 'quasar'
import { onBeforeRouteLeave } from 'vue-router'
import AppSelect from 'src/shared/ui/AppSelect.vue'
import { useConfirm } from 'src/composables/confirm'
import { DEFAULT_SESSION_TABS_LIMIT, MAX_SESSION_TABS_LIMIT, useUserPreferencesStore } from './user-preferences-store'

const settings = useUserPreferencesStore()
const $q = useQuasar()
const { confirm } = useConfirm()
const language = ref(null)
const messageSize = ref('standard')
const composerStatusEnabled = ref(false)
const chatEventsEnabled = ref(true)
const notificationMode = ref(savedNotificationMode())
const inAppNotificationSeconds = ref(settings.inAppNotificationSeconds)
const inAppRequestsPersistent = ref(settings.inAppRequestsPersistent)
const notificationModeOptions = [
  { label: 'Aus', value: 'off' },
  { label: 'Nur Desktop', value: 'desktop' },
  { label: 'Desktop und Mobilgeräte', value: 'all' }
]
const notificationDurationOptions = [
  ...[10, 20, 30, 60].map(value => ({ label: `${value} Sekunden`, value })),
  { label: 'Unbegrenzt', value: 0 }
]
const sessionsPosition = ref('belowProjects')
const sessionsPageSize = ref(8)
const sessionTabsEnabled = ref(false)
const sessionTabsPosition = ref('bottom')
const sessionTabsOrder = ref('project')
const sessionTabsLimit = ref(DEFAULT_SESSION_TABS_LIMIT)
const validSessionTabsLimit = computed(() => Number.isInteger(sessionTabsLimit.value) && sessionTabsLimit.value >= 1 && sessionTabsLimit.value <= MAX_SESSION_TABS_LIMIT)
const sessionsPositionOptions = [
  { label: 'Unter den Projekten', value: 'belowProjects' },
  { label: 'Über den Projekten', value: 'aboveProjects' }
]
const trashEnabled = ref(false)
const trashRetentionDays = ref(30)
const validRetention = computed(() => Number.isInteger(trashRetentionDays.value) && trashRetentionDays.value >= 1 && trashRetentionDays.value <= 3650)
const validSessionsPageSize = computed(() => Number.isInteger(sessionsPageSize.value) && sessionsPageSize.value >= 1 && sessionsPageSize.value <= 100)
const disabled = computed(() => settings.loading || settings.saving || !settings.loaded || settings.loadFailed)
const draft = computed(() => ({
  preferredLanguage: language.value, messageSize: messageSize.value, composerStatusEnabled: composerStatusEnabled.value,
  chatEventsEnabled: chatEventsEnabled.value, sessionsPosition: sessionsPosition.value, sessionsPageSize: sessionsPageSize.value,
  inAppNotificationsEnabled: notificationMode.value !== 'off', inAppNotificationsMobile: notificationMode.value === 'all',
  inAppNotificationSeconds: inAppNotificationSeconds.value, inAppRequestsPersistent: inAppRequestsPersistent.value,
  sessionTabsEnabled: sessionTabsEnabled.value, sessionTabsPosition: sessionTabsPosition.value, sessionTabsOrder: sessionTabsOrder.value,
  sessionTabsLimit: sessionTabsEnabled.value ? sessionTabsLimit.value : settings.sessionTabsLimit,
  trashEnabled: trashEnabled.value, trashRetentionDays: trashEnabled.value ? trashRetentionDays.value : settings.trashRetentionDays
}))
const dirty = computed(() => settings.loaded && Object.entries(draft.value).some(([key, value]) => settings[key] !== value))
const canSave = computed(() => !disabled.value && dirty.value && validSessionsPageSize.value
  && (!trashEnabled.value || validRetention.value) && (!sessionTabsEnabled.value || validSessionTabsLimit.value))
const languagePattern = /^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$/
const languageOptions = computed(() => {
  const options = [{ label: 'Automatisch', value: null }, { label: 'Deutsch', value: 'de-DE' }, { label: 'Englisch', value: 'en-US' }]
  if (language.value && !options.some(option => option.value === language.value)) options.push({ label: language.value, value: language.value })
  return options
})
function addLanguage(value, done) {
  value = value.trim()
  if (value.length <= 35 && languagePattern.test(value)) done(value, 'add-unique')
  else {
    done()
    $q.notify({ type: 'negative', message: 'Bitte ein gültiges Sprachkürzel eingeben, zum Beispiel de-DE.' })
  }
}
async function load() {
  try { await settings.fetchSettings(); reset() }
  catch { /* Central API toast. */ }
}
async function save() {
  if (!canSave.value) return
  try {
    await settings.saveSettings(draft.value)
    reset()
    $q.notify({ type: 'positive', message: 'Grundeinstellungen gespeichert.' })
  } catch { /* Central API toast. */ }
}
function savedNotificationMode() {
  if (!settings.inAppNotificationsEnabled) return 'off'
  return settings.inAppNotificationsMobile ? 'all' : 'desktop'
}
function reset() {
  language.value = settings.preferredLanguage
  messageSize.value = settings.messageSize
  composerStatusEnabled.value = settings.composerStatusEnabled
  chatEventsEnabled.value = settings.chatEventsEnabled
  notificationMode.value = savedNotificationMode()
  inAppNotificationSeconds.value = settings.inAppNotificationSeconds
  inAppRequestsPersistent.value = settings.inAppRequestsPersistent
  sessionsPosition.value = settings.sessionsPosition
  sessionsPageSize.value = settings.sessionsPageSize
  sessionTabsEnabled.value = settings.sessionTabsEnabled
  sessionTabsPosition.value = settings.sessionTabsPosition
  sessionTabsOrder.value = settings.sessionTabsOrder
  sessionTabsLimit.value = settings.sessionTabsLimit
  trashEnabled.value = settings.trashEnabled
  trashRetentionDays.value = settings.trashRetentionDays
}
onMounted(load)
onBeforeRouteLeave(() => !settings.saving && (!dirty.value || confirm('Sollen die ungespeicherten Änderungen verworfen werden?', 'Änderungen verwerfen?', { okLabel: 'Verwerfen' })))
</script>
