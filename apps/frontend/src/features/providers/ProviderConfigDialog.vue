<template>
  <q-dialog :model-value="modelValue" :transition-duration="0" @hide="handleHide">
    <q-card class="provider-dialog app-surface">
      <q-card-section class="row items-start no-wrap q-gutter-md">
        <q-avatar color="primary" text-color="white" :icon="dialogIcon" />
        <div class="col">
          <div class="text-h6">{{ dialogTitle }}</div>
          <div class="text-body2 app-muted">
            <template v-if="isAdaptive">Das Klassifikationsmodell wählt für jede Anfrage eine der drei Stufen aus.</template>
            <template v-else>{{ isEditing ? 'Verbindung und Zugang bearbeiten.' : 'Wähle einen Provider für Chat- oder Medienmodelle.' }}</template>
          </div>
        </div>
        <q-btn flat round dense icon="close" aria-label="Dialog schließen" @click="close" />
      </q-card-section>

      <q-separator />

      <q-card-section class="provider-dialog__body q-gutter-md scroll">
        <AppSelect dense
          v-model="providerType"
          outlined
          emit-value
          map-options
          label="Provider"
          :options="providerOptions"
          :disable="isEditing"
        />

        <AppSelect dense
          v-if="isRealtime"
          v-model="realtimeService"
          outlined
          emit-value
          map-options
          label="Dienst"
          :options="realtimeServices"
          :disable="isEditing"
        />

        <div v-if="providerType && !isAdaptive" class="provider-form-grid">
          <AppSelect dense
            v-if="auth.modelTrustEnabled"
            v-model="form.trust_level"
            outlined
            emit-value
            map-options
            label="Vertrauenslevel"
            :options="trustLevelOptions"
            @update:model-value="selectTrust"
          />
          <q-toggle dense
            v-model="form.pseudonymization_enabled"
            color="primary"
            label="Kennungen und Secrets pseudonymisieren"
          />
          <AppSelect dense
            v-model="form.memory_policy"
            class="provider-form-section"
            outlined
            emit-value
            map-options
            label="Memory-Policy"
            :options="memoryPolicyOptions"
            hint="Kann Memory für alle Modelle dieses Providers erlauben oder sperren."
          />
          <div v-if="supportsWebsocket" class="provider-form-section">
            <q-toggle dense
              :model-value="websocketAllowed && form.websocket_enabled"
              :disable="!websocketAllowed || Boolean(codexLogin) || codexLoading"
              color="primary"
              label="WebSocket verwenden"
              @update:model-value="form.websocket_enabled = $event"
            />
            <div class="text-caption app-muted">
              {{ websocketAllowed
                ? 'Nutzt bei unterstützten Modellen eine dauerhafte Verbindung und sendet nach Möglichkeit nur Änderungen.'
                : 'Für diese Instanz deaktiviert. MatoLoop nutzt HTTP-Streaming.' }}
            </div>
          </div>
        </div>

        <q-form v-if="isConfiguredProvider" ref="formRef" class="provider-form-grid">
          <q-input dense
            v-model="form.name"
            outlined
            label="Name"
            lazy-rules
            :rules="[requiredRule]"
          />
          <template v-if="isAdaptive">
            <q-toggle v-model="form.enabled" dense color="primary" label="Provider aktiv" />
            <AdaptiveTargetFields v-model="form.classifier" label="Klassifikationsmodell" />
            <div class="provider-form-section text-body2 app-muted">
              Das Klassifikationsmodell erhält deine Anfrage und ihren Kontext. Die Zielmodelle können den
              Sessionverlauf erhalten. Es gilt das Vertrauenslevel des jeweils verwendeten Modells.
            </div>
          </template>
          <q-input dense
            v-if="!isAdaptive && !isGitHubCopilot && !isAnthropic && !isInternalRealtime"
            v-model="form.base_url"
            outlined
            :label="isAzureSpeech ? 'Azure-Speech-Endpunkt' : 'Base URL'"
            :placeholder="endpointPlaceholder"
            :hint="isAzureSpeech ? 'HTTPS-Ressourcenadresse oder regionaler Endpunkt, ohne API-Pfad oder Abfrageparameter.' : ''"
            lazy-rules
            :rules="[requiredRule, urlRule]"
          />
          <AppSelect dense
            v-if="isOpenAICompatible"
            v-model="form.api_type"
            outlined
            emit-value
            map-options
            label="API-Protokoll"
            :options="apiTypes"
          />
          <q-checkbox dense
            v-if="providerType === 'openai-compatible'"
            v-model="form.send_image_response_format"
            class="provider-form-section"
            label="Bei der Bildgenerierung response_format mitsenden"
          />
          <q-input dense
            v-if="!isAdaptive && !isInternalRealtime"
            v-model="form.api_key"
            outlined
            type="password"
            :label="apiKeyLabel"
            :hint="apiKeyHint"
            :disable="form.remove_api_key"
            lazy-rules
            :rules="(isAzureSpeech || isGitHubCopilot || isAnthropic) && !provider?.hasCredential ? [requiredRule] : []"
          />
          <q-checkbox dense
            v-if="!isAdaptive && !isInternalRealtime && provider?.hasCredential"
            v-model="form.remove_api_key"
            class="provider-form-section"
            :label="isGitHubCopilot ? 'Gespeicherten Token entfernen' : 'Gespeicherten API-Key entfernen'"
          />

          <q-banner v-if="isGitHubCopilot" rounded class="provider-form-section app-surface-tonal">
            Verwende dein bestehendes GitHub-Copilot-Abonnement mit einem Fine-grained Personal Access Token (PAT)
            und der Kontoberechtigung „Copilot Requests“. Richte den Provider am besten in deinen persönlichen
            Einstellungen ein. Die verfügbaren Modelle werden automatisch ermittelt und können nicht manuell hinzugefügt werden.
          </q-banner>
          <q-banner v-if="isAzureSpeech" rounded class="provider-form-section app-surface-tonal">
            Azure Speech transkribiert abgeschlossene Sprachnachrichten und Audiodateien und erzeugt Sprache aus Text.
            Keine Live-Transkription, kein Chat und keine Tool-Aufrufe.
            Das Originalaudio wird ohne Pseudonymisierung an Azure gesendet – auch wenn der Schutz für Kennungen und Secrets aktiviert ist.
            Nach der Modellerkennung kannst du die Modelle unter Standardmodelle für Transkription und Spracherzeugung auswählen.
          </q-banner>
          <q-banner v-if="isInternalRealtime" rounded class="provider-form-section app-surface-tonal">
            Füge nach dem Speichern ein oder mehrere Realtime-Modelle hinzu. Pro Modell kannst du Transkription, Chat, Sprachausgabe und Stimme getrennt festlegen.
          </q-banner>
          <q-banner v-else-if="isRealtime" rounded class="provider-form-section app-surface-tonal">
            Echtzeit-Sprachgespräche senden dein Mikrofon-Audio direkt an den Provider.
            Die Pseudonymisierung schützt übertragene Texte, nicht deine Stimme oder gesprochene Inhalte.
            MatoLoop speichert den Textverlauf, keine Audioaufnahme. Die Datenaufbewahrung beim Provider ist davon unabhängig.
            Füge das Realtime-Modell bzw. Azure-Deployment anschließend manuell hinzu.
          </q-banner>
          <q-banner v-if="providerType === 'kimi-code'" rounded class="provider-form-section app-surface-tonal">
            Verwende einen API-Key aus der Kimi-Code-Konsole, keinen Moonshot-API-Key.
            Das Abonnement ist für persönliche interaktive Nutzung vorgesehen, nicht für unbeaufsichtigte Automatisierung oder geteilten API-Zugang.
            Modelle und Kontextlimits hängen vom Tarif ab.
          </q-banner>
        </q-form>

        <q-form
          v-else-if="providerType === 'openai-codex'"
          ref="formRef"
          class="provider-form-grid"
        >
          <q-banner rounded class="app-surface-tonal">
            ChatGPT Codex nutzt dein ChatGPT-Abonnement ausschließlich als LLM in der MatoLoop-Harness.
          </q-banner>

          <q-input dense
            v-model="form.name"
            outlined
            label="Name"
            maxlength="160"
            :disable="Boolean(codexLogin) || codexLoading"
            lazy-rules
            :rules="[requiredRule]"
          />

          <div class="row items-center q-gutter-sm provider-form-section">
            <q-chip :color="provider?.hasCredential ? 'positive' : 'grey-7'" text-color="white">
              {{ provider?.hasCredential ? 'Verbunden' : 'Nicht verbunden' }}
            </q-chip>
          </div>

          <div v-if="codexLogin" class="q-gutter-md">
            <q-banner rounded class="app-surface-tonal">
              Öffne die ChatGPT-Anmeldeseite und gib dort den folgenden einmaligen Code ein. Der Code läuft nach 15 Minuten ab.
            </q-banner>
            <q-input dense
              :model-value="codexLogin.userCode"
              outlined
              readonly
              label="Einmalcode"
              input-class="text-h6 text-weight-bold text-center"
            >
              <template #append>
                <q-btn flat round dense icon="content_copy" aria-label="Einmalcode kopieren" @click="copyUserCode" />
              </template>
            </q-input>
            <div class="text-caption app-muted">MatoLoop wartet auf den Abschluss der Anmeldung.</div>
          </div>
        </q-form>
      </q-card-section>

      <q-separator />
      <q-card-actions class="q-pa-md">
        <q-btn
          flat
          no-caps
          :label="providerType === 'openai-codex' ? 'Schließen' : 'Abbrechen'"
          @click="close"
        />
        <q-space />
        <template v-if="isConfiguredProvider">
          <q-btn
            unelevated
            no-caps
            color="primary"
            :label="isEditing ? 'Änderungen speichern' : 'Provider hinzufügen'"
            :loading="saving"
            @click="saveConfiguredProvider"
          />
        </template>
        <template v-else-if="providerType === 'openai-codex'">
          <q-btn
            v-if="isEditing"
            unelevated
            no-caps
            color="primary"
            label="Einstellungen speichern"
            :loading="saving"
            :disable="Boolean(codexLogin) || codexLoading"
            @click="saveCodexSettings"
          />
          <q-btn
            v-if="provider?.hasCredential"
            flat
            no-caps
            color="negative"
            label="Verbindung trennen"
            :loading="codexLoading"
            @click="logoutCodex"
          />
          <q-btn
            v-else
            unelevated
            no-caps
            color="primary"
            :label="codexLogin ? 'ChatGPT-Anmeldeseite öffnen' : 'Mit ChatGPT verbinden'"
            :loading="codexLoading"
            @click="codexLogin ? openAuthorization() : startCodexLogin()"
          />
        </template>
      </q-card-actions>
    </q-card>
  </q-dialog>
