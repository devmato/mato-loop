<template>
  <main class="outlook-pane">
    <div class="outlook-content column no-wrap">
      <h1 class="text-h6 q-ma-none">MatoLoop für Outlook</h1>
      <q-banner v-if="error" rounded class="text-negative" role="alert">{{ error }}</q-banner>
      <template v-if="office && !token">
        <p class="q-ma-none">Verbinde die Seitenleiste einmalig mit deinem MatoLoop-Konto.</p>
        <q-btn unelevated no-caps color="primary" class="self-start" label="Mit MatoLoop verbinden" :loading="connecting" @click="connect" />
      </template>
      <template v-else-if="office">
        <template v-if="models.length">
          <div class="outlook-group column no-wrap">
            <div class="outlook-actions outlook-primary-actions">
              <q-btn outline no-caps color="primary" label="Mail zusammenfassen" :loading="busy === 'summarize'" :disable="!model || !!busy || inserting" @click="run('summarize')" />
              <q-btn unelevated no-caps color="primary" label="Antwortentwurf erstellen" :loading="busy === 'draft_reply'" :disable="!model || !!busy || inserting" @click="run('draft_reply')" />
            </div>
            <q-expansion-item dense dense-toggle label="Antwortanweisung (optional)">
              <q-input v-model="instructions" outlined dense label="Antwortanweisung" maxlength="1000" :disable="!!busy || inserting" />
            </q-expansion-item>
          </div>
          <q-expansion-item dense dense-toggle :label="settingsLabel">
            <div class="outlook-group column no-wrap">
              <AppSelect v-model="agentProfileId" outlined dense emit-value map-options label="Agentenprofil" :options="profileOptions" :disable="!!busy || inserting" @update:model-value="selectProfile" />
              <AppSelect v-model="modelId" outlined dense emit-value map-options label="Modell" :options="modelOptions" :disable="!!busy || inserting" />
              <p v-if="model" class="text-caption app-muted q-ma-none">
                Das Agentenprofil bestimmt Anweisungen und Berechtigungen.
                Die Mail wird ohne Anhänge an dieses Modell gesendet.
                Entwürfe können deine Stilbeispiele verwenden.
                {{ model.supportsTools
                  ? 'Bei Bedarf kann das Modell freigegebene frühere E-Mails und Kalenderdaten für den Entwurf lesen.'
                  : 'Dieses Modell unterstützt keine Recherche in E-Mails oder Kalendern.' }}
              </p>
            </div>
          </q-expansion-item>
          <section v-if="steps.length" class="outlook-progress rounded-borders q-pa-sm" aria-labelledby="outlook-progress-title">
            <h2 id="outlook-progress-title" class="text-subtitle2 q-ma-none" aria-live="polite">{{ stepLabels[steps.at(-1)] }}</h2>
            <q-expansion-item v-if="steps.length > 1" dense dense-toggle label="Arbeitsschritte">
              <ol class="text-caption app-muted q-my-none q-pl-lg">
                <li v-for="(step, index) in steps" :key="`${index}-${step}`">{{ stepLabels[step] }}</li>
              </ol>
            </q-expansion-item>
          </section>
          <p v-if="truncated" class="text-caption app-muted q-ma-none">Die Mail war lang. Nur die ersten 16.000 Zeichen wurden verarbeitet.</p>
          <section v-if="resultAction" class="app-surface outlook-group q-pa-md column no-wrap" aria-labelledby="outlook-result-title">
            <div class="row items-center justify-between outlook-group">
              <h2 id="outlook-result-title" class="text-subtitle1 text-weight-medium q-ma-none">{{ resultLabel }}</h2>
              <q-btn v-if="resultAction === 'summarize'" flat dense no-caps icon="content_copy" label="Markdown kopieren" @click="copySummary" />
              <q-btn v-else flat dense no-caps icon="content_copy" label="Entwurf kopieren" :disable="!result.trim()" @click="copyDraft" />
            </div>
            <div v-if="resultAction === 'summarize'" class="chat-markdown" v-html="summaryHtml" />
            <template v-else>
              <q-input :model-value="result" type="textarea" autogrow outlined :aria-label="resultLabel" :disable="!!busy || inserting" @update:model-value="editDraft" />
              <p class="text-caption app-muted q-ma-none">
                {{ styleApplied ? 'Deine Stilbeispiele wurden dem Modell mitgegeben.' : 'Keine persönlichen Stilbeispiele verwendet.' }}
                <template v-if="researchIncomplete">Die Recherche war nicht vollständig. Prüfe den Entwurf vor dem Versand.</template>
              </p>
              <q-separator class="q-my-xs" />
              <div class="outlook-actions outlook-revision-actions">
                <q-btn v-for="option in revisionOptions" :key="option.label" outline dense no-caps :label="option.label" :disable="!model || !!busy || inserting || !result.trim()" @click="run('revise_reply', option.instruction)" />
              </div>
              <q-input v-model="revisionInstructions" outlined dense label="Änderungswunsch" maxlength="1000" :disable="!!busy || inserting" />
              <p class="text-caption app-muted q-ma-none">Bei der Überarbeitung erhält das gewählte Modell auch den Entwurf und deine Änderungsanweisung.</p>
              <div class="outlook-actions outlook-revision-actions">
                <q-btn outline no-caps class="app-muted" label="Mit KI überarbeiten" :loading="busy === 'revise_reply'" :disable="!model || !!busy || inserting || !result.trim() || !revisionInstructions.trim()" @click="run('revise_reply')" />
                <q-btn v-if="previousRevision" flat no-caps label="KI-Änderung rückgängig" :disable="!!busy || inserting" @click="undoRevision" />
              </div>
              <div class="outlook-reply-action">
                <q-btn unelevated no-caps color="primary" label="In Antwort übernehmen" :loading="inserting" :disable="!!busy || !result.trim()" @click="openReply" />
              </div>
            </template>
          </section>
        </template>
        <template v-else>
          <p v-if="!modelsLoading && !error" class="q-ma-none">In MatoLoop ist kein Chatmodell verfügbar.</p>
          <q-btn flat dense no-caps class="self-start" label="Modelle laden" :loading="modelsLoading" @click="loadModels" />
        </template>
        <q-btn flat no-caps size="sm" class="self-start app-muted" label="Verbindung trennen" :disable="!!busy || modelsLoading || inserting" @click="disconnect" />
      </template>
      <section v-if="office && (!token || !models.length) && resultAction === 'draft_reply'" class="app-surface outlook-group q-pa-md column no-wrap" aria-label="Erhaltener Antwortentwurf">
        <p class="q-ma-none">Dein Entwurf bleibt bis zum Schließen oder Neuladen der Seitenleiste für diese Mail erhalten.</p>
        <q-input :model-value="result" type="textarea" autogrow outlined aria-label="Antwortentwurf" @update:model-value="editDraft" />
        <div class="outlook-actions">
          <q-btn flat no-caps label="Entwurf kopieren" :disable="!result.trim()" @click="copyDraft" />
          <q-btn unelevated no-caps color="primary" label="In Antwort übernehmen" :loading="inserting" :disable="!result.trim()" @click="openReply" />
        </div>
      </section>
    </div>
  </main>
