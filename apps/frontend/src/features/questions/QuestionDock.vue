<template>
  <q-card flat :class="preview ? 'bg-transparent' : 'question-dock app-surface'" @keydown.capture="handleKeydown">
    <slot name="navigation" />

    <q-card-section :class="preview ? 'q-pa-none' : 'question-dock__body'">
      <div class="row items-start">
        <div :id="questionLabelId" class="col-12 text-weight-bold" :class="preview ? 'text-body2' : 'col-sm text-body1'">
          {{ current.question }}
        </div>
        <RequestProgress v-if="request.questions.length > 1" numbered label="Frage" class="q-ml-auto" :items="progressItems" :index="draft.index" :disabled="busy" @select="jump" />
      </div>

      <div v-if="!preview || request.questions.length > 1" class="text-caption app-muted q-mt-xs">
        Du kannst Fragen leer lassen und jederzeit mit „Fertig“ abschließen.
      </div>
      <div v-if="current.type === 'multiple_choice'" class="text-caption app-muted q-mt-xs">
        Du kannst mehrere Antworten auswählen.
      </div>
      <div v-else-if="!preview && current.type === 'single_choice'" class="text-caption app-muted q-mt-xs">
        Wähle eine Antwort aus.
      </div>

      <q-banner v-if="oneTime" rounded class="app-surface-tonal q-mt-sm">
        <template #avatar><q-icon name="lock_clock" color="primary" /></template>
        <template v-if="current.administrator">
          Dieses Passwort dient zur Authentifizierung auf „{{ current.administrator.alias }}“ im laufenden Durchlauf.
          Es erteilt keine Aktionsfreigabe. Zugriffe werden separat nach den wirksamen Regeln und Freigaben geprüft.
        </template>
        <template v-else>
          Diese Antwort wird im laufenden Durchlauf verwendet. Du kannst sie stattdessen flüchtig für diese
          Session merken lassen<span v-if="!current.allow_personal_variable_save">; sie wird nicht dauerhaft gespeichert</span>.
        </template>
      </q-banner>

      <q-banner v-else-if="saveProposal" rounded class="app-surface-tonal q-mt-sm">
        <template #avatar><q-icon :name="current.type === 'password' ? 'lock' : 'save'" color="primary" /></template>
        Eine ausgefüllte Antwort wird dauerhaft als {{ current.type === 'password' ? 'Secret' : 'Variable' }} „{{ saveProposal.name }}“ gespeichert, bis du sie löschst.
        Erst „Fertig“ erlaubt genau diesen Speichervorgang. Ein leeres Feld wird nicht gespeichert.
      </q-banner>

      <div
        v-if="['single_choice', 'multiple_choice'].includes(current.type)"
        ref="optionsElement"
        class="question-dock__options q-mt-sm"
        :role="current.type === 'single_choice' ? 'radiogroup' : 'group'"
        :aria-labelledby="questionLabelId"
        @keyup.enter.capture.stop
      >
        <div
          v-for="(option, index) in current.options"
          :key="option.label"
          class="question-dock__option row items-start"
        >
          <q-radio dense
            v-if="current.type === 'single_choice'"
            class="question-dock__option-control col"
            :model-value="customSelected ? null : (currentAnswers[0] || null)"
            :tabindex="singleTabIndex(option.label)"
            :val="option.label"
            :label="`${index + 1}. ${option.label}`"
            :disable="busy"
            @update:model-value="selectSingle(option.label)"
          />
          <q-checkbox dense
            v-else
            class="question-dock__option-control col"
            :model-value="currentAnswers.includes(option.label)"
            :label="`${index + 1}. ${option.label}`"
            :disable="busy"
            @update:model-value="toggleMultiple(option.label)"
          />
          <span v-if="option.description" class="question-dock__option-description text-caption app-muted" :class="preview ? 'col-12' : 'col q-pt-sm'">
            {{ option.description }}
          </span>
        </div>

        <div v-if="current.allow_custom !== false" class="question-dock__option">
          <div class="row items-start no-wrap" @keyup.space.capture.stop.prevent="enableCustom">
            <q-radio dense
              v-if="current.type === 'single_choice'"
              :model-value="customSelected ? 'custom' : null"
              :tabindex="customSelected ? 0 : -1"
              val="custom"
              label="Eigene Antwort"
              :disable="busy"
              @update:model-value="enableCustom"
            />
            <q-checkbox dense
              v-else
              :model-value="customSelected"
              label="Eigene Antwort"
              :disable="busy"
              @update:model-value="toggleCustom"
            />
          </div>
          <q-input
            v-if="customSelected"
            :ref="setCustomInput"
            :model-value="customText"
            outlined
            dense
            autogrow
            type="textarea"
            class="q-ml-lg q-mt-xs"
            placeholder="Eigene Antwort eingeben"
            :maxlength="20000"
            :disable="busy"
            @update:model-value="updateCustom"
            @keydown.escape.stop.prevent="closeCustom"
          />
        </div>
      </div>

      <template v-else-if="['free_text', 'value', 'password'].includes(current.type)">
        <q-input dense
          ref="freeTextInput"
          :model-value="currentAnswers[0] || ''"
          outlined
          :autogrow="current.type === 'free_text'"
          :type="current.type === 'free_text' ? 'textarea' : current.type === 'password' && !revealed ? 'password' : 'text'"
          class="q-mt-md"
          :placeholder="current.placeholder || 'Antwort eingeben'"
          :maxlength="20000"
          :autocomplete="current.type === 'password' ? 'new-password' : current.type === 'value' ? 'off' : undefined"
          :spellcheck="current.type === 'password' ? false : undefined"
          :disable="busy"
          :aria-labelledby="questionLabelId"
          @update:model-value="setFreeText"
        >
          <template v-if="current.type === 'password'" #append>
            <q-btn flat round dense type="button" :disable="busy"
              :icon="revealed ? 'visibility_off' : 'visibility'"
              :aria-label="revealed ? 'Eingabe verbergen' : 'Eingabe anzeigen'"
              @click="revealed = !revealed"
            />
          </template>
        </q-input>
        <template v-if="current.allow_personal_variable_save">
          <q-checkbox dense
            v-model="selection.enabled"
            color="primary"
            label="Dauerhaft speichern"
            :disable="busy"
            class="q-mt-sm"
          />
          <template v-if="selection.enabled">
            <div class="text-caption app-muted q-ml-sm">
              Mit „Fertig“ speicherst du einen ausgefüllten Wert unter „Variablen &amp; Secrets“.
            </div>
            <q-input dense outlined
              ref="variableNameInput"
              v-model.trim="selection.name"
              label="Variablenname"
              maxlength="120"
              autocomplete="off"
              hide-bottom-space
              :error="Boolean(nameError)"
              :error-message="nameError"
              :disable="busy"
              class="q-mt-sm"
            />
            <q-input dense outlined
              v-model="selection.description"
              label="Beschreibung (optional)"
              maxlength="500"
              autocomplete="off"
              :disable="busy"
              class="q-mt-sm"
            />
            <q-checkbox dense
              v-model="selection.secret"
              color="primary"
              label="Als Secret schützen"
              :disable="busy"
              class="q-mt-sm"
            />
            <div v-if="!selection.secret" class="text-caption app-muted q-ml-sm">
              Der gespeicherte Wert ist unter „Variablen &amp; Secrets“ sichtbar.
            </div>
          </template>
        </template>
        <template v-if="oneTime && !selection?.enabled">
          <q-checkbox dense
            v-model="draft.rememberForSession[current.id]"
            color="primary"
            label="Für diese Session merken"
            :disable="busy"
            class="q-mt-sm"
          />
          <div class="text-caption app-muted q-ml-sm">
            <template v-if="current.administrator">
              Merkt nur das Passwort flüchtig, keine Zugriffsrechte.
              Beim Löschen der Session oder beim Backend-Neustart wird es verworfen.
            </template>
            <template v-else>Wird beim Löschen der Session oder beim Backend-Neustart verworfen.</template>
          </div>
        </template>
      </template>
      <div v-if="!preview" class="desktop-only text-caption app-muted q-mt-sm">
        <template v-if="current.options?.length && !customSelected">
          ↑↓ Navigieren · 1–{{ Math.min(9, current.options.length) }} Auswählen · Leertaste {{ current.type === 'multiple_choice' ? 'Umschalten' : 'Auswählen' }} · Enter
        </template>
        <template v-else>
          <span v-if="customSelected">Esc Zur Auswahl · </span>Strg/⌘ + Enter
        </template>
        {{ last ? 'Senden' : 'Weiter' }}
      </div>
    </q-card-section>

    <q-separator v-if="!preview" />
    <q-card-actions :class="preview ? 'q-pa-none q-mt-sm' : 'question-dock__footer q-pa-md'" :align="preview ? 'right' : 'left'">
      <q-btn
        flat
        no-caps
        color="negative"
        :label="request.questions.length > 1 ? (last ? 'Überspringen und senden' : 'Überspringen') : 'Ablehnen'"
        :loading="rejecting"
        :disable="busy"
        @click="request.questions.length > 1 ? skip() : reject()"
      />
      <q-space v-if="!preview" class="question-dock__footer-spacer" />
      <q-btn
        v-if="draft.index > 0"
        outline
        no-caps
        color="primary"
        label="Zurück"
        :disable="busy"
        @click="back"
      />
      <q-btn
        :outline="!last"
        :unelevated="last"
        no-caps
        color="primary"
        :label="preview && request.questions.length === 1 && !saveProposal && !selection?.enabled ? 'Antwort senden' : 'Fertig'"
        :loading="answering"
        :disable="busy"
        @click="finish"
      />
      <q-btn
        v-if="!last"
        unelevated
        no-caps
        color="primary"
        label="Weiter"
        :disable="busy"
        @click="next"
      />
    </q-card-actions>
  </q-card>
