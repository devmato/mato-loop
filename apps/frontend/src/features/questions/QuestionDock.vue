<template>
  <q-card flat :class="preview ? 'bg-transparent' : 'question-dock app-surface'" @keydown="handleKeydown">
    <slot name="navigation" />

    <q-card-section :class="preview ? 'q-pa-none' : 'question-dock__body'">
      <div class="row items-start">
        <div :id="questionLabelId" ref="questionHeading" class="col-12 text-weight-bold no-outline" :class="preview ? 'text-body2' : 'col-sm text-body1'" tabindex="-1">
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
      >
        <div
          v-for="option in current.options"
          :key="option.label"
          class="question-dock__option row items-start"
        >
          <q-radio dense
            v-if="current.type === 'single_choice'"
            class="question-dock__option-control col"
            :model-value="customSelected ? null : (currentAnswers[0] || null)"
            :tabindex="singleTabIndex(option.label)"
            :val="option.label"
            :label="option.label"
            :disable="busy"
            @update:model-value="selectSingle(option.label)"
          />
          <q-checkbox dense
            v-else
            class="question-dock__option-control col"
            :model-value="currentAnswers.includes(option.label)"
            :label="option.label"
            :disable="busy"
            @update:model-value="toggleMultiple(option.label)"
          />
          <span v-if="option.description" class="question-dock__option-description text-caption app-muted" :class="preview ? 'col-12' : 'col q-pt-sm'">
            {{ option.description }}
          </span>
        </div>

        <div v-if="current.allow_custom !== false" class="question-dock__option">
          <div class="row items-start no-wrap">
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
          :type="current.type === 'password' ? 'password' : current.type === 'value' ? 'text' : 'textarea'"
          class="q-mt-md"
          :placeholder="current.placeholder || 'Antwort eingeben'"
          :maxlength="20000"
          :autocomplete="current.type === 'password' ? 'new-password' : current.type === 'value' ? 'off' : undefined"
          :disable="busy"
          :aria-labelledby="questionLabelId"
          @update:model-value="setFreeText"
        />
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
import { computed, nextTick, ref } from 'vue'
import { useQuestionStore } from 'stores/questions'
import RequestProgress from 'src/shared/ui/RequestProgress.vue'

defineOptions({ name: 'QuestionDock' })

const props = defineProps({
  preview: Boolean,
  request: { type: Object, required: true }
})
const questions = useQuestionStore()
const draft = questions.ensureDraft(props.request)
const optionsElement = ref(null)
const customInput = ref(null)
const freeTextInput = ref(null)
const variableNameInput = ref(null)
const questionHeading = ref(null)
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
  focusCurrentQuestion()
}

function focusCurrentQuestion() {
  void nextTick(() => (freeTextInput.value || questionHeading.value)?.focus())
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
  draft.customOn[current.value.id] = true
  updateCustom(customText.value)
  void nextTick(() => customInput.value?.focus?.())
}

function toggleCustom(enabled) {
  draft.customOn[current.value.id] = enabled
  updateCustom(enabled ? customText.value : '')
  if (enabled) void nextTick(() => customInput.value?.focus?.())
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
  if (customText.value.trim()) {
    focusOptions()
    return
  }
  toggleCustom(false)
}

function setFreeText(value) {
  draft.answers[current.value.id] = String(value || '').trim() ? [String(value)] : []
}

function setCustomInput(element) {
  customInput.value = element
}

function focusOptions() {
  optionsElement.value?.querySelector('[role="radio"], [role="checkbox"]')?.focus()
}

function handleKeydown(event) {
  if (event.defaultPrevented || busy.value) return
  if ((event.metaKey || event.ctrlKey) && !event.altKey && event.key === 'Enter') {
    event.preventDefault()
    void next()
    return
  }
  const target = event.target
  if (!(target instanceof HTMLElement) || !target.matches('[role="radio"], [role="checkbox"]')) return
  if (event.key === 'Enter') {
    event.preventDefault()
    target.click()
    return
  }
  if (target.getAttribute('role') !== 'radio') return
  const keys = ['ArrowDown', 'ArrowRight', 'ArrowUp', 'ArrowLeft', 'Home', 'End']
  if (!keys.includes(event.key)) return
  const controls = [
    ...(optionsElement.value?.querySelectorAll('[role="radio"]') || [])
  ]
    .filter((control) => control.getAttribute('aria-disabled') !== 'true')
  if (!controls.length) return
  const index = Math.max(0, controls.indexOf(target))
  let nextIndex = 0
  if (event.key === 'End') nextIndex = controls.length - 1
  else if (event.key !== 'Home') {
    const step = ['ArrowDown', 'ArrowRight'].includes(event.key) ? 1 : -1
    nextIndex = (index + step + controls.length) % controls.length
  }
  event.preventDefault()
  controls[nextIndex]?.focus()
  controls[nextIndex]?.click()
}

</script>
