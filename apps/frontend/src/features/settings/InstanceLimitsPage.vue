<template>
  <section>
    <header class="settings-section-header">
      <div>
        <h2 class="text-h6 text-weight-bold q-my-none">Instanzlimits</h2>
        <p class="text-body2 app-muted q-mb-none q-mt-xs">
          Globale Grenzen für Dateien, Medien und Modellkontext verwalten.
        </p>
      </div>
      <q-btn
        unelevated
        no-caps
        color="primary"
        icon="save"
        label="Speichern"
        :loading="settings.saving"
        :disable="settings.loading || !settings.loaded"
        @click="save"
      />
    </header>

    <div v-if="settings.loadFailed && !settings.loaded" class="text-body2 app-muted">
      Die Instanzlimits konnten nicht geladen werden.
      <q-btn flat no-caps color="primary" label="Erneut laden" @click="load" />
    </div>

    <q-form v-else ref="formRef" @submit.prevent="save">
      <q-card flat class="app-surface q-mb-md">
        <q-card-section>
          <div class="text-subtitle1 text-weight-bold">Uploads und Speicher</div>
          <div class="text-caption app-muted">
            Die Uploadlimits legen fest, wie viele Dateien du pro Nachricht anhängen kannst und wie groß sie sein dürfen.
            MatoLoop wählt automatisch aus, welche Anhänge das KI-Modell für die jeweilige Antwort erhält.
          </div>
          <div class="text-caption app-muted">Das optionale Benutzerlimit gilt pro Benutzer für Dateien und Versionen aller eigenen Sessions, einschließlich Projekt-Sessions.</div>
        </q-card-section>
        <q-separator />
        <q-card-section class="row q-col-gutter-md">
          <q-input dense v-model.number="form.maxUploadMib" class="col-12 col-sm-6" outlined type="number" label="Maximale Uploadgröße (MiB)" :rules="[range(1, 1024)]" />
          <q-input dense v-model.number="form.maxAttachmentsPerMessage" class="col-12 col-sm-6" outlined type="number" label="Anhänge pro Nachricht" :rules="[range(1, 16)]" />
          <q-input dense v-model.number="form.maxMessageUploadMib" class="col-12 col-sm-6" outlined type="number" label="Gesamtgröße pro Nachricht (MiB)" :rules="[range(1, 1024)]" />
          <q-input dense v-model.number="form.userQuotaMib" class="col-12 col-sm-6" outlined clearable type="number" label="Benutzer-Speicherlimit (MiB)" hint="Leer lassen für unbegrenzten Speicher." :rules="[optionalQuota]" />
        </q-card-section>
      </q-card>

      <q-card flat class="app-surface q-mb-md">
        <q-card-section><div class="text-subtitle1 text-weight-bold">Vorschau und Bearbeitung</div></q-card-section>
        <q-separator />
        <q-card-section class="row q-col-gutter-md">
          <q-input dense v-model.number="form.maxImagePreviewMib" class="col-12 col-sm-6" outlined type="number" label="Bildvorschau (MiB)" :rules="[range(1, 64)]" />
          <q-input dense v-model.number="form.maxEditableTextMib" class="col-12 col-sm-6" outlined type="number" label="Editierbare Textdatei (MiB)" :rules="[range(1, 16)]" />
        </q-card-section>
      </q-card>

      <q-card flat class="app-surface q-mb-md">
        <q-card-section><div class="text-subtitle1 text-weight-bold">Medien und Dokumente</div></q-card-section>
        <q-separator />
        <q-card-section class="row q-col-gutter-md">
          <q-input dense v-model.number="form.maxAudioDurationSeconds" class="col-12 col-sm-6" outlined type="number" label="Maximale Audiodauer (Sekunden)" :rules="[range(1, 3600)]" />
          <q-input dense v-model.number="form.maxVideoDurationSeconds" class="col-12 col-sm-6" outlined type="number" label="Maximale Videodauer (Sekunden)" :rules="[range(1, 900)]" />
          <q-input dense v-model.number="form.maxExtractedCharacters" class="col-12 col-sm-6" outlined type="number" label="Extrahierte Zeichen" :rules="[range(1000, 10000000)]" />
          <q-input dense v-model.number="form.maxPdfPages" class="col-12 col-sm-6" outlined type="number" label="PDF-Seiten" :rules="[range(1, 5000)]" />
          <q-input dense v-model.number="form.maxWorkbookSheets" class="col-12 col-sm-6" outlined type="number" label="Tabellenblätter" :rules="[range(1, 500)]" />
          <q-input dense v-model.number="form.maxWorkbookCells" class="col-12 col-sm-6" outlined type="number" label="Tabellenzellen" :rules="[range(1000, 5000000)]" />
          <q-input dense v-model.number="form.maxPresentationSlides" class="col-12 col-sm-6" outlined type="number" label="Präsentationsfolien" :rules="[range(1, 2000)]" />
        </q-card-section>
      </q-card>

      <q-card flat class="app-surface q-mb-md">
        <q-card-section><div class="text-subtitle1 text-weight-bold">Archive</div></q-card-section>
        <q-separator />
        <q-card-section class="row q-col-gutter-md">
          <q-input dense v-model.number="form.maxArchiveEntries" class="col-12 col-sm-6" outlined type="number" label="Archiveinträge" :rules="[range(1, 20000)]" />
          <q-input dense v-model.number="form.maxArchiveUncompressedMib" class="col-12 col-sm-6" outlined type="number" label="Entpackte Gesamtgröße (MiB)" :rules="[range(1, 1024)]" />
          <q-input dense v-model.number="form.maxArchiveEntryMib" class="col-12 col-sm-6" outlined type="number" label="Einzeldatei im Archiv (MiB)" :rules="[range(1, 256)]" />
          <q-input dense v-model.number="form.maxArchiveCompressionRatio" class="col-12 col-sm-6" outlined type="number" label="Kompressionsverhältnis" :rules="[range(1, 500)]" />
        </q-card-section>
      </q-card>

      <q-card flat class="app-surface">
        <q-card-section>
          <div class="text-subtitle1 text-weight-bold">Integrationsübersicht</div>
          <div class="text-caption app-muted">
            Kleinere Werte sparen Tokens im Modellkontext. Mit 0 schaltest du nur die Übersicht aus.
            Die Toolsuche bleibt verfügbar.
          </div>
        </q-card-section>
        <q-separator />
        <q-card-section class="row q-col-gutter-md">
          <q-input
            dense v-model.number="form.maxIntegrationOverviewCharacters" class="col-12 col-sm-6" outlined
            type="number" name="maxIntegrationOverviewCharacters" label="Maximale Länge (Zeichen)"
            min="0" max="65536" :rules="[range(0, 65536)]"
          />
        </q-card-section>
      </q-card>
    </q-form>
  </section>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { useQuasar } from 'quasar'
