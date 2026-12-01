<template>
  <dl v-if="entries.length" class="structured-value q-ma-none">
    <div v-for="[key, child] in entries" :key="key" class="structured-value__field">
      <dt class="text-caption app-muted">{{ label(key) }}</dt>
      <dd class="q-ma-none">
        <StructuredToolValue v-if="child !== null && typeof child === 'object'" :value="child" :enum-key="Array.isArray(value) ? enumKey : key" :null-value="nullValue" />
        <div v-else class="structured-value__text text-body2">{{ display(child, Array.isArray(value) ? enumKey : key) }}</div>
      </dd>
    </div>
  </dl>
  <div v-else class="text-body2">{{ Array.isArray(value) ? '[]' : '{}' }}</div>
</template>

<script setup>
import { computed } from 'vue'

defineOptions({ name: 'StructuredToolValue' })

const props = defineProps({
  value: { type: [Object, Array], required: true },
  enumKey: { type: String, default: '' },
  nullValue: { type: String, default: 'Nicht gesetzt' }
})
const entries = computed(() => Object.entries(props.value))
const labels = {
  fields: 'Felder', title: 'Titel', subject: 'Betreff', body: 'Inhalt', displayName: 'Name',
  kind: 'Art', status: 'Status', importance: 'Wichtigkeit', start: 'Beginn', end: 'Ende',
  due: 'Fällig', reminder: 'Erinnerung', reminder_on: 'Erinnerung aktiviert',
  categories: 'Kategorien', recurrence: 'Wiederholung', time_zone: 'Zeitzone',
  is_all_day: 'Ganztägig', location: 'Ort', attendees: 'Teilnehmende',
  show_as: 'Verfügbarkeit', reminder_minutes: 'Erinnerung vor Beginn (Minuten)',
  isChecked: 'Erledigt', applicationName: 'Anwendung', externalId: 'Externe ID',
  webUrl: 'Adresse', to: 'An', cc: 'Cc', bcc: 'Bcc', body_format: 'Format',
  pattern: 'Muster', range: 'Zeitraum', type: 'Art', interval: 'Intervall',
  daysOfWeek: 'Wochentage', dayOfMonth: 'Tag im Monat', month: 'Monat',
  firstDayOfWeek: 'Erster Wochentag', index: 'Position', startDate: 'Startdatum',
  endDate: 'Enddatum', numberOfOccurrences: 'Anzahl', recurrenceTimeZone: 'Zeitzone',
  dateTime: 'Datum und Uhrzeit', timeZone: 'Zeitzone', startDateTime: 'Beginn',
  dueDateTime: 'Fällig', reminderDateTime: 'Erinnerung', isReminderOn: 'Erinnerung aktiviert',
  isAllDay: 'Ganztägig', showAs: 'Verfügbarkeit', organizer: 'Organisator',
  emailAddress: 'E-Mail-Adresse', address: 'Adresse', name: 'Name', isShared: 'Geteilt',
  isOwner: 'Eigentümer', isOnlineMeeting: 'Onlinebesprechung', isCancelled: 'Abgesagt',
  isOrganizer: 'Organisator', hasAttachments: 'Hat Anhänge', contentType: 'Inhaltstyp',
  size: 'Größe (Bytes)', bodyTruncated: 'Inhalt gekürzt'
}
const enumFields = new Set(['status', 'importance', 'show_as', 'showAs', 'type', 'daysOfWeek', 'firstDayOfWeek', 'index'])
const values = {
  notStarted: 'Nicht begonnen', inProgress: 'In Bearbeitung', completed: 'Erledigt',
  waitingOnOthers: 'Wartet auf andere', deferred: 'Zurückgestellt',
  low: 'Niedrig', normal: 'Normal', high: 'Hoch', free: 'Frei',
  tentative: 'Mit Vorbehalt', busy: 'Beschäftigt', oof: 'Abwesend', workingElsewhere: 'Arbeitet anderswo',
  daily: 'Täglich', weekly: 'Wöchentlich', absoluteMonthly: 'Monatlich',
  relativeMonthly: 'Monatlich nach Wochentag', absoluteYearly: 'Jährlich',
  relativeYearly: 'Jährlich nach Wochentag', noEnd: 'Ohne Ende',
  endDate: 'Bis Datum', numbered: 'Feste Anzahl',
  monday: 'Montag', tuesday: 'Dienstag', wednesday: 'Mittwoch', thursday: 'Donnerstag',
  friday: 'Freitag', saturday: 'Samstag', sunday: 'Sonntag',
  first: 'Erste', second: 'Zweite', third: 'Dritte', fourth: 'Vierte', last: 'Letzte',
  seriesMaster: 'Gesamte Serie', singleInstance: 'Einzeltermin',
  occurrence: 'Serientermin', exception: 'Geänderter Serientermin'
}

function label(key) {
  return Array.isArray(props.value) ? `Eintrag ${Number(key) + 1}` : Object.hasOwn(labels, key) ? labels[key] : key
}

function display(value, key) {
  if (value === null) return props.nullValue
  if (typeof value === 'boolean') return value ? 'Ja' : 'Nein'
  if (value === '') return '(leerer Text)'
  if (typeof value === 'string' && enumFields.has(key) && Object.hasOwn(values, value)) return values[value]
  return String(value)
}
</script>

<style scoped>
.structured-value {
  display: grid;
  gap: 8px;
}

.structured-value .structured-value {
  margin-left: 12px;
  padding-left: 12px;
  border-left: 2px solid var(--q-primary);
}

.structured-value__field {
  min-width: 0;
}

.structured-value__text {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
</style>