</template>

<script setup>
import AppSelect from 'src/shared/ui/AppSelect.vue'
import AdaptiveTargetFields from './AdaptiveTargetFields.vue'
import { computed, onUnmounted, reactive, ref, watch } from 'vue'
import { copyToClipboard, useQuasar } from 'quasar'
import { useConfirm } from 'src/composables/confirm'
import { notifyError, withRemovalNotice } from 'src/utils/notifications'
import { useProviderStore } from 'stores/providers'
import { useAuthStore } from 'stores/auth'

defineOptions({ name: 'ProviderConfigDialog' })

const props = defineProps({
  modelValue: { type: Boolean, required: true },
  provider: { type: Object, default: null }
})
const emit = defineEmits(['update:modelValue', 'provider-created', 'provider-updated', 'codex-disconnected'])

const $q = useQuasar()
const { confirm } = useConfirm()
const providers = useProviderStore()
const auth = useAuthStore()
const providerType = ref(null)
const realtimeService = ref('openai-realtime')
const formRef = ref(null)
const saving = ref(false)
const codexLoading = ref(false)
const codexLogin = ref(null)
const form = reactive(defaultForm())
let pollTimer = null
let pollInFlight = false

const apiTypes = [
  { label: 'Chat Completions', value: 'chat_completions' },
  { label: 'Responses API', value: 'responses' }
]
const realtimeServices = [
  { label: 'Azure', value: 'azure-openai-realtime' },
  { label: 'OpenAI-kompatibel', value: 'openai-realtime' },
  { label: 'Interner Sprachstack', value: 'internal-realtime' }
]
const trustLevelOptions = [
  { label: 'Öffentlich', value: 'public' },
  { label: 'Privat', value: 'private' }
]
const memoryPolicyOptions = [
  { label: 'Globale Einstellung übernehmen', value: 'inherit' },
  { label: 'Erlauben', value: 'allow' },
  { label: 'Sperren', value: 'deny' }
]
const isEditing = computed(() => Boolean(props.provider))
const isAdaptive = computed(() => providerType.value === 'adaptive')
const isAzureSpeech = computed(() => providerType.value === 'azure-speech')
const isGitHubCopilot = computed(() => providerType.value === 'github-copilot')
const supportsWebsocket = computed(() => isGitHubCopilot.value || providerType.value === 'openai-codex')
const websocketAllowed = computed(() => props.provider?.websocketAllowed !== false)
const isAnthropic = computed(() => providerType.value === 'anthropic')
const isRealtime = computed(() => providerType.value === 'realtime')
const isInternalRealtime = computed(() => isRealtime.value && realtimeService.value === 'internal-realtime')
const isOpenAICompatible = computed(() => ['openai-compatible', 'kimi-code'].includes(providerType.value))
const isConfiguredProvider = computed(() => isAdaptive.value || isOpenAICompatible.value || isRealtime.value || isAzureSpeech.value || isGitHubCopilot.value || isAnthropic.value || providerType.value === 'lemonade')
const endpointPlaceholder = computed(() => {
  if (isAzureSpeech.value) return 'https://my-speech.cognitiveservices.azure.com'
  if (isRealtime.value) return realtimeService.value === 'azure-openai-realtime'
    ? 'https://my-resource.openai.azure.com'
    : 'https://api.openai.com/v1'
  return providerType.value === 'lemonade' ? 'http://lemonade-host:13305/v1' : 'https://api.example.com/v1'
})
const apiKeyLabel = computed(() => {
  if (isGitHubCopilot.value) return props.provider?.hasCredential ? 'Neuer GitHub-Token (optional)' : 'GitHub-Token (PAT)'
  if (props.provider?.hasCredential) return 'Neuer API-Key (optional)'
  return isAzureSpeech.value ? 'Azure-Speech-API-Key' : isAnthropic.value ? 'Anthropic-API-Key' : 'API-Key (optional)'
})
const apiKeyHint = computed(() => {
  if (isGitHubCopilot.value) {
    if (form.remove_api_key) return 'Ohne Token ist GitHub Copilot in MatoLoop nicht verfügbar.'
    return props.provider?.hasCredential ? 'Leer lassen, um den gespeicherten Token beizubehalten.' : ''
  }
  if (isAzureSpeech.value && form.remove_api_key) return 'Ohne API-Key sind weder Transkription noch Spracherzeugung möglich.'
  if (props.provider?.hasCredential) return 'Leer lassen, um den gespeicherten API-Key beizubehalten.'
  return isAzureSpeech.value ? 'Für Transkription und Spracherzeugung ist ein API-Key der Azure-Speech-Ressource erforderlich.' : ''
})
const providerOptions = computed(() => [
  {
    label: 'MatoLoop Adaptive',
    value: 'adaptive',
    icon: 'alt_route',
    description: 'Wählt je nach Anfrage zwischen vorhandenen Chatmodellen'
  },
  {
    label: 'ChatGPT Codex',
    value: 'openai-codex',
    icon: 'key',
    description: 'ChatGPT-Abonnement über Gerätecode-Anmeldung'
  },
  {
    label: 'GitHub Copilot',
    value: 'github-copilot',
    icon: 'smart_toy',
    description: 'GitHub-Copilot-Abonnement über persönlichen Zugriffstoken'
  },
  {
    label: 'Kimi Code (Abonnement)',
    value: 'kimi-code',
    icon: 'code',
    description: 'Kimi-Abonnement über Kimi-Code-API-Key'
  },
  {
    label: 'Anthropic',
    value: 'anthropic',
    icon: 'hub',
    description: 'Claude über die Anthropic-API mit Prompt-Caching'
  },
  {
    label: 'OpenAI-kompatibel',
    value: 'openai-compatible',
    icon: 'hub',
    description: 'Chat Completions oder Responses API'
  },
  {
    label: 'Lemonade',
    value: 'lemonade',
    icon: 'developer_board',
    description: 'Lokaler Lemonade-Server für Chat- und Medienmodelle'
  },
  {
    label: 'Realtime',
    value: 'realtime',
    icon: 'record_voice_over',
    description: 'Echtzeit-Sprachgespräche mit vorhandenen Modellen oder über Azure und OpenAI-kompatible Endpunkte'
  },
  {
    label: 'Azure Speech',
    value: 'azure-speech',
    icon: 'graphic_eq',
    description: 'Transkription von Audio und Spracherzeugung aus Text'
  }
])
const dialogTitle = computed(() => isEditing.value ? `${props.provider.name} bearbeiten` : 'Provider hinzufügen')
const dialogIcon = computed(() => ({
  adaptive: 'alt_route',
  'openai-codex': 'key',
  'github-copilot': 'smart_toy',
  lemonade: 'developer_board',
  realtime: 'record_voice_over',
  'azure-speech': 'graphic_eq'
})[providerType.value] || 'hub')