</template>

<script setup>
import { copyToClipboard, useQuasar } from 'quasar'
import { computed, onMounted, onUnmounted, ref, shallowRef } from 'vue'
import { useRouter } from 'vue-router'
import { renderMarkdown } from 'src/features/chat/markdown'
import { useConfirm } from 'src/composables/confirm'
import AppSelect from 'src/shared/ui/AppSelect.vue'
import { apiErrorMessage } from 'src/utils/api-errors'
import { dialogMessage, loadOffice, officeCall } from './office'

const STORAGE_KEY = 'matoloop.outlook.token'
const PROFILE_KEY = 'matoloop.outlook.agentProfile'
const ACCOUNT_KEY = 'matoloop.outlook.account'
const MAX_BODY = 16000
const revisionOptions = [
  { label: 'Kürzer', instruction: 'Formuliere die Antwort kürzer.' },
  { label: 'Lockerer', instruction: 'Formuliere die Antwort lockerer.' },
  { label: 'Als Rückfrage', instruction: 'Formuliere die Antwort als Rückfrage.' }
]
const stepLabels = {
  reading_email: 'Geöffnete E-Mail lesen',
  loading_sources: 'Verfügbare Quellen und Stilbeispiele ermitteln',
  summarizing: 'Zusammenfassung erstellen',
  drafting: 'Antwort entwerfen',
  revising: 'Entwurf überarbeiten',
  search_mail: 'Frühere E-Mails recherchieren',
  check_calendar: 'Kalenderabfrage versuchen',
  complete: 'Fertig'
}

