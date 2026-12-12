<template>
  <section>
    <header class="settings-section-header">
      <div>
        <h2 class="text-h6 text-weight-bold q-my-none">Computer</h2>
        <p class="text-body2 app-muted q-mb-none q-mt-xs">Shell-Verhalten einstellen und verbundene Computer verwalten.</p>
      </div>
    </header>
    <q-tabs v-model="tab" dense no-caps align="left" active-color="primary" indicator-color="primary" class="q-mb-lg">
      <q-tab name="settings" label="Einstellungen" icon="settings" />
      <q-tab name="devices" label="Geräte" icon="computer" />
    </q-tabs>
    <q-tab-panels v-model="tab" class="bg-transparent">
      <q-tab-panel name="settings" class="q-pa-none">
        <header class="settings-section-header">
          <div>
            <h3 class="text-h6 text-weight-bold q-my-none">Shell</h3>
            <p class="text-body2 app-muted q-mb-none q-mt-xs">Persönliche Einstellung für Shell-Aufrufe auf allen Computern.</p>
          </div>
          <q-btn
            color="primary" unelevated no-caps icon="save" label="Speichern"
            :loading="preferences.saving" :disable="blocked || !dirty || !validDelay" @click="save"
          />
        </header>
        <div v-if="preferences.loadFailed" class="text-body2 app-muted q-mb-md" role="status">
          Die Shell-Einstellungen konnten nicht geladen werden.
          <q-btn flat no-caps color="primary" label="Erneut laden" @click="load" />
        </div>
        <q-card flat class="app-surface">
          <q-card-section>
            <q-toggle
              :model-value="autoBackground" label="Shell-Aufrufe automatisch im Hintergrund fortsetzen"
              :disable="blocked" @update:model-value="setAutoBackground"
            />
            <q-input
              v-model.number="delay" class="q-mt-md" outlined type="number"
              min="1" :max="MAX_SHELL_BACKGROUND_AFTER_SECONDS" step="1" label="Wartezeit im Vordergrund (Sekunden)"
              :disable="blocked || !autoBackground"
              :error="autoBackground && !validDelay"
              :error-message="`Bitte eine ganze Zahl von 1 bis ${MAX_SHELL_BACKGROUND_AFTER_SECONDS} eingeben.`"
            />
            <p class="text-body2 app-muted q-mb-none q-mt-sm">Danach läuft der Befehl im Hintergrund weiter. Das Laufzeitlimit bleibt unverändert.</p>
          </q-card-section>
        </q-card>
      </q-tab-panel>
      <q-tab-panel name="devices" class="q-pa-none">
        <ExecutionAgentSettingsPage />
      </q-tab-panel>
    </q-tab-panels>
  </section>
</template>

<script setup>
import { useQuasar } from 'quasar'
import { computed, onMounted, ref } from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import { useConfirm } from 'src/composables/confirm'
import {
  DEFAULT_SHELL_BACKGROUND_AFTER_SECONDS, MAX_SHELL_BACKGROUND_AFTER_SECONDS, useUserPreferencesStore
} from 'src/features/settings/user-preferences-store'
import ExecutionAgentSettingsPage from './ExecutionAgentSettingsPage.vue'

const $q = useQuasar()
const { confirm } = useConfirm()
const preferences = useUserPreferencesStore()
const route = useRoute()
const router = useRouter()
const tab = computed({
  get: () => route.query.tab === 'devices' ? 'devices' : 'settings',
  set: (value) => router.replace({ query: { ...route.query, tab: value } })
})
const autoBackground = ref(true)
const delay = ref(DEFAULT_SHELL_BACKGROUND_AFTER_SECONDS)
const blocked = computed(() => preferences.loading || preferences.saving || !preferences.loaded || preferences.loadFailed)
const dirty = computed(() => preferences.loaded && (
  autoBackground.value !== preferences.shellAutoBackground || delay.value !== preferences.shellBackgroundAfterSeconds
))
const validDelay = computed(() => Number.isInteger(delay.value) && delay.value >= 1 && delay.value <= MAX_SHELL_BACKGROUND_AFTER_SECONDS)

function reset() {
  autoBackground.value = preferences.shellAutoBackground
  delay.value = preferences.shellBackgroundAfterSeconds
}

function setAutoBackground(enabled) {
  autoBackground.value = enabled
  if (!enabled && !validDelay.value) delay.value = preferences.shellBackgroundAfterSeconds
}

async function load() {
  try {
    await preferences.fetchSettings()
    reset()
  } catch { /* Central API toast. */ }
}

async function save() {
  if (blocked.value || !dirty.value || !validDelay.value) return
  try {
    await preferences.saveSettings({ shellAutoBackground: autoBackground.value, shellBackgroundAfterSeconds: delay.value })
    reset()
    $q.notify({ type: 'positive', message: 'Shell-Einstellungen gespeichert.' })
  } catch { /* Central API toast. */ }
}

onMounted(load)
onBeforeRouteLeave(() => !preferences.saving && (!dirty.value || confirm(
  'Sollen die ungespeicherten Änderungen verworfen werden?', 'Änderungen verwerfen?', { okLabel: 'Verwerfen' }
)))
</script>