function defaultForm(type = null) {
  const isLemonade = type === 'lemonade'
  const isKimi = type === 'kimi-code'
  const defaultName = {
    adaptive: 'MatoLoop Adaptive',
    'kimi-code': 'Kimi Code', 'github-copilot': 'GitHub Copilot', 'openai-codex': 'ChatGPT Codex', anthropic: 'Anthropic'
  }
  return {
    name: defaultName[type] || '',
    enabled: true,
    classifier: null,
    base_url: isKimi ? 'https://api.kimi.ai/coding/v1' : type === 'anthropic' ? 'https://api.anthropic.com/v1' : '',
    api_type: isKimi ? 'responses' : 'chat_completions',
    send_image_response_format: true,
    api_key: '',
    remove_api_key: false,
    trust_level: isLemonade ? 'private' : 'public',
    pseudonymization_enabled: !isLemonade,
    websocket_enabled: true,
    memory_policy: 'inherit'
  }
}

function selectTrust(value) {
  if (value === 'public') form.pseudonymization_enabled = true
}

function requiredRule(value) {
  return Boolean(String(value || '').trim()) || 'Pflichtfeld'
}

function urlRule(value) {
  const message = isAzureSpeech.value
    ? 'Bitte gib einen HTTPS-Endpunkt ohne Zugangsdaten, API-Pfad oder Abfrageparameter ein.'
    : 'Bitte gib eine gültige HTTP-URL ein.'
  try {
    const url = new URL(value)
    if (isRealtime.value) {
      return (url.protocol === 'https:' && !url.username && !url.password && !url.search && !url.hash
        && (realtimeService.value === 'azure-openai-realtime'
          ? ['/', '/openai/v1', '/openai/v1/'].includes(url.pathname)
          : /\/v1\/?$/.test(url.pathname))) || 'Bitte gib einen HTTPS-Realtime-Endpunkt ein; Azure ohne Pfad oder mit /openai/v1, OpenAI-kompatible Dienste mit /v1.'
    }
    if (isAzureSpeech.value) {
      return (url.protocol === 'https:' && !url.username && !url.password
        && url.pathname === '/' && !url.search && !url.hash) || message
    }
    return ['http:', 'https:'].includes(url.protocol) || message
  } catch {
    return message
  }
}