const $q = useQuasar()
const { confirm } = useConfirm()
const router = useRouter()
const office = shallowRef(null)
const token = ref(readToken())
const models = ref([])
const modelsLoading = ref(false)
const modelId = ref(null)
const model = computed(() => models.value.find((item) => item.id === modelId.value))
const modelOptions = computed(() => models.value.map((item) => ({
  label: `${item.name} (${item.provider})`,
  value: item.id
})))
const profiles = ref([])
const defaultProfileId = ref(null)
const defaultModelId = ref(null)
const agentProfileId = ref(null)
// Without an explicit selection the backend resolves the current default profile.
const explicitProfile = ref(false)
const profile = computed(() => profiles.value.find((item) => item.id === agentProfileId.value))
const profileOptions = computed(() => profiles.value.map((item) => ({
  label: item.id === defaultProfileId.value ? `${item.name} (Standard)` : item.name,
  value: item.id
})))
const settingsLabel = computed(() => [
  profile.value ? `Agent: ${profile.value.name}` : null,
  model.value ? `Modell: ${model.value.name}` : 'Modell wählen'
].filter(Boolean).join(' · '))
const connecting = ref(false)
const busy = ref(null)
const error = ref('')
const instructions = ref('')
const revisionInstructions = ref('')
const result = ref('')
const resultAction = ref(null)
const previousRevision = ref(null)
const steps = ref([])
const styleApplied = ref(false)
const researchIncomplete = ref(false)
const truncated = ref(false)
const inserting = ref(false)
const resultLabel = computed(() => resultAction.value === 'draft_reply' ? 'Antwortentwurf' : 'Zusammenfassung')
const summaryHtml = computed(() => renderMarkdown(result.value, {
  allowImages: false,
  allowMermaid: false,
  interactive: false
}).html)
let dialog
let resultItemId
let generation
let active = true
let currentItemId
let selectionVersion = 0
const itemStates = new Map()
// Retained drafts and choices belong to the MatoLoop account that produced them.
let stateAccountId = readStored(ACCOUNT_KEY)

function readToken() {
  return readStored(STORAGE_KEY)
}

function readStored(key) {
  try {
    return localStorage.getItem(key) || ''
  } catch {
    return ''
  }
}

function writeStored(key, value) {
  try {
    if (value) localStorage.setItem(key, value)
    else localStorage.removeItem(key)
  } catch {
    // Without storage the value lasts until the pane closes.
  }
}

function bindAccount(accountId) {
  // An unowned stored choice predates account binding and may belong to another account.
  if (stateAccountId !== accountId) {
    generation?.abort()
    itemStates.clear()
    clearResult()
    instructions.value = ''
    steps.value = []
    writeStored(PROFILE_KEY, '')
  }
  stateAccountId = accountId
  writeStored(ACCOUNT_KEY, accountId)
}

function profileModelId() {
  const preferred = profile.value?.modelId
  return models.value.some((item) => item.id === preferred) ? preferred : defaultModelId.value
}

function selectProfile(value) {
  explicitProfile.value = !!value && value !== defaultProfileId.value
  writeStored(PROFILE_KEY, explicitProfile.value ? value : '')
  modelId.value = profileModelId()
}

function storeToken(value) {
  token.value = value
  writeStored(STORAGE_KEY, value)
}

async function request(path, options = {}) {
  const response = await fetch(`/api${path}`, {
    ...options,
    credentials: 'omit',
    headers: { ...options.headers, 'Content-Type': 'application/json', Authorization: `Bearer ${token.value}` }
  }).catch(() => {
    throw { request: true }
  })
  if (!response.ok) {
    const data = await response.json().catch(() => null)
    throw { response: { status: response.status, data } }
  }
  return response
}

async function call(path, options) {
  const response = await request(path, options)
  return response.status === 204 ? null : response.json()
}

function showStep(step) {
  if (Object.hasOwn(stepLabels, step) && steps.value.at(-1) !== step) steps.value.push(step)
}

