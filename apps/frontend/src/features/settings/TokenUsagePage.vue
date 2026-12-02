<template>
  <section>
    <header v-if="!admin" class="settings-section-header">
      <div>
        <h2 class="text-h6 text-weight-bold q-my-none">Tokenverbrauch</h2>
        <p class="text-body2 app-muted q-mb-none q-mt-xs">Vom Provider gemeldete Token pro Modellanfrage. Fehlende Angaben sind nicht enthalten.</p>
      </div>
    </header>
    <p v-else class="text-body2 app-muted q-mb-md">Vom Provider gemeldete Token pro Modellanfrage. Fehlende Angaben sind nicht enthalten.</p>
    <div class="row q-col-gutter-md q-mb-md">
      <div class="col-12 col-sm-6 col-lg-4">
        <AppSelect v-model="period" outlined emit-value map-options label="Zeitraum" :options="periods" :disable="usage.loading" />
      </div>
      <div v-if="admin" class="col-12 col-sm-6 col-lg-4">
        <AppSelect v-model="user" outlined clearable emit-value map-options label="Benutzer" :options="users" :disable="usage.loading" />
      </div>
      <div class="col-12 col-sm-6 col-lg-4">
        <AppSelect v-model="provider" outlined clearable emit-value map-options label="Provider" :options="providers" :disable="usage.loading" />
      </div>
      <div class="col-12 col-sm-6 col-lg-4">
        <AppSelect v-model="model" outlined clearable label="Modell" :options="models" :disable="usage.loading" />
      </div>
      <div class="col-12 col-sm-6 col-lg-4">
        <AppSelect v-model="purpose" outlined clearable emit-value map-options label="Zweck" :options="purposes" :disable="usage.loading" />
      </div>
    </div>
    <div v-if="usage.loadFailed" class="text-body2 app-muted" role="status">
      Der Tokenverbrauch konnte nicht geladen werden.
      <q-btn flat no-caps color="primary" label="Erneut laden" @click="load" />
    </div>
    <h3 v-if="!usage.loadFailed" class="text-subtitle1 text-weight-medium q-mb-sm">Summe nach Benutzer</h3>
    <q-table
      v-if="!usage.loadFailed"
      flat class="app-surface" :rows="summaryRows" :columns="summaryColumns" :loading="usage.loading"
      :grid="$q.screen.lt.md" row-key="user_id" v-model:pagination="summaryPagination"
      no-data-label="Für diesen Zeitraum liegen keine Daten vor."
    >
      <template v-if="$q.screen.lt.md" #top-right>
        <div class="row items-center no-wrap q-gutter-sm">
          <AppSelect v-model="summaryPagination.sortBy" outlined emit-value map-options label="Sortieren nach" :options="summarySortOptions" />
          <q-btn flat round :icon="summaryPagination.descending ? 'south' : 'north'"
            :aria-label="summaryPagination.descending ? 'Aufsteigend sortieren' : 'Absteigend sortieren'"
            @click="summaryPagination.descending = !summaryPagination.descending" />
        </div>
      </template>
    </q-table>
    <h3 v-if="!usage.loadFailed" class="text-subtitle1 text-weight-medium q-mb-sm q-mt-lg">Nach Provider, Modell und Zweck</h3>
    <q-table
      v-if="!usage.loadFailed"
      flat class="app-surface" :rows="rows" :columns="columns" :loading="usage.loading"
      :grid="$q.screen.lt.md" row-key="key" v-model:pagination="detailPagination"
      no-data-label="Für diesen Zeitraum liegen keine Daten vor."
    >
      <template v-if="$q.screen.lt.md" #top-right>
        <div class="row items-center no-wrap q-gutter-sm">
          <AppSelect v-model="detailPagination.sortBy" outlined emit-value map-options label="Sortieren nach" :options="sortOptions" />
          <q-btn flat round :icon="detailPagination.descending ? 'south' : 'north'"
            :aria-label="detailPagination.descending ? 'Aufsteigend sortieren' : 'Absteigend sortieren'"
            @click="detailPagination.descending = !detailPagination.descending" />
        </div>
      </template>
    </q-table>
    <p class="text-caption app-muted q-mt-md">
      Fehlende Eingabe- oder Ausgabewerte und unvollständige Versuche sind als unbekannt gezählt.
      Token sind keine Kosten. Bild-, Sprach-, Realtime- und Embedding-Schnittstellen sind nicht vollständig erfasst.
      Die Erfassung beginnt mit der Einführung dieser Funktion.
    </p>
  </section>
</template>

<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import AppSelect from 'src/shared/ui/AppSelect.vue'
import { useTokenUsageStore } from './token-usage-store'