</template>

<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import { useQuestionStore } from 'stores/questions'
import RequestProgress from 'src/shared/ui/RequestProgress.vue'

defineOptions({ name: 'QuestionDock' })

const props = defineProps({
  active: { type: Boolean, default: true },
  preview: Boolean,
  request: { type: Object, required: true }
})
const questions = useQuestionStore()
const draft = questions.ensureDraft(props.request)
const optionsElement = ref(null)
const customInput = ref(null)
const freeTextInput = ref(null)
const variableNameInput = ref(null)
const revealed = ref(false)
const validateSave = ref(false)
const current = computed(() => props.request.questions[draft.index])
const currentAnswers = computed(() => draft.answers[current.value.id] || [])
const currentOptions = computed(() => new Set((current.value.options || []).map((option) => option.label)))
const customText = computed(() => draft.custom[current.value.id] || '')
const customSelected = computed(() => draft.customOn[current.value.id] === true)
const oneTime = computed(() => current.value.one_time === true)
const selection = computed(() => Object.hasOwn(draft.saveVariables, current.value.id)
  ? draft.saveVariables[current.value.id] : null)
const validName = (name) => /^[A-Za-z_][A-Za-z0-9_]{0,119}$/.test(name)
const nameError = computed(() => {
  if (!validateSave.value || !currentAnswers.value.length || !selection.value?.enabled || validName(selection.value.name)) return ''
  return selection.value.name
    ? 'Verwende Buchstaben, Ziffern und Unterstriche. Beginne nicht mit einer Ziffer.'
    : 'Gib einen Variablennamen ein.'
})
const saveProposal = computed(() => {
  const proposal = current.value.save_proposal
  return proposal && typeof proposal === 'object' && typeof proposal.name === 'string' && proposal.name
    ? proposal
    : null
})
const last = computed(() => draft.index === props.request.questions.length - 1)
const rememberedQuestionIds = computed(() => props.request.questions
  .filter((item) => item.one_time === true && draft.rememberForSession[item.id] === true
    && !draft.saveVariables[item.id]?.enabled && draft.answers[item.id]?.length)
  .map((item) => item.id))
