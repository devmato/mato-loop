<template>
  <div v-if="items.length" class="tool-presentation">
    <dl class="tool-presentation__fields q-ma-none">
      <div
        v-for="(item, index) in presentedItems"
        :key="`${item.label}:${index}`"
        :class="{ 'tool-presentation__code': item.format === 'code' || item.structured !== null || item.longText || item.mailPreview }"
      >
        <dt v-if="item.label !== 'Technische Details (Microsoft 365)'" class="text-caption app-muted">{{ kind === 'shell' && index === 0 ? 'Befehl' : item.label }}</dt>
        <dd class="q-ma-none">
          <q-expansion-item v-if="item.label === 'Technische Details (Microsoft 365)'" dense dense-toggle label="Technische Details">
            <pre class="tool-call__details" :aria-label="item.label">{{ item.value }}</pre>
          </q-expansion-item>
          <StructuredToolValue v-else-if="item.structured !== null" :value="item.structured" :null-value="item.nullValue" />
          <pre v-else-if="item.format === 'code'" class="tool-call__details" :aria-label="item.label">{{ item.value }}</pre>
          <details v-else-if="item.mailPreview" class="tool-presentation__mail">
            <summary class="cursor-pointer">
              <span class="tool-presentation__mail-closed text-primary">Vollständigen Mailtext anzeigen</span>
              <span class="tool-presentation__mail-open text-primary">Vollständigen Mailtext ausblenden</span>
              <span class="tool-presentation__mail-preview tool-presentation__text text-body2" aria-hidden="true">{{ item.mailPreview }}</span>
            </summary>
            <div class="tool-presentation__mail-body tool-presentation__text text-body2 q-mt-xs"
                 role="region" aria-label="Vollständiger Mailtext" tabindex="0">{{ item.value }}</div>
          </details>
          <ul v-else-if="item.format === 'list' && item.value.length" class="text-body2 q-my-none q-pl-md">
            <li v-for="(value, valueIndex) in item.value" :key="valueIndex">{{ value }}</li>
          </ul>
          <div v-else class="tool-presentation__text text-body2">{{ item.format === 'list' ? 'Keine' : item.value }}</div>
        </dd>
      </div>
    </dl>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import StructuredToolValue from './StructuredToolValue.vue'

defineOptions({ name: 'ToolPresentation' })

const props = defineProps({
  items: { type: Array, required: true },
  kind: { type: String, default: null },
  compactMailBody: { type: Boolean, default: false },
  legacyMicrosoft365: { type: Boolean, default: false },
  legacyArguments: { type: Object, default: null },
  legacyTool: { type: String, default: null }
})

const presentedItems = computed(() => props.items.map((item) => {
  let structured = null
  if (props.legacyMicrosoft365 && ['Aktueller Eintrag', 'Aktion und Inhalt', 'Änderungen'].includes(item.label)
    && item.format === 'text' && /^\s*[{[]/.test(item.value)) {
    try {
      const parsed = JSON.parse(item.value, (_key, value) => {
        if (typeof value === 'number' && Number.isInteger(value) && !Number.isSafeInteger(value)) {
          throw new RangeError('JSON integer cannot be displayed exactly')
        }
        return value
      })
      if (item.label === 'Aktion und Inhalt' && parsed?.fields && props.legacyArguments?.fields
        && typeof parsed.fields === 'object' && typeof props.legacyArguments.fields === 'object'
        && !Array.isArray(parsed.fields) && !Array.isArray(props.legacyArguments.fields)) {
        parsed.fields = Object.fromEntries(Object.entries(parsed.fields)
          .filter(([key]) => Object.hasOwn(props.legacyArguments.fields, key)))
      }
      if (parsed && typeof parsed === 'object') structured = parsed
    } catch (error) {
      if (!(error instanceof SyntaxError || error instanceof RangeError)) throw error
    }
  }
  const nullValue = item.label === 'Änderungen' || (item.label === 'Aktion und Inhalt' && ['m365_todo_update', 'm365_update_event'].includes(props.legacyTool))
    ? 'Entfernen' : 'Nicht gesetzt'
  const mailText = props.compactMailBody && item.label === 'Nachricht' && item.format === 'text' ? item.value.trimStart() : ''
  const mailPreview = mailText.length > 240 ? `${mailText.slice(0, 240)}…` : mailText
  return { ...item, structured, nullValue, mailPreview, longText: item.format === 'text' && (item.value.length > 140 || item.value.includes('\n')) }
}))
</script>

<style scoped>
.tool-presentation {
  container-type: inline-size;
}

.tool-presentation__fields {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 8px 16px;
}

.tool-presentation__code {
  grid-column: 1 / -1;
}

.tool-presentation__text {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.tool-presentation__mail:not([open]) .tool-presentation__mail-open,
.tool-presentation__mail[open] .tool-presentation__mail-closed,
.tool-presentation__mail[open] .tool-presentation__mail-preview {
  display: none;
}

.tool-presentation__mail-preview {
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 4;
  overflow: hidden;
}

.tool-presentation__mail-body {
  max-height: min(16rem, 40dvh);
  overflow: auto;
}

@container (min-width: 600px) {
  .tool-presentation__fields {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