const props = defineProps({ admin: { type: Boolean, default: false } })
const usage = useTokenUsageStore()
const period = ref('30')
const user = ref(null)
const provider = ref(null)
const model = ref(null)
const purpose = ref(null)
const summaryPagination = ref({ sortBy: 'username', descending: false, page: 1, rowsPerPage: 25 })
const detailPagination = ref({ sortBy: 'provider', descending: false, page: 1, rowsPerPage: 25 })
const periods = [
  { label: 'Letzte 7 Tage', value: '7' },
  { label: 'Letzte 30 Tage', value: '30' },
  { label: 'Letzte 365 Tage', value: '365' },
  { label: 'Gesamter Zeitraum', value: 'all' }
]
const labels = {
  chat: 'Chat', title: 'Titel', memory: 'Memory', session_summary: 'Session-Zusammenfassung',
  compaction: 'Kontextzusammenfassung', media_analysis: 'Medienanalyse', model_test: 'Modelltest'
}
const users = computed(() => [...new Map(usage.rows.map(row => [row.user_id, { value: row.user_id, label: row.username }])).values()].sort((a, b) => a.label.localeCompare(b.label, 'de')))
const providers = computed(() => [...new Map(usage.rows.map(row => [row.provider_id, { value: row.provider_id, label: row.provider_name }])).values()].sort((a, b) => a.label.localeCompare(b.label, 'de')))
const models = computed(() => [...new Set(usage.rows.map(row => row.model_id))].sort())
const purposes = computed(() => [...new Set(usage.rows.map(row => row.purpose))].sort().map(value => ({ value, label: labels[value] || value })))
const format = value => value == null ? 'Unbekannt' : value.toLocaleString('de-DE')
const rows = computed(() => usage.rows.filter(row => (!props.admin || !user.value || row.user_id === user.value) && (!provider.value || row.provider_id === provider.value) && (!model.value || row.model_id === model.value) && (!purpose.value || row.purpose === purpose.value)).map(row => ({
  ...row, key: JSON.stringify([row.user_id, row.provider_id, row.provider_name, row.model_id, row.purpose])
})))
const summaryRows = computed(() => {
  const users = new Map()
  for (const row of rows.value) {
    if (!users.has(row.user_id)) users.set(row.user_id, { user_id: row.user_id, username: row.username, input_tokens: null, output_tokens: null, attempts: 0, missing: 0 })
    const summary = users.get(row.user_id)
    if (row.input_tokens != null) summary.input_tokens = (summary.input_tokens ?? 0) + row.input_tokens
    if (row.output_tokens != null) summary.output_tokens = (summary.output_tokens ?? 0) + row.output_tokens
    summary.attempts += row.attempts
    summary.missing += row.missing
  }
  return [...users.values()]
})
const summaryColumns = [
  { name: 'username', label: 'Benutzer', field: 'username', align: 'left', sortable: true },
  { name: 'input', label: 'Eingabe', field: 'input_tokens', align: 'right', format, sortable: true },
  { name: 'output', label: 'Ausgabe', field: 'output_tokens', align: 'right', format, sortable: true },
  { name: 'attempts', label: 'Versuche', field: 'attempts', align: 'right', format, sortable: true },
  { name: 'missing', label: 'Unbekannt / unvollständig', field: 'missing', align: 'right', format, sortable: true }
]
const summarySortOptions = summaryColumns.map(column => ({ value: column.name, label: column.label }))
const columns = computed(() => [
  ...(props.admin ? [{ name: 'username', label: 'Benutzer', field: 'username', align: 'left', sortable: true }] : []),
  { name: 'provider', label: 'Provider', field: 'provider_name', align: 'left', sortable: true },
  { name: 'model', label: 'Modell', field: 'model_id', align: 'left', sortable: true },
  { name: 'purpose', label: 'Zweck', field: 'purpose', align: 'left', format: value => labels[value] || value, sortable: true, sort: (a, b) => (labels[a] || a).localeCompare(labels[b] || b, 'de') },
  { name: 'input', label: 'Eingabe', field: 'input_tokens', align: 'right', format, sortable: true },
  { name: 'output', label: 'Ausgabe', field: 'output_tokens', align: 'right', format, sortable: true },
  { name: 'attempts', label: 'Versuche', field: 'attempts', align: 'right', format, sortable: true },
  { name: 'missing', label: 'Unbekannt / unvollständig', field: 'missing', align: 'right', format, sortable: true }
])
const sortOptions = computed(() => columns.value.map(column => ({ value: column.name, label: column.label })))
async function load() {
  try { await usage.fetchUsage(props.admin, period.value) } catch { /* Central API notification. */ }
}
watch(() => [props.admin, period.value], load)
onMounted(load)
</script>
