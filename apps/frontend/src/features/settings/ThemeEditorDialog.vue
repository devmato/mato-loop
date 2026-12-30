<template>
  <q-dialog :model-value="open" persistent @update:model-value="$emit('update:open', $event)">
    <q-card class="theme-editor-dialog">
      <q-card-section class="row items-center q-pb-none">
        <div class="text-h6">{{ editing ? 'Theme bearbeiten' : 'Eigenes Theme erstellen' }}</div>
        <q-space />
        <q-btn flat round dense icon="close" aria-label="Dialog schließen" :disable="busy" @click="$emit('update:open', false)" />
      </q-card-section>
      <q-form @submit.prevent="submit">
        <q-card-section class="q-gutter-md">
          <q-input v-model.trim="draft.name" dense outlined label="Theme-Name" maxlength="80" :disable="busy" :rules="[value => Boolean(value?.trim()) || 'Bitte gib einen Namen ein.']" hide-bottom-space />
          <q-input
            v-model="draft.id"
            dense
            outlined
            label="Theme-ID"
            maxlength="64"
            :readonly="editing"
            :disable="busy"
            hint="Kleinbuchstaben, Ziffern und Bindestriche"
            :rules="[validId]"
            @update:model-value="idTouched = true"
          />
          <SettingsSection v-model="mode" dialog aria-label="Farbmodus">
            <q-tab name="light" icon="light_mode" label="Hell" />
            <q-tab name="dark" icon="dark_mode" label="Dunkel" />
          </SettingsSection>
          <div class="row q-col-gutter-sm">
            <div v-for="field in colorFields" :key="field.key" class="col-12 col-sm-6">
              <div class="row items-start no-wrap">
                <q-input
                  v-model="draft[mode][field.key]"
                  class="col"
                  dense
                  outlined
                  :label="field.label"
                  :disable="busy"
                  :rules="[validColor]"
                  maxlength="7"
                  placeholder="#RRGGBB"
                  hide-bottom-space
                />
                <q-input
                  v-model="draft[mode][field.key]"
                  class="theme-color-picker q-ml-sm"
                  type="color"
                  dense
                  borderless
                  :aria-label="`${field.label} als Farbe auswählen`"
                  :disable="busy"
                  hide-bottom-space
                />
              </div>
            </div>
          </div>
        </q-card-section>
        <q-card-actions align="right" class="q-pa-md">
          <q-btn flat no-caps label="Abbrechen" :disable="busy" @click="$emit('update:open', false)" />
          <q-btn unelevated no-caps color="primary" icon="save" :label="editing ? 'Speichern' : 'Erstellen'" type="submit" :loading="busy" />
        </q-card-actions>
      </q-form>
    </q-card>
  </q-dialog>
</template>

<script setup>
import SettingsSection from './SettingsSection.vue'
import { computed, reactive, ref, watch } from 'vue'

defineOptions({ name: 'ThemeEditorDialog' })
const props = defineProps({
  open: { type: Boolean, required: true },
  theme: { type: Object, default: null },
  defaults: { type: Object, required: true },
  busy: { type: Boolean, default: false }
})
const emit = defineEmits(['update:open', 'save'])
const mode = ref('light')
const idTouched = ref(false)
const editing = computed(() => Boolean(props.theme))
const copyColors = colors => Object.fromEntries(Object.entries(colors || {}))
const emptyTheme = () => ({
  id: '',
  name: '',
  light: copyColors(props.defaults.light),
  dark: copyColors(props.defaults.dark)
})
const draft = reactive(emptyTheme())
const colorFields = [
  { key: 'primary', label: 'Primärfarbe' },
  { key: 'secondary', label: 'Sekundärfarbe' },
  { key: 'accent', label: 'Akzentfarbe' },
  { key: 'pageBackground', label: 'Seitenhintergrund' },
  { key: 'shellBackground', label: 'App-Hintergrund' },
  { key: 'surface', label: 'Fläche' },
  { key: 'text', label: 'Text' },
  { key: 'muted', label: 'Sekundärtext' },
  { key: 'positive', label: 'Erfolg' },
  { key: 'negative', label: 'Fehler' },
  { key: 'info', label: 'Information' },
  { key: 'warning', label: 'Warnung' },
  { key: 'codeBackground', label: 'Code-Hintergrund' },
  { key: 'codeText', label: 'Code-Text' }
]

function slug(value) {
  return value.normalize('NFKD').replace(/[\u0300-\u036f]/g, '').toLowerCase()
    .replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 64)
}
function validId(value) {
  return /^[a-z][a-z0-9-]{0,63}$/.test(value || '') || 'Ungültige Theme-ID.'
}
function validColor(value) {
  return /^#[0-9a-f]{6}$/i.test(value || '') || 'Bitte wähle eine Farbe.'
}
watch(() => draft.name, name => {
  if (!editing.value && !idTouched.value) draft.id = slug(name)
})
watch(() => [props.open, props.theme], () => {
  if (!props.open) return
  const next = props.theme
    ? {
        id: props.theme.id,
        name: props.theme.name,
        light: copyColors(props.theme.light),
        dark: copyColors(props.theme.dark)
      }
    : emptyTheme()
  Object.assign(draft, next)
  mode.value = 'light'
  idTouched.value = editing.value
}, { immediate: true })
function submit() {
  emit('save', {
    id: draft.id,
    name: draft.name,
    light: copyColors(draft.light),
    dark: copyColors(draft.dark)
  })
}
</script>

<style scoped>
.theme-editor-dialog {
  width: min(760px, calc(100vw - 24px));
  max-width: 760px;
}

.theme-color-picker {
  flex: 0 0 52px;
  min-width: 52px;
}
</style>