function initialize() {
  clearPolling()
  codexLogin.value = null
  const adapterType = props.provider?.adapterType || null
  const realtime = realtimeServices.some((service) => service.value === adapterType)
  realtimeService.value = realtime ? adapterType : 'openai-realtime'
  providerType.value = realtime ? 'realtime' : adapterType
  const baseUrl = props.provider?.config?.baseUrl || props.provider?.config?.base_url || ''
  if (providerType.value === 'openai-compatible' && [
    'https://api.kimi.ai/coding/v1', 'https://api.kimi.com/coding/v1'
  ].includes(baseUrl.replace(/\/+$/, ''))) providerType.value = 'kimi-code'
  Object.assign(form, defaultForm(providerType.value), props.provider ? {
    name: props.provider.name,
    enabled: props.provider.enabled,
    classifier: props.provider.config?.classifier ?? null,
    base_url: baseUrl,
    api_type: props.provider.config?.apiType || props.provider.config?.api_type || 'chat_completions',
    send_image_response_format: props.provider.config?.sendImageResponseFormat !== false,
    trust_level: props.provider.trustLevel || 'public',
    pseudonymization_enabled: props.provider.pseudonymizationEnabled === true,
    websocket_enabled: props.provider.websocketEnabled !== false,
    memory_policy: props.provider.memoryPolicy || 'inherit'
  } : {})
}

