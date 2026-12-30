<template>
  <section :aria-busy="agents.loading">
    <q-toolbar class="settings-detail-toolbar q-px-none q-mb-md">
      <SettingsDetailHeading :title="isCreate ? 'Profil erstellen' : editingAgent?.name || 'Profil bearbeiten'"
        back-label="Zurück zu den Agentenprofilen" :disable="agents.saving" :to="listRoute">
        Aufgabe und Arbeitsweise des Agenten.
      </SettingsDetailHeading>
      <div v-if="!accessProtected" class="settings-scope-actions row items-center">
        <q-btn unelevated no-caps color="primary" icon="save" label="Speichern" :loading="agents.saving" :disable="blocked || loadFailed || !dirty" @click="saveAgent" />
      </div>
    </q-toolbar>
    <q-banner v-if="blocked" rounded class="app-surface-tonal q-mb-md">Deine Gruppe kann keine eigenen Agentenprofile verwalten.</q-banner>
    <q-banner v-else-if="notFound" rounded class="app-surface-tonal q-mb-md">
      Das Agentenprofil wurde nicht gefunden.
      <template #action><q-btn flat no-caps color="primary" label="Erneut laden" @click="load" /></template>
    </q-banner>
    <div v-else-if="loadFailed" class="text-body2 app-muted" role="status">
      Das Agentenprofil konnte nicht geladen werden.
      <q-btn flat dense no-caps color="primary" label="Erneut laden" @click="load" />
    </div>
    <q-form v-else ref="formRef" @submit.prevent="saveAgent">
      <SettingsSection v-model="section" aria-label="Agentenprofil">
        <q-tab name="profile" icon="badge" label="Profil" />
        <q-tab name="access" icon="tune" label="Weitere Einstellungen" />
      </SettingsSection>
      <q-tab-panels v-model="section" class="bg-transparent">
        <q-tab-panel name="profile" class="q-pa-none">
          <q-card flat class="app-surface">
            <q-card-section class="q-gutter-md">
              <q-input dense v-model="form.name" outlined maxlength="80" label="Name" :disable="isProtected" :rules="[requiredRule]" />
              <q-input dense v-model="form.description" outlined maxlength="500" type="textarea" autogrow label="Beschreibung" :disable="accessProtected" />
              <div v-if="isBuiltin" class="text-caption app-muted">Änderungen gelten für die gesamte Instanz und für Profile, die diese Werte erben.</div>
              <AppSelect dense v-if="!isProtected" v-model="form.baseProfileId" outlined emit-value map-options label="Basisprofil" :options="baseProfileOptions" @update:model-value="applyInheritedValues" />
              <div v-if="!isProtected" class="text-caption app-muted">Nicht angepasste Einstellungen werden vom Basisprofil übernommen.</div>
              <template v-for="field in textFields" :key="field.key">
                <q-btn-toggle v-if="!isProtected" :model-value="ownership[field.key] ? 'own' : 'inherit'" unelevated no-caps toggle-color="primary" :options="inheritOptions" role="group" :aria-label="`${field.label} übernehmen oder anpassen`" @update:model-value="setOwnership(field.key, $event)" />
                <q-input dense v-model="form[field.key]" outlined type="textarea" autogrow :label="field.label" :maxlength="field.max" :disable="accessProtected || !ownership[field.key]" :rules="field.key === 'instructions' && ownership.instructions ? [requiredRule] : []" />
              </template>
              <q-btn-toggle v-if="!isProtected" :model-value="ownership.maxToolCalls ? 'own' : 'inherit'" unelevated no-caps toggle-color="primary" :options="inheritOptions" @update:model-value="setOwnership('maxToolCalls', $event)" />
              <q-checkbox dense :model-value="form.maxToolCalls === null" label="Tool-Aufrufe unbegrenzt" :disable="accessProtected || !ownership.maxToolCalls" @update:model-value="form.maxToolCalls = $event ? null : 25" />
              <q-input dense v-if="form.maxToolCalls !== null" v-model.number="form.maxToolCalls" outlined type="number" min="1" label="Maximale Tool-Aufrufe" :disable="accessProtected || !ownership.maxToolCalls" :rules="[toolLimitRule]" />
              <div class="text-caption app-muted">Unbegrenzte Aufrufe können Modell- und Dienstkosten erhöhen.</div>
              <q-btn-toggle v-if="!isProtected" :model-value="ownership.maxSubagents ? 'own' : 'inherit'" unelevated no-caps toggle-color="primary" :options="inheritOptions" role="group" aria-label="Anzahl Subagenten übernehmen oder anpassen" @update:model-value="setOwnership('maxSubagents', $event)" />
              <q-input dense outlined type="number" min="0" :max="agents.maxSubagents" v-model.number="form.maxSubagents" label="Erlaubte Anzahl Subagenten"
                :hint="form.maxSubagents > agents.maxSubagents ? `Durch die Instanz auf ${agents.maxSubagents} begrenzt.` : `0 deaktiviert Subagenten. Instanzlimit: ${agents.maxSubagents} pro Hauptsession.`"
                :disable="accessProtected || !ownership.maxSubagents" :rules="[subagentLimitRule]" />
              <AppSelect dense v-for="field in booleanFields" :key="field.key" :model-value="modelValue(field.key)" outlined emit-value map-options :label="field.label" :hint="field.hint" :options="inheritedOptions(field.key, [{ label: 'An', value: true }, { label: 'Aus', value: false }])" :disable="accessProtected" @update:model-value="setModelValue(field.key, $event)" />
              <AppSelect dense :model-value="modelValue('assistantContext')" outlined emit-value map-options label="Assistenzkontext" :options="inheritedOptions('assistantContext', assistantContextOptions)" :disable="accessProtected" @update:model-value="setModelValue('assistantContext', $event)" />
              <q-btn-toggle v-if="!isProtected" :model-value="ownership.sessionWritePaths ? 'own' : 'inherit'" unelevated no-caps toggle-color="primary" :options="inheritOptions" @update:model-value="setOwnership('sessionWritePaths', $event)" />
              <AppSelect dense v-model="form.sessionWriteMode" outlined emit-value map-options label="Schreiben in die Session-Ablage" :options="sessionWriteModeOptions" :disable="accessProtected || !ownership.sessionWritePaths" />
              <q-input dense v-if="form.sessionWriteMode === 'paths'" v-model="form.sessionWritePathsText" outlined type="textarea" autogrow label="Erlaubte relative Pfade" :disable="accessProtected || !ownership.sessionWritePaths" :rules="[sessionWritePathsRule]" />
              <q-btn v-if="isBuiltin && !accessProtected" flat no-caps color="primary" icon="restore" label="Auf Werkseinstellungen zurücksetzen" :disable="!canReset" @click="resetProfile" />
            </q-card-section>
          </q-card>
        </q-tab-panel>
        <q-tab-panel name="access" class="q-pa-none">
          <p class="text-body2 app-muted">Diese Einstellungen werden in ihren jeweiligen Verwaltungsbereichen gepflegt.</p>
          <q-banner v-if="isCreate" rounded class="app-surface-tonal q-mb-md">Speichere den Agenten zuerst, um seine weiteren Einstellungen zu öffnen.</q-banner>
          <q-card flat class="app-surface">
            <q-card-section class="row items-center q-col-gutter-md">
              <q-icon name="face" color="primary" size="sm" class="col-auto" />
              <div class="col">
                <div class="text-subtitle1 text-weight-bold">Persona</div>
                <div class="text-body2 app-muted">{{ editingAgent?.resolvedPersonaName || 'Globale Persona' }}</div>
              </div>
              <div v-if="admin || auth.groupPermissions.personas !== false" class="col-12 col-sm-auto">
                <q-btn flat no-caps color="primary" label="Persona öffnen" :disable="!editingAgent || agents.loading || agents.saving" :to="{ name: admin ? 'admin-personas' : 'settings-personalization', query: { ...(!admin ? { tab: 'assistant' } : {}), profileId: editingAgent?.id } }" />
              </div>
            </q-card-section>
            <q-separator v-if="admin || auth.groupPermissions.modelDefaults !== false" />
            <q-card-section v-if="admin || auth.groupPermissions.modelDefaults !== false" class="row items-center q-col-gutter-md">
              <q-icon name="stars" color="primary" size="sm" class="col-auto" />
              <div class="col">
                <div class="text-subtitle1 text-weight-bold">Modell</div>
                <div class="text-body2 app-muted">Agentmodell und Reasoning-Vorgabe dieses Agenten.</div>
              </div>
              <div class="col-12 col-sm-auto">
                <q-btn flat no-caps color="primary" label="Modelleinstellungen öffnen" :disable="!accessProfileId || agents.loading || agents.saving" :to="{ name: admin ? 'admin-model-defaults' : 'settings-model-defaults', query: { profileId: accessProfileId } }" />
              </div>
            </q-card-section>
            <q-separator v-if="admin || auth.groupPermissions.toolRules !== false" />
            <q-card-section v-if="admin || auth.groupPermissions.toolRules !== false" class="row items-center q-col-gutter-md">
              <q-icon name="build" color="primary" size="sm" class="col-auto" />
              <div class="col">
                <div class="text-subtitle1 text-weight-bold">Tool-Rechte</div>
                <div class="text-body2 app-muted">Tool-Einstellungen und eigene Regeln dieses Agenten.</div>
              </div>
              <div class="col-12 col-sm-auto">
                <q-btn flat no-caps color="primary" label="Tool-Rechte öffnen" :disable="!accessProfileId || agents.loading || agents.saving" :to="{ name: admin ? 'admin-tools' : 'settings-tools', query: { profileId: accessProfileId } }" />
              </div>
            </q-card-section>
            <q-separator />
            <q-card-section class="row items-center q-col-gutter-md">
              <q-icon name="extension" color="primary" size="sm" class="col-auto" />
              <div class="col">
                <div class="text-subtitle1 text-weight-bold">Integrationen</div>
                <div class="text-body2 app-muted">Einzelne Verbindungen und deren Rechte werden unter Integrationen konfiguriert.</div>
              </div>
              <div class="col-12 col-sm-auto">
                <q-btn flat no-caps color="primary" label="Integrationen öffnen" :to="{ name: admin ? 'admin-integrations' : 'settings-integrations', query: { tab: 'management' } }" />
              </div>
              <div v-if="accessProfileId && (auth.isAdmin || agents.personalAgentsEnabled && agents.personalToolPermissionsEnabled)" class="col-12">
                <ProfileIntegrationDefault :profile-id="accessProfileId" :scope="admin ? 'instance' : 'personal'" />
              </div>
            </q-card-section>
          </q-card>
        </q-tab-panel>
      </q-tab-panels>
    </q-form>
    <q-inner-loading :showing="agents.loading" />
  </section>