async function readGeneration(response) {
  if (!response.headers.get('content-type')?.startsWith('text/event-stream')) throw { request: true }
  const reader = response.body?.getReader()
  if (!reader) throw { request: true }
  const decoder = new TextDecoder()
  let buffer = ''
  try {
    for (;;) {
      const { value, done } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      let end
      while ((end = buffer.indexOf('\n\n')) !== -1) {
        const event = buffer.slice(0, end)
        buffer = buffer.slice(end + 2)
        if (!event.startsWith('data: ')) continue
        const data = JSON.parse(event.slice(6))
        if (data.error) throw { response: { data } }
        if (data.result) return data.result
        if (active) showStep(data.step)
      }
    }
  } finally {
    reader.releaseLock()
  }
  throw { request: true }
}

function handleError(err, fallback) {
  if (err?.response?.status === 401) {
    clearConnection()
    error.value = 'Die Verbindung zu MatoLoop ist abgelaufen. Verbinde dich erneut.'
    return
  }
  error.value = apiErrorMessage(err, fallback)
}

async function loadModels() {
  modelsLoading.value = true
  error.value = ''
  try {
    const data = await call('/outlook/models')
    bindAccount(data.accountId)
    models.value = data.models
    profiles.value = data.agentProfiles
    defaultProfileId.value = data.defaultAgentProfileId
    defaultModelId.value = data.defaultId
    const stored = readStored(PROFILE_KEY)
    explicitProfile.value = stored !== data.defaultAgentProfileId && profiles.value.some((item) => item.id === stored)
    agentProfileId.value = explicitProfile.value ? stored : data.defaultAgentProfileId
    if (!model.value) modelId.value = profileModelId()
  } catch (err) {
    handleError(err, 'Die MatoLoop-Modelle konnten nicht geladen werden.')
  } finally {
    modelsLoading.value = false
  }
}

onMounted(async () => {
  try {
    const api = await loadOffice()
    if (!active) return
    if (!api.context?.mailbox ||
        !api.context.requirements.isSetSupported('DialogApi', '1.1') ||
        !api.context.requirements.isSetSupported('DialogOrigin', '1.1')) {
      error.value = 'Öffne das Add-in in Outlook im Web oder im neuen Outlook für Windows.'
      return
    }
    office.value = api
    currentItemId = api.context.mailbox.item?.itemId
    if (api.context.mailbox.addHandlerAsync && api.EventType?.ItemChanged) {
      api.context.mailbox.addHandlerAsync(api.EventType.ItemChanged, itemChanged)
    }
    if (token.value) await loadModels()
  } catch {
    error.value = 'Die Outlook-Schnittstelle konnte nicht geladen werden.'
  }
})

onUnmounted(() => {
  active = false
  generation?.abort()
  dialog?.close()
  office.value?.context.mailbox.removeHandlerAsync?.(office.value.EventType.ItemChanged)
})

function itemChanged() {
  if (!active) return
  selectionVersion += 1
  generation?.abort()
  if (currentItemId) {
    itemStates.set(currentItemId, {
      instructions: instructions.value, revisionInstructions: revisionInstructions.value,
      result: result.value, resultAction: resultAction.value, resultItemId,
      previousRevision: previousRevision.value, styleApplied: styleApplied.value,
      researchIncomplete: researchIncomplete.value, truncated: truncated.value
    })
  }
  currentItemId = office.value.context.mailbox.item?.itemId
  clearResult()
  steps.value = []
  instructions.value = ''
  const saved = itemStates.get(currentItemId)
  if (saved) {
    instructions.value = saved.instructions
    revisionInstructions.value = saved.revisionInstructions
    result.value = saved.result
    resultAction.value = saved.resultAction
    resultItemId = saved.resultItemId
    previousRevision.value = saved.previousRevision
    styleApplied.value = saved.styleApplied
    researchIncomplete.value = saved.researchIncomplete
    truncated.value = saved.truncated
  }
  if (token.value) error.value = ''
}

async function connect() {
  const api = office.value
  error.value = ''
  connecting.value = true
  try {
    const url = new URL(router.resolve({ name: 'outlook-connect' }).href, window.location.origin).href
    const opened = await officeCall(api, (callback) => api.context.ui.displayDialogAsync(url, { height: 60, width: 30 }, callback))
    if (!active) {
      opened.close()
      return
    }
    dialog = opened
    opened.addEventHandler(api.EventType.DialogEventReceived, () => {
      if (dialog !== opened) return
      dialog = null
      connecting.value = false
    })
    opened.addEventHandler(api.EventType.DialogMessageReceived, async (event) => {
      if (dialog !== opened) return
      const message = dialogMessage(event)
      if (message?.type !== 'token' || typeof message.token !== 'string') return
      dialog = null
      opened.close()
      storeToken(message.token)
      await loadModels()
      connecting.value = false
    })
  } catch {
    connecting.value = false
    error.value = 'Das Anmeldefenster konnte nicht geöffnet werden.'
  }
}