async function saveConfiguredProvider() {
  if (!await formRef.value?.validate()) return
  saving.value = true
  try {
    if (isAdaptive.value) {
      await persistProvider({ name: form.name.trim(), enabled: form.enabled, classifier: form.classifier })
      return
    }
    const payload = {
      name: form.name.trim(),
      trust_level: form.trust_level,
      pseudonymization_enabled: form.pseudonymization_enabled,
      memory_policy: form.memory_policy
    }
    if (!isInternalRealtime.value) {
      payload.api_key = form.remove_api_key ? null : form.api_key.trim() || null
      payload.remove_api_key = form.remove_api_key
      if (!isGitHubCopilot.value) payload.base_url = form.base_url.trim()
      else payload.websocket_enabled = form.websocket_enabled
    }
    if (isOpenAICompatible.value) payload.api_type = form.api_type
    if (providerType.value === 'openai-compatible') payload.send_image_response_format = form.send_image_response_format
    if (isGitHubCopilot.value && payload.remove_api_key && !await confirm(
      'Gespeicherten Token entfernen? GitHub Copilot ist in MatoLoop erst wieder verfügbar, wenn du einen neuen Token hinterlegst.',
      'GitHub-Token entfernen',
      { okLabel: 'Token entfernen' }
    )) return
    await persistProvider(payload)
  } finally {
    saving.value = false
  }
}