</template>

<script setup>
import SettingsSection from 'src/features/settings/SettingsSection.vue'
import AppSelect from 'src/shared/ui/AppSelect.vue'
import SettingsDetailHeading from 'src/features/settings/SettingsDetailHeading.vue'
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { useQuasar } from 'quasar'
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter } from 'vue-router'
import { useConfirm } from 'src/composables/confirm'
import { useAgentProfileStore } from 'stores/agent-profiles'
import { useAuthStore } from 'stores/auth'
import ProfileIntegrationDefault from 'src/features/integrations/ProfileIntegrationDefault.vue'

defineOptions({ name: 'AgentProfileEditorPage' })
const $q = useQuasar()
const route = useRoute()
const router = useRouter()
const { confirm } = useConfirm()
const agents = useAgentProfileStore()
const auth = useAuthStore()
const formRef = ref(null)
const editingAgent = ref(null)
const loadFailed = ref(false)
const notFound = ref(false)
const savedPayload = ref('')
const section = ref('profile')
let loadToken = 0
const admin = computed(() => String(route.name).startsWith('admin-'))
const scope = computed(() => admin.value ? 'instance' : 'personal')
const listRoute = computed(() => admin.value ? { name: 'admin-agents', query: { tab: 'management' } } : { name: 'settings-agents' })
const isCreate = computed(() => ['settings-agent-create', 'admin-agent-create'].includes(route.name))
const isProtected = computed(() => editingAgent.value?.protected === true)
const isBuiltin = computed(() => admin.value && isProtected.value && Boolean(editingAgent.value?.accessBaseline))
const accessProfileId = computed(() => editingAgent.value?.id)
const accessProtected = computed(() => admin.value && !auth.isAdmin || isProtected.value && !isBuiltin.value)
const blocked = computed(() => !admin.value && !auth.isAdmin && !agents.personalAgentsEnabled)
const inheritOptions = [{ label: 'Erben', value: 'inherit' }, { label: 'Eigener Wert', value: 'own' }]
const INHERIT_MODEL_VALUE = '__inherit__'
const textFields = [{ key: 'instructions', label: 'Anweisungen', max: 16000 }, { key: 'runtimeInstructions', label: 'Laufzeit-Hinweis', max: 4000 }]
const booleanFields = [{ key: 'todoEnabled', label: 'Session-Aufgaben' }, { key: 'repositoryInstructionsEnabled', label: 'Repository-Regeln automatisch laden', hint: 'Berücksichtigt AGENTS.md, Copilot-, Claude-, Gemini- und Cursor-Regeln mit ihren Verzeichnis- und Dateimustern. Bestehende Zugriffsrechte gelten weiterhin.' }, { key: 'temporaryFilesEnabled', label: 'Temporären Arbeitsordner automatisch freigeben', hint: 'Erlaubt zusätzlich zum standardmäßigen Lesen auch Schreiben im eigenen Session-Tempordner des ausgewählten Computers. Andere Sessionordner und Löschen benötigen normale Dateirechte. Interne Tool-Zwischendateien sind davon unabhängig. Computersperren und der Schutz vertraulicher Daten gelten weiterhin.' }]
const sessionWriteModeOptions = [{ label: 'Unbeschränkt', value: 'unrestricted' }, { label: 'Alles verweigern', value: 'denied' }, { label: 'Nur angegebene Pfade', value: 'paths' }]
const assistantContextOptions = [{ label: 'Automatisch', value: 'automatic' }, { label: 'Bei Nachfrage', value: 'on_demand' }, { label: 'Deaktiviert', value: 'disabled' }]
const defaults = { instructions: '', runtimeInstructions: '', maxToolCalls: 25, todoEnabled: false, maxSubagents: 0, repositoryInstructionsEnabled: false, temporaryFilesEnabled: false, assistantContext: 'on_demand' }
const scalarFields = Object.keys(defaults)
const form = reactive({ name: '', description: '', baseProfileId: null, ...defaults, sessionWriteMode: 'unrestricted', sessionWritePathsText: '' })
const ownership = reactive(Object.fromEntries([...scalarFields, 'sessionWritePaths'].map((field) => [field, false])))
const baseProfiles = computed(() => agents.baseProfiles)
const baseProfileOptions = computed(() => baseProfiles.value.map((agent) => ({ label: agent.name, value: agent.id })))
const baseProfile = computed(() => editingAgent.value?.accessBaseline || baseProfiles.value.find((agent) => agent.id === form.baseProfileId))
const dirty = computed(() => !accessProtected.value && Boolean(savedPayload.value) && JSON.stringify(requestPayload()) !== savedPayload.value)
const canReset = computed(() => isBuiltin.value && !accessProtected.value && !agents.saving && !agents.loading && (editingAgent.value.customized || dirty.value))
const requiredRule = (value) => Boolean(String(value || '').trim()) || 'Pflichtfeld'
const toolLimitRule = (value) => Number.isSafeInteger(value) && value > 0 || 'Eine positive ganze Zahl eingeben.'
function subagentLimitRule(value) {
  const saved = isBuiltin.value ? editingAgent.value.maxSubagents : editingAgent.value?.overrides?.maxSubagents
  return Number.isSafeInteger(value) && value >= 0 && (value <= agents.maxSubagents || value === saved) || `Eine ganze Zahl von 0 bis ${agents.maxSubagents} eingeben.`
}
const sessionWritePaths = () => form.sessionWritePathsText.split('\n').map((path) => path.trim()).filter(Boolean)
const sessionWritePathsRule = () => form.sessionWriteMode !== 'paths' || sessionWritePaths().length > 0 && sessionWritePaths().every((path) => !path.startsWith('/') && !path.endsWith('/') && !path.includes('\\') && !path.includes('//') && !path.split('/').some((part) => part === '.' || part === '..') && !/[*?[\]{}]/.test(path)) || 'Mindestens einen normalisierten relativen POSIX-Pfad eingeben.'