import { INSTANCE_LIMIT_DEFAULTS, useInstanceLimitsStore } from 'stores/instance-limits'

defineOptions({ name: 'InstanceLimitsPage' })

const $q = useQuasar()
const settings = useInstanceLimitsStore()
const formRef = ref(null)
const form = reactive(Object.fromEntries(Object.keys(INSTANCE_LIMIT_DEFAULTS).map(key => [key, settings[key]])))
const range = (minimum, maximum) => (value) => (
  value !== '' && value !== null && Number.isInteger(Number(value)) && Number(value) >= minimum && Number(value) <= maximum
) || `Wert zwischen ${minimum.toLocaleString('de')} und ${maximum.toLocaleString('de')} erforderlich.`
const optionalQuota = (value) => value === null || value === '' || range(1, 102400)(value)

function assignForm(data) {
  for (const key of Object.keys(INSTANCE_LIMIT_DEFAULTS)) {
    form[key] = data[key] === null ? null : Number(data[key])
  }
}

async function load() {
  try {
    assignForm(await settings.fetchSettings())
  } catch {
    // The central API interceptor displays the error.
  }
}

async function save() {
  if (!await formRef.value?.validate()) return
  try {
    assignForm(await settings.saveSettings({
      ...form,
      userQuotaMib: form.userQuotaMib === '' ? null : form.userQuotaMib
    }))
    $q.notify({ type: 'positive', message: 'Instanzlimits gespeichert.' })
  } catch {
    // The central API interceptor displays the error.
  }
}

onMounted(load)
</script>