const skippedQuestionIds = computed(() => props.request.questions
  .filter((item) => draft.skipped[item.id] && !draft.answers[item.id]?.length)
  .map((item) => item.id))
const rejecting = ref(false)
const ownSubmission = computed(() => questions.submittingId === props.request.id)
const busy = computed(() => questions.submittingId !== null)
const answering = computed(() => ownSubmission.value && !rejecting.value)
const questionLabelId = computed(() => `question-${props.request.id}-${current.value.id}`)

watch([questionLabelId, () => props.active, ownSubmission], () => { revealed.value = false })

watch(() => props.active && !busy.value, async (active) => {
  if (!active || props.preview) return
  // Wait for the composer and request navigation to finish setting focus.
  await nextTick()
  if (!props.active || busy.value) return
  const focused = document.activeElement
  const emptyComposer = focused?.matches('.chat-composer__input textarea') && focused.value === ''
  const requestNavigation = focused?.matches('.request-progress__segment')
    && focused.closest('.question-dock')?.contains(optionsElement.value || freeTextInput.value?.nativeEl)
  if (focused === document.body || emptyComposer || requestNavigation) focusAnswer()
}, { immediate: true, flush: 'post' })

function answered(index) {
  return Boolean(draft.answers[props.request.questions[index].id]?.some((answer) => answer.trim()))
}

const progressItems = computed(() => props.request.questions.map((item, index) => ({
  id: item.id, label: item.header, answered: answered(index)
})))
defineExpose({ keepOpen: computed(() => ownSubmission.value || progressItems.value.some(item => item.answered)) })

function singleTabIndex(label) {
  if (customSelected.value) return -1
  return (currentAnswers.value[0] || current.value.options[0]?.label) === label ? 0 : -1
}

function jump(index) {
  draft.index = Math.max(0, Math.min(props.request.questions.length - 1, index))
  void nextTick(focusAnswer)
}

function back() {
  jump(draft.index - 1)
}

function clearProtectedAnswers() {
  for (const item of props.request.questions) {
    if (item.type === 'value' || item.type === 'password') draft.answers[item.id] = []
  }
}

function next() {
  if (!last.value) {
    jump(draft.index + 1)
    return
  }
  void finish()
}

function skip() {
  const id = current.value.id
  draft.answers[id] = []
  draft.skipped[id] = true
  delete draft.custom[id]
  draft.customOn[id] = false
  draft.rememberForSession[id] = false
  if (selection.value) selection.value.enabled = false
  next()
}