async function persistProvider(payload) {
  let providerId = props.provider?.id
  if (props.provider) {
    await providers.updateProvider(props.provider.id, payload)
  } else {
    const adapterType = isOpenAICompatible.value ? 'openai-compatible'
      : isRealtime.value ? realtimeService.value : providerType.value
    providerId = await providers.createProvider(adapterType, payload)
  }
  $q.notify({ type: 'positive', message: 'Provider gespeichert' })
  close()
  if (!props.provider && providerId) emit('provider-created', providerId)
  else if (props.provider) emit('provider-updated', props.provider.id)
}

async function saveCodexSettings() {
  if (!props.provider || !await formRef.value?.validate()) return
  saving.value = true
  try {
    await providers.setProviderPolicy(props.provider.id, { ...providerPolicy(), name: form.name.trim() })
    $q.notify({ type: 'positive', message: 'Provider gespeichert' })
    emit('provider-updated', props.provider.id, false)
    close()
  } finally {
    saving.value = false
  }
}

async function startCodexLogin() {
  if (!await formRef.value?.validate()) return
  const scope = providers.scope
  const providerId = props.provider?.id
  codexLoading.value = true
  try {
    clearPolling()
    const login = await providers.startCodexLogin({
      providerId, name: form.name.trim(), ...providerPolicy()
    }, scope)
    if (!props.modelValue || providerType.value !== 'openai-codex' || props.provider?.id !== providerId || providers.scope !== scope) return
    codexLogin.value = { ...login, scope, status: 'pending' }
    openAuthorization()
    pollTimer = window.setInterval(
      pollCodex,
      Math.max(1000, (login.intervalSeconds || 5) * 1000)
    )
  } finally {
    codexLoading.value = false
  }
}