function requestPayload() {
  const overrides = Object.fromEntries(scalarFields.filter((field) => ownership[field]).map((field) => [field, typeof form[field] === 'string' ? form[field].trim() : form[field]]))
  if (ownership.sessionWritePaths) overrides.sessionWritePaths = form.sessionWriteMode === 'unrestricted' ? null : form.sessionWriteMode === 'denied' ? [] : sessionWritePaths()
  return { name: form.name.trim(), description: form.description.trim(), baseProfileId: form.baseProfileId, overrides }
}
function assignValues(agent) {
  for (const field of scalarFields) form[field] = agent?.[field] ?? defaults[field]
  if (agent?.maxToolCalls === null) form.maxToolCalls = null
  const paths = agent?.sessionWritePaths
  form.sessionWriteMode = paths == null ? 'unrestricted' : paths.length ? 'paths' : 'denied'
  form.sessionWritePathsText = paths?.join('\n') || ''
}
function applyInheritedValues() {
  if (!baseProfile.value) return
  const current = Object.fromEntries(scalarFields.filter((field) => ownership[field]).map((field) => [field, form[field]]))
  const paths = { sessionWriteMode: form.sessionWriteMode, sessionWritePathsText: form.sessionWritePathsText }
  assignValues(baseProfile.value)
  Object.assign(form, current, ownership.sessionWritePaths ? paths : {})
}
function setOwnership(field, value) { ownership[field] = value === 'own'; applyInheritedValues() }
function modelValue(field) { return ownership[field] ? form[field] : INHERIT_MODEL_VALUE }
function setModelValue(field, value) {
  ownership[field] = value !== INHERIT_MODEL_VALUE
  if (ownership[field]) form[field] = value
  else applyInheritedValues()
}
function inheritedOptions(field, options, emptyLabel = 'Standard') {
  if (isBuiltin.value) return options
  const inherited = baseProfile.value?.[field]
  return [{ label: `Erben: ${options.find((item) => item.value === inherited)?.label || (inherited ? 'Nicht verfügbar' : emptyLabel)}`, value: INHERIT_MODEL_VALUE }, ...options]
}
function assignForm(agent = null) {
  form.name = agent?.name || ''
  form.description = agent?.description || ''
  form.baseProfileId = isBuiltin.value ? agent.id : agent?.baseProfileId || baseProfiles.value[0]?.id
  for (const field of Object.keys(ownership)) ownership[field] = isBuiltin.value || Object.hasOwn(agent?.overrides || {}, field)
  assignValues(agent || baseProfile.value)
  savedPayload.value = JSON.stringify(requestPayload())
}
async function load() {
  const token = ++loadToken
  editingAgent.value = null
  savedPayload.value = ''
  loadFailed.value = false
  notFound.value = false
  agents.selectScope(scope.value)
  try {
    await agents.fetchAgents(scope.value)
    if (token !== loadToken) return
    if (blocked.value) return
    if (!isCreate.value) {
      editingAgent.value = agents.byId(String(route.params.agentId || ''))
      if (!editingAgent.value || editingAgent.value.scope !== scope.value) { notFound.value = true; loadFailed.value = true; return }
    }
    assignForm(editingAgent.value)
  } catch { if (token === loadToken) loadFailed.value = true }
}
async function saveAgent() {
  if (accessProtected.value || blocked.value || agents.loading || agents.saving || loadFailed.value || !dirty.value) return
  const invalid = ownership.maxToolCalls && form.maxToolCalls !== null && toolLimitRule(form.maxToolCalls) !== true ||
    ownership.maxSubagents && subagentLimitRule(form.maxSubagents) !== true || ownership.sessionWritePaths && sessionWritePathsRule() !== true
  if (invalid || !form.name.trim() || ownership.instructions && !form.instructions.trim()) { section.value = 'profile'; await nextTick() }
  if (!await formRef.value?.validate() || invalid) return
  await persistProfile()
}
async function resetProfile() {
  if (!canReset.value) return
  const agent = editingAgent.value
  const confirmed = await confirm(
    'Gespeicherte und ungespeicherte Änderungen im Reiter „Profil“ gehen verloren. Abgeleitete Profile übernehmen wieder die Werkseinstellungen für geerbte Werte. Tool-Rechte, Integrationen, Modell und Persona bleiben unverändert.',
    `„${agent.name}“ zurücksetzen?`, { okLabel: 'Zurücksetzen' }
  )
  if (confirmed && editingAgent.value === agent && canReset.value) await persistProfile(true)
}
async function persistProfile(reset = false) {
  try {
    const creating = isCreate.value
    const payload = reset ? { name: form.name, description: baseProfile.value.description, baseProfileId: form.baseProfileId, overrides: {} } : requestPayload()
    const saved = creating ? await agents.createAgent(payload) : await agents.updateAgent(editingAgent.value.id, payload)
    editingAgent.value = saved
    assignForm(saved)
    if (reset) formRef.value?.resetValidation()
    if (creating) await router.replace({ name: admin.value ? 'admin-agent-edit' : 'settings-agent-edit', params: { agentId: saved.id } })
    $q.notify({ type: 'positive', message: reset ? 'Profil auf Werkseinstellungen zurückgesetzt' : creating ? 'Agent erstellt' : 'Agent gespeichert' })
  } catch { /* Central API toast. */ }
}
async function confirmDiscardedChanges() {
  if (agents.saving) return false
  return !dirty.value || confirm('Sollen die ungespeicherten Änderungen verworfen werden?', 'Änderungen verwerfen?', { okLabel: 'Verwerfen' })
}
onMounted(load)
watch(() => [route.name, route.params.agentId], load)
onBeforeRouteUpdate(confirmDiscardedChanges)
onBeforeRouteLeave(confirmDiscardedChanges)
</script>