async function disconnect() {
  const revoke = call('/outlook/token', { method: 'DELETE' })
  clearConnection()
  error.value = ''
  try {
    await revoke
  } catch (err) {
    if (active && !token.value && err?.response?.status !== 401) {
      error.value = 'Die Verbindung wurde hier getrennt, aber MatoLoop konnte sie nicht widerrufen.'
    }
  }
}

function clearConnection() {
  storeToken('')
  models.value = []
  modelId.value = null
  profiles.value = []
  agentProfileId.value = null
  explicitProfile.value = false
  steps.value = []
}

function clearResult() {
  result.value = ''
  resultAction.value = null
  previousRevision.value = null
  resultItemId = null
  revisionInstructions.value = ''
  styleApplied.value = false
  researchIncomplete.value = false
  truncated.value = false
}

function editDraft(value) {
  result.value = value || ''
  previousRevision.value = null
}

function undoRevision() {
  if (!previousRevision.value) return
  result.value = previousRevision.value.text
  styleApplied.value = previousRevision.value.styleApplied
  researchIncomplete.value = previousRevision.value.researchIncomplete
  previousRevision.value = null
}

async function run(action, quickInstruction = '') {
  if (busy.value || inserting.value || !model.value) return
  const revise = action === 'revise_reply'
  const revisionInstruction = quickInstruction || revisionInstructions.value.trim()
  if (revise && (!result.value.trim() || !revisionInstruction)) return
  if (revise && result.value.trim().length > MAX_BODY) {
    error.value = 'Der Entwurf ist für die KI-Überarbeitung zu lang. Kürze ihn auf höchstens 16.000 Zeichen.'
    return
  }
  const api = office.value
  const item = api.context.mailbox.item
  if (!item?.itemId || !item.body) {
    error.value = 'Öffne zuerst eine E-Mail.'
    return
  }
  const itemId = item.itemId
  if (revise && itemId !== resultItemId) {
    error.value = 'Öffne die ursprüngliche E-Mail, um diesen Entwurf zu überarbeiten.'
    return
  }
  const selection = selectionVersion
  if (!revise && resultAction.value === 'draft_reply' && result.value.trim()) {
    busy.value = action
    let replace
    try {
      replace = await confirm(
        'Der aktuelle Antwortentwurf wird bei erfolgreicher Erstellung ersetzt. Möchtest du fortfahren?',
        'Antwortentwurf ersetzen',
        { okLabel: 'Fortfahren', okColor: 'primary' }
      )
    } finally {
      busy.value = null
    }
    if (!replace || !active || selection !== selectionVersion || api.context.mailbox.item?.itemId !== itemId) return
  }
  error.value = ''
  const revisionSnapshot = revise
    ? { text: result.value, styleApplied: styleApplied.value, researchIncomplete: researchIncomplete.value }
    : null
  steps.value = []
  showStep('reading_email')
  busy.value = action
  const controller = new AbortController()
  generation = controller
  try {
    const body = await officeCall(api, (callback) => item.body.getAsync(api.CoercionType.Text, callback)).catch(() => null)
    if (!active || controller.signal.aborted) return
    const text = body?.trim()
    if (!text) {
      error.value = 'Die E-Mail konnte nicht gelesen werden.'
      return
    }
    if (api.context.mailbox.item?.itemId !== itemId) {
      error.value = 'Die geöffnete E-Mail hat sich geändert. Starte die Aktion erneut.'
      return
    }
    const sourceTruncated = text.length > MAX_BODY
    const response = await request('/outlook/generate', {
      method: 'POST',
      headers: { Accept: 'text/event-stream' },
      signal: controller.signal,
      body: JSON.stringify({
        action,
        modelId: modelId.value,
        agentProfileId: explicitProfile.value ? agentProfileId.value : null,
        subject: (item.subject || '').slice(0, 1024),
        body: text.slice(0, MAX_BODY),
        replyInstructions: revise ? revisionInstruction : action === 'draft_reply' ? instructions.value : '',
        ...(revise ? { previousDraft: revisionSnapshot.text, ...(quickInstruction ? { allowResearch: false } : {}) } : {})
      })
    })
    const data = await readGeneration(response)
    if (!active || controller.signal.aborted) return
    if (api.context.mailbox.item?.itemId !== itemId) {
      error.value = 'Die geöffnete E-Mail hat sich geändert. Starte die Aktion erneut.'
      return
    }
    resultItemId = itemId
    resultAction.value = action === 'summarize' ? 'summarize' : 'draft_reply'
    truncated.value = sourceTruncated
    previousRevision.value = revisionSnapshot
    styleApplied.value = data.styleApplied
    researchIncomplete.value = data.researchIncomplete || (revise && researchIncomplete.value)
    result.value = data.text
    if (!quickInstruction) revisionInstructions.value = ''
    showStep('complete')
  } catch (err) {
    if (active && !controller.signal.aborted) handleError(err, 'MatoLoop konnte die Anfrage nicht verarbeiten.')
  } finally {
    controller.abort()
    if (generation === controller) generation = null
    busy.value = null
  }
}

