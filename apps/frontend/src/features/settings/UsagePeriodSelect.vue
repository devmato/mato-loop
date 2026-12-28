<template>
  <AppSelect :model-value="selection.period" outlined emit-value map-options label="Zeitraum"
    :options="periods" :disable="loading" @update:model-value="selectPeriod" />
  <q-input v-if="selection.period === 'day'" :model-value="selection.day" class="q-mt-sm"
    outlined dense stack-label type="date" label="Datum" :max="today()"
    @update:model-value="selectDay" />
</template>

<script setup>
import { date } from 'quasar'
import AppSelect from 'src/shared/ui/AppSelect.vue'

defineProps({ loading: Boolean })
const selection = defineModel({ type: Object, required: true })
const periods = [
  { label: 'Heute', value: 'today' },
  { label: 'Datum auswählen', value: 'day' },
  { label: 'Letzte 7 Tage', value: '7' },
  { label: 'Letzte 30 Tage', value: '30' },
  { label: 'Letzte 365 Tage', value: '365' },
  { label: 'Gesamter Zeitraum', value: 'all' }
]
const today = () => date.formatDate(new Date(), 'YYYY-MM-DD')

function selectPeriod(period) {
  selection.value = period === 'day' ? { period, day: today() } : { period }
}

function selectDay(day) {
  selection.value = { period: 'day', day: day && day <= today() ? day : today() }
}
</script>