async function finish() {
  const saveVariables = Object.fromEntries(Object.entries(draft.saveVariables)
    .filter(([id, entry]) => entry.enabled && draft.answers[id]?.length)
    .map(([id, { name, description, secret }]) => [id, { name, description, secret }]))
  const invalidIndex = props.request.questions.findIndex(({ id }) =>
    Object.hasOwn(saveVariables, id) && !validName(saveVariables[id].name))
  if (invalidIndex !== -1) {
    validateSave.value = true
    draft.index = invalidIndex
    void nextTick(() => variableNameInput.value?.focus())
    return
  }
  try {
    await questions.answer(props.request.id, draft.answers, rememberedQuestionIds.value, skippedQuestionIds.value, saveVariables)
  } catch {
    // Axios already displayed the API error.
  } finally {
    clearProtectedAnswers()
  }
}

async function reject() {
  rejecting.value = true
  try {
    await questions.reject(props.request.id)
  } catch {
    // Axios already displayed the API error.
  } finally {
    clearProtectedAnswers()
    rejecting.value = false
  }
}

function selectSingle(label) {
  draft.customOn[current.value.id] = false
  draft.answers[current.value.id] = [label]
}

function toggleMultiple(label) {
  const answers = currentAnswers.value
  draft.answers[current.value.id] = answers.includes(label)
    ? answers.filter((answer) => answer !== label)
    : [...answers, label]
}

function enableCustom() {
  if (!busy.value) toggleCustom(true)
}

function toggleCustom(enabled) {
  draft.customOn[current.value.id] = enabled
  updateCustom(enabled ? customText.value : '')
  if (enabled) void nextTick(() => customInput.value?.nativeEl?.focus())
}

function updateCustom(value) {
  const nextValue = String(value || '')
  const cleaned = nextValue.trim()
  draft.custom[current.value.id] = nextValue
  const listed = currentAnswers.value.filter((answer) => currentOptions.value.has(answer))
  if (current.value.type === 'single_choice') {
    draft.answers[current.value.id] = cleaned ? [nextValue] : []
    return
  }
  draft.answers[current.value.id] = cleaned && !listed.includes(cleaned)
    ? [...listed, nextValue]
    : listed
}

function closeCustom() {
  if (!customText.value.trim()) toggleCustom(false)
  void nextTick(() => optionControls().at(-1)?.focus())
}

function setFreeText(value) {
  draft.answers[current.value.id] = String(value || '').trim() ? [String(value)] : []
}

function setCustomInput(element) {
  customInput.value = element
}

function optionControls() {
  return Array.from(optionsElement.value?.querySelectorAll('[role="radio"], [role="checkbox"]') || [])
}

function focusAnswer() {
  // QInput.focus() can wait for an unrelated tooltip transition and lose the first keystroke.
  const controls = optionControls()
  const selected = controls.find(control => control.getAttribute('aria-checked') === 'true')
  const target = freeTextInput.value?.nativeEl || selected || controls[0]
  target?.focus()
}

function handleKeydown(event) {
  if (event.defaultPrevented || event.isComposing || busy.value || event.altKey || event.shiftKey) return
  const { key, target } = event
  if (event.metaKey || event.ctrlKey) {
    if (key !== 'Enter') return
    event.preventDefault()
    event.stopPropagation()
    if (!event.repeat) next()
    return
  }
  if (!optionsElement.value?.contains(target)) return
  const control = target.closest('[role="radio"], [role="checkbox"]')
  if (!control) return
  const controls = optionControls()
  const index = controls.indexOf(control)
  const single = current.value.type === 'single_choice'
  // Quasar activates choices on keyup. Consume Enter there too, even after focus moves to the next question.
  if (key === 'Enter') {
    event.preventDefault()
    event.stopPropagation()
    if (event.repeat) return
    const option = current.value.options[index]
    if (!option) {
      enableCustom()
      return
    }
    if (single) selectSingle(option.label)
    next()
    return
  }
  const digit = /^[1-9]$/.test(key)
  if (digit && Number(key) > current.value.options.length) return
  if (!digit && !['ArrowDown', 'ArrowRight', 'ArrowUp', 'ArrowLeft', 'Home', 'End'].includes(key)) return
  event.preventDefault()
  if (digit && event.repeat) return
  const step = ['ArrowDown', 'ArrowRight'].includes(key) ? 1 : -1
  let position = (index + step + controls.length) % controls.length
  if (digit) position = Number(key) - 1
  if (key === 'Home') position = 0
  if (key === 'End') position = controls.length - 1
  controls[position].focus()
  const option = current.value.options[position]
  if (!option) return
  if (single) selectSingle(option.label)
  else if (digit) toggleMultiple(option.label)
}

</script>