function copyFromEmbeddedPane(text) {
  const field = document.createElement('textarea')
  const previousFocus = document.activeElement
  field.value = text
  field.readOnly = true
  field.className = 'app-sr-only'
  document.body.append(field)
  try {
    field.focus({ preventScroll: true })
    field.select()
    return document.execCommand('copy')
  } finally {
    field.remove()
    previousFocus?.focus({ preventScroll: true })
  }
}

async function copySummary() {
  await copyResult('Markdown')
}

async function copyDraft() {
  await copyResult('Entwurf')
}

async function copyResult(label) {
  try {
    await copyToClipboard(result.value).catch((err) => {
      // Outlook's iframe can deny the Clipboard API even when it exists.
      if (!navigator.clipboard || !copyFromEmbeddedPane(result.value)) throw err
    })
    if (active) $q.notify({ type: 'positive', message: `${label} kopiert.` })
  } catch {
    if (active) $q.notify({ type: 'negative', message: `${label} konnte nicht kopiert werden.` })
  }
}

async function openReply() {
  if (busy.value || inserting.value || resultAction.value !== 'draft_reply' || !result.value.trim()) return
  const api = office.value
  const item = api.context.mailbox.item
  error.value = ''
  if (item?.itemId !== resultItemId || typeof item.displayReplyFormAsync !== 'function') {
    error.value = 'Öffne die ursprüngliche E-Mail in einem unterstützten Outlook-Client oder kopiere den Entwurf manuell.'
    return
  }
  inserting.value = true
  try {
    const text = document.createElement('div')
    text.textContent = result.value
    await officeCall(api, (callback) => item.displayReplyFormAsync(text.innerHTML.replace(/\r?\n/g, '<br>'), callback))
  } catch {
    error.value = 'Die Antwort konnte nicht geöffnet werden. Du kannst den Entwurf manuell kopieren.'
  } finally {
    inserting.value = false
  }
}
</script>

<style scoped>
.outlook-pane {
  block-size: 100dvh;
  overflow: auto;
  scrollbar-gutter: stable both-edges;
  background: var(--app-surface);
  color: var(--app-text);
}

.outlook-content {
  box-sizing: border-box;
  inline-size: 100%;
  max-inline-size: 44rem;
  margin-inline: auto;
  padding: clamp(16px, 4vw, 24px);
  gap: 20px;
  overflow-wrap: anywhere;
}

.outlook-group,
.outlook-actions {
  gap: 8px;
}

.outlook-group {
  min-inline-size: 0;
}

.outlook-group > .q-btn,
.outlook-actions > .q-btn {
  max-inline-size: 100%;
}

.outlook-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  container-type: inline-size;
}

.outlook-primary-actions,
.outlook-revision-actions {
  justify-content: flex-start;
}

.outlook-reply-action {
  position: sticky;
  bottom: 0;
  display: flex;
  justify-content: flex-end;
  padding-block: 8px;
  background: var(--app-surface);
}

.outlook-reply-action > .q-btn {
  max-inline-size: 100%;
}

.outlook-progress {
  background: var(--app-surface-tonal);
}

@container (max-width: 24rem) {
  .outlook-primary-actions > .q-btn {
    flex-basis: 100%;
  }
}
</style>