function openAuthorization() {
  if (codexLogin.value?.verificationUrl) {
    window.open(codexLogin.value.verificationUrl, '_blank', 'noopener,noreferrer')
  }
}

async function copyUserCode() {
  if (!codexLogin.value?.userCode) return
  try {
    await copyToClipboard(codexLogin.value.userCode)
    $q.notify({ type: 'positive', message: 'Einmalcode kopiert' })
  } catch {
    $q.notify({ type: 'negative', message: 'Einmalcode konnte nicht kopiert werden' })
  }
}

async function pollCodex() {
  const login = codexLogin.value
  if (!login || pollInFlight) return
  pollInFlight = true
  try {
    const result = await providers.fetchCodexLogin(login.loginId, login.scope)
    if (!props.modelValue || codexLogin.value !== login || providers.scope !== login.scope) return
    login.status = result.status
    if (result.status !== 'authenticated' && result.status !== 'failed') return
    clearPolling()
    if (result.status === 'authenticated') {
      await providers.refreshAfterCodexLogin(result.providerId, login.scope).catch(() => {})
      if (!props.modelValue || codexLogin.value !== login || providers.scope !== login.scope) return
      $q.notify({ type: 'positive', message: 'ChatGPT Codex verbunden' })
      close()
      emit(isEditing.value ? 'provider-updated' : 'provider-created', result.providerId)
    } else {
      notifyError(result.error, 'Codex-Anmeldung fehlgeschlagen')
      codexLogin.value = null
    }
  } catch {
    if (codexLogin.value === login) {
      clearPolling()
      codexLogin.value = null
    }
  } finally {
    pollInFlight = false
  }
}

async function logoutCodex() {
  const scope = providers.scope
  const providerId = props.provider?.id
  const confirmed = await confirm(
    `Die ChatGPT-Verbindung für „${props.provider?.name}“ trennen?`,
    'Verbindung trennen',
    { okLabel: 'Trennen' }
  )
  if (!confirmed || !providerId || codexLoading.value || !props.modelValue || props.provider?.id !== providerId || providers.scope !== scope) return
  codexLoading.value = true
  try {
    await withRemovalNotice(() => providers.logoutCodex(providerId, scope), {
      pending: 'ChatGPT Codex wird getrennt …', success: 'ChatGPT Codex getrennt'
    })
    emit('codex-disconnected', providerId, scope)
    close()
  } catch {
    // The central Axios interceptor displays the error.
  } finally {
    codexLoading.value = false
  }
}

function clearPolling() {
  window.clearInterval(pollTimer)
  pollTimer = null
}

function providerPolicy() {
  return {
    trustLevel: form.trust_level,
    pseudonymizationEnabled: form.pseudonymization_enabled,
    websocketEnabled: form.websocket_enabled,
    memoryPolicy: form.memory_policy
  }
}

function close() {
  clearPolling()
  emit('update:modelValue', false)
}

function handleHide() {
  clearPolling()
  emit('update:modelValue', false)
}

watch(() => props.modelValue, (open) => {
  if (open) initialize()
})
watch(providerType, (type, previousType) => {
  if (!props.provider && type !== previousType) {
    clearPolling()
    codexLogin.value = null
    Object.assign(form, defaultForm(type))
  }
})
onUnmounted(clearPolling)
</script>
