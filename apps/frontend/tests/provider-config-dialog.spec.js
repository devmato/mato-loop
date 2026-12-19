// @vitest-environment jsdom
import { createApp, h, nextTick, reactive } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import {
  Quasar, Notify, QAvatar, QBanner, QBtn, QCard, QCardActions, QCardSection,
  QCheckbox, QChip, QDialog, QExpansionItem, QForm, QIcon, QInput, QItem, QItemLabel, QItemSection,
  QSelect, QSeparator, QSpace, QToggle
} from 'quasar'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))
vi.mock('src/boot/axios', () => ({ api: {} }))
vi.mock('src/composables/confirm', () => ({ useConfirm: () => ({ confirm: async () => true }) }))

import ProviderConfigDialog from '../src/features/providers/ProviderConfigDialog.vue'
import ModelConfigDialog from '../src/features/providers/ModelConfigDialog.vue'
import { useProviderStore } from '../src/stores/providers'

let app, root

beforeEach(() => {
  vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
})

afterEach(() => {
  app?.unmount()
  root?.remove()
  vi.restoreAllMocks()
})

async function mountDialog(component = ProviderConfigDialog, extraProps = {}, inventory = {}) {
  const state = reactive({ modelValue: false, ...extraProps })
  const pinia = createPinia()
  const store = useProviderStore(pinia)
  store.$patch(inventory)
  const createProvider = vi.spyOn(store, 'createProvider').mockResolvedValue('azure')
  const updateProvider = vi.spyOn(store, 'updateProvider').mockResolvedValue()
  const createModel = vi.spyOn(store, 'createModel').mockResolvedValue()
  const updateModel = vi.spyOn(store, 'updateModel').mockResolvedValue()
  root = document.createElement('div')
  document.body.append(root)
  app = createApp({ render: () => h(component, state) })
  app.use(pinia).use(Quasar, { plugins: { Notify }, components: {
    QAvatar, QBanner, QBtn, QCard, QCardActions, QCardSection, QCheckbox, QChip,
    QDialog, QExpansionItem, QForm, QIcon, QInput, QItem, QItemLabel, QItemSection,
    QSelect, QSeparator, QSpace, QToggle
  } })
  app.mount(root)
  state.modelValue = true
  await vi.waitFor(() => expect(document.querySelector('.provider-dialog')).not.toBeNull())
  return { store, createProvider, updateProvider, createModel, updateModel }
}

function field(label) {
  return [...document.querySelectorAll('.provider-dialog .q-field')]
    .find((element) => element.querySelector('.q-field__label')?.textContent === label)
}

async function fill(label, value) {
  const input = field(label).querySelector('input')
  input.value = value
  input.dispatchEvent(new Event('input', { bubbles: true }))
  await nextTick()
}

function save(label = 'Provider hinzufügen') {
  const button = [...document.querySelectorAll('.provider-dialog button')]
    .find((element) => element.textContent.includes(label))
  button.click()
}

async function selectOption(fieldLabel, label, { also = [], excluded = [] } = {}) {
  const control = field(fieldLabel)
  control.querySelector('.q-field__native').click()
  const popup = await vi.waitUntil(() => document.getElementById(control.querySelector('[role="combobox"]').getAttribute('aria-controls')))
  const getOption = (text) => [...popup.querySelectorAll('.q-item__label')]
    .find((element) => element.textContent === text)
  const option = await vi.waitUntil(() => getOption(label))
  for (const text of also) expect(getOption(text)).toBeDefined()
  for (const text of excluded) expect(getOption(text)).toBeUndefined()
  option.closest('.q-item').click()
  await nextTick()
}

async function selectProvider(label) {
  await selectOption('Provider', label)
  await vi.waitFor(() => expect(field('Name')).toBeDefined())
}

const adaptive = { id: 'adaptive', name: 'MatoLoop Adaptive', adapterType: 'adaptive', enabled: true }
const direct = { id: 'direct', name: 'Team', adapterType: 'openai-compatible', enabled: true }
const classifier = { id: 'small', name: 'Klein', providerId: direct.id, enabled: true, adaptiveTarget: true, supportsTools: false, reasoningEfforts: ['low'] }
const decision = { ...classifier, id: 'decision', name: 'SystemOne', capabilities: ['decision'], supportsTools: true }

it('creates a personal Adaptive provider with a shared classifier and no transport settings', async () => {
  const { store, createProvider } = await mountDialog()
  store.$patch({ scope: 'personal', availableProviders: [direct], availableModels: [classifier] })
  await selectProvider('MatoLoop Adaptive')
  expect(field('Base URL')).toBeUndefined()
  expect(field('API-Key (optional)')).toBeUndefined()
  await selectOption('Klassifikationsmodell', 'Klein')
  await selectOption('Reasoning-Stufe', 'Niedrig')
  save()
  await vi.waitFor(() => expect(createProvider).toHaveBeenCalledWith('adaptive', {
    name: 'MatoLoop Adaptive', enabled: true, classifier: { model_id: 'small', reasoning_effort: 'low' }
  }))
})

it('drops reasoning when switching from a chat classifier to a decision model', async () => {
  const { store, updateProvider } = await mountDialog(ProviderConfigDialog, {
    provider: { ...adaptive, config: { classifier: { model_id: classifier.id, reasoning_effort: 'low' } } }
  })
  store.$patch({ providers: [direct], models: [classifier, decision] })
  await nextTick()
  await selectOption('Klassifikationsmodell', 'SystemOne')
  expect(field('Reasoning-Stufe')).toBeUndefined()
  save('Änderungen speichern')
  await vi.waitFor(() => expect(updateProvider).toHaveBeenCalledWith(adaptive.id, expect.objectContaining({
    classifier: { model_id: decision.id, reasoning_effort: null }
  })))
})

it('requires direct tool-capable targets and keeps the technical ID and per-tier reasoning on rename', async () => {
  const fast = { model_id: 'chat', reasoning_effort: null }
  const thorough = { model_id: 'chat', reasoning_effort: 'high' }
  const { store, updateModel } = await mountDialog(ModelConfigDialog, {
    provider: adaptive,
    model: { id: 'virtual', modelId: 'stable', name: 'Alt', enabled: true, config: { fast, thorough } }
  })
  store.providers = [direct, adaptive]
  store.models = [
    classifier,
    decision,
    { ...classifier, id: 'chat', name: 'Chat', supportsTools: true, reasoningEfforts: ['high'] },
    { ...classifier, id: 'virtual', name: 'Alt', providerId: adaptive.id, supportsTools: true }
  ]
  expect(field('Modellfähigkeiten')).toBeUndefined()
  await fill('Anzeigename', 'Mein Modell')
  save('Änderungen speichern')
  await vi.waitFor(() => expect(field('Experte').textContent).toContain('Wähle ein verfügbares Chatmodell aus.'))
  expect(updateModel).not.toHaveBeenCalled()
  field('Experte').querySelector('.q-field__native').click()
  const option = await vi.waitUntil(() => [...document.querySelectorAll('.q-item__label')].find(item => item.textContent === 'Chat'))
  expect([...document.querySelectorAll('.q-item__label')].map(item => item.textContent)).toEqual(['Chat', 'Team'])
  option.closest('.q-item').click()
  await nextTick()
  save('Änderungen speichern')
  await vi.waitFor(() => expect(updateModel).toHaveBeenCalledWith('virtual', {
    model_id: 'stable', name: 'Mein Modell', enabled: true, config: { fast, thorough, expert: fast }
  }))
})

const copilot = { id: 'copilot', name: 'GitHub Copilot', adapterType: 'github-copilot' }
const internalProvider = { id: 'internal', name: 'Interner Sprachmodus', adapterType: 'internal-realtime', config: {} }

const internalInventory = {
  scope: 'personal',
  availableProviders: [
    { id: 'lemonade', name: 'Lemonade', adapterType: 'lemonade', enabled: true },
    { id: 'azure', name: 'Azure Speech', adapterType: 'azure-speech', enabled: true, hasCredential: true },
    { id: 'anthropic', name: 'Anthropic', adapterType: 'anthropic', enabled: true, hasCredential: true },
    { id: 'compatible', name: 'Compatible', adapterType: 'openai-compatible', enabled: true }
  ],
  availableModels: [
    { id: 'asr', name: 'Lemonade ASR', providerId: 'lemonade', enabled: true, capabilities: ['audio_transcription'], executableCapabilities: ['audio_transcription'] },
    { id: 'azure-asr', name: 'Azure ASR', providerId: 'azure', enabled: true, capabilities: ['audio_transcription'] },
    { id: 'wrong-asr', name: 'Compatible ASR', providerId: 'compatible', enabled: true, capabilities: ['audio_transcription'] },
    { id: 'broken-asr', name: 'Unavailable ASR', providerId: 'lemonade', enabled: true, capabilities: ['audio_transcription'], executableCapabilities: [] },
    { id: 'chat', name: 'Streaming Chat', providerId: 'compatible', enabled: true, capabilities: ['chat'], supportsStreaming: true, supportsTools: true, adaptiveTarget: true },
    { id: 'no-tools', name: 'Nur Text', providerId: 'compatible', enabled: true, capabilities: ['chat'], supportsStreaming: true, supportsTools: false, adaptiveTarget: true },
    { ...decision, providerId: 'compatible', supportsStreaming: true },
    { id: 'batch', name: 'Batch Chat', providerId: 'compatible', enabled: true, capabilities: ['chat'], supportsStreaming: false, supportsTools: true, adaptiveTarget: true },
    { id: 'messages', name: 'Messages Chat', providerId: 'anthropic', enabled: true, capabilities: ['chat'], supportsStreaming: true, supportsTools: true, adaptiveTarget: true },
    { id: 'virtual', name: 'Virtueller Chat', providerId: 'compatible', enabled: true, capabilities: ['chat'], supportsStreaming: true, supportsTools: true, adaptiveTarget: false },
    { id: 'tts', name: 'Compatible TTS', providerId: 'compatible', enabled: true, capabilities: ['speech_generation'], executableCapabilities: [] },
    { id: 'azure-tts', name: 'Azure TTS', providerId: 'azure', enabled: true, capabilities: ['speech_generation'] },
    { id: 'audio', name: 'Audio Only', providerId: 'compatible', enabled: true, capabilities: ['audio_generation'] }
  ]
}
const internalConfig = { asr_model_id: 'asr', chat_model_id: 'chat', tts_model_id: 'tts', voice: 'alloy' }

it('creates an empty Internal Realtime provider without a URL, key, or model configuration', async () => {
  const { createProvider } = await mountDialog()
  await selectProvider('Realtime')
  await selectOption('Dienst', 'Interner Sprachstack')
  expect(field('Base URL')).toBeUndefined()
  expect(document.querySelector('.provider-dialog input[type="password"]')).toBeNull()
  expect(field('Transkriptionsmodell')).toBeUndefined()
  await fill('Name', internalProvider.name)
  save()
  await vi.waitFor(() => expect(createProvider).toHaveBeenCalledWith('internal-realtime', {
    name: internalProvider.name, trust_level: 'public', pseudonymization_enabled: true, memory_policy: 'inherit'
  }))
})

it('adds a named Internal Realtime model using eligible existing models and no client-generated ID', async () => {
  const { createModel } = await mountDialog(ModelConfigDialog, { provider: internalProvider }, internalInventory)
  expect(field('Modell-ID')).toBeUndefined()
  expect(field('Reasoning-Stufe')).toBeUndefined()
  await fill('Anzeigename', 'Sprachmodell')
  save('Modell hinzufügen')
  await vi.waitFor(() => expect(field('Transkriptionsmodell').textContent).toContain('Wähle ein verfügbares Modell.'))
  expect(createModel).not.toHaveBeenCalled()
  await selectOption('Transkriptionsmodell', 'Lemonade ASR', { also: ['Azure ASR'], excluded: ['Compatible ASR', 'Unavailable ASR'] })
  await selectOption('Chatmodell', 'Streaming Chat', { excluded: ['Nur Text', 'Batch Chat', 'Virtueller Chat', 'Messages Chat', 'SystemOne'] })
  await selectOption('Sprachausgabemodell', 'Compatible TTS', { also: ['Azure TTS'], excluded: ['Audio Only'] })
  await fill('Stimme', ' alloy ')
  save('Modell hinzufügen')
  await vi.waitFor(() => expect(createModel).toHaveBeenCalledWith(internalProvider.id, {
    name: 'Sprachmodell', ...internalConfig
  }))
})

it('offers the discovered speech voices and preselects the provider default', async () => {
  const inventory = structuredClone(internalInventory)
  inventory.availableModels.find(model => model.id === 'tts').discoveryMetadata = {
    speech_voices: ['anna', 'jane'], default_speech_voice: 'jane'
  }
  await mountDialog(ModelConfigDialog, { provider: internalProvider }, inventory)
  await selectOption('Sprachausgabemodell', 'Compatible TTS')
  await vi.waitFor(() => expect(field('Stimme').textContent).toContain('jane'))
  await selectOption('Stimme', 'anna')
  expect(field('Stimme').textContent).toContain('anna')
})

it('edits the voice of an existing Internal Realtime model without losing its referenced models', async () => {
  const { updateModel } = await mountDialog(ModelConfigDialog, {
    provider: internalProvider,
    model: {
      id: 'virtual', modelId: 'server-generated-id', name: 'Sprachmodell', enabled: false,
      config: { asrModelId: 'asr', chatModelId: 'chat', ttsModelId: 'tts', voice: 'alloy' }
    }
  }, internalInventory)
  await fill('Stimme', 'nova')
  save('Änderungen speichern')
  await vi.waitFor(() => expect(updateModel).toHaveBeenCalledWith('virtual', {
    name: 'Sprachmodell', ...internalConfig, voice: 'nova'
  }))
})

it.each([false, true])('requires a PAT for an unconfigured GitHub Copilot provider (editing=%s)', async (editing) => {
  const { createProvider, updateProvider } = await mountDialog(ProviderConfigDialog, {
    provider: editing ? { ...copilot, hasCredential: false, pseudonymizationEnabled: true } : null
  })
  if (!editing) await selectProvider('GitHub Copilot')
  expect(field('Base URL')).toBeUndefined()
  expect(field('API-Protokoll')).toBeUndefined()
  expect(document.querySelector('.provider-dialog').textContent).toContain('Copilot Requests')
  const label = editing ? 'Änderungen speichern' : 'Provider hinzufügen'
  const action = editing ? updateProvider : createProvider
  save(label)
  await vi.waitFor(() => expect(field('GitHub-Token (PAT)').textContent).toContain('Pflichtfeld'))
  expect(action).not.toHaveBeenCalled()
  await fill('GitHub-Token (PAT)', ' mock-token ')
  save(label)
  await vi.waitFor(() => expect(action).toHaveBeenCalledWith(editing ? 'copilot' : 'github-copilot', {
    name: 'GitHub Copilot', api_key: 'mock-token', remove_api_key: false,
    trust_level: 'public', pseudonymization_enabled: true, memory_policy: 'inherit', websocket_enabled: true
  }))
})

it.each([false, true])('retains or explicitly removes a saved GitHub token (remove=%s)', async (removeKey) => {
  const { updateProvider } = await mountDialog(ProviderConfigDialog, { provider: {
    ...copilot, hasCredential: true, trustLevel: 'private', memoryPolicy: 'deny'
  } })
  const websocketToggle = [...document.querySelectorAll('.provider-dialog .q-toggle')]
    .find((element) => element.textContent === 'WebSocket verwenden')
  websocketToggle.click()
  await nextTick()
  expect(field('Neuer GitHub-Token (optional)').querySelector('input').value).toBe('')
  if (removeKey) {
    await fill('Neuer GitHub-Token (optional)', 'mock-replacement')
    document.querySelector('.provider-dialog .q-checkbox').click()
    await nextTick()
  }
  save('Änderungen speichern')
  await vi.waitFor(() => expect(updateProvider).toHaveBeenCalledWith('copilot', {
    name: 'GitHub Copilot', api_key: null, remove_api_key: removeKey,
    trust_level: 'private', pseudonymization_enabled: false, memory_policy: 'deny', websocket_enabled: false
  }))
})

it('creates the Kimi subscription preset through the existing OpenAI-compatible endpoint', async () => {
  const { createProvider } = await mountDialog()
  await selectProvider('Kimi Code (Abonnement)')
  await fill('API-Key (optional)', 'kimi-test-key')
  save()
  await vi.waitFor(() => expect(createProvider).toHaveBeenCalledWith('openai-compatible', {
    name: 'Kimi Code', base_url: 'https://api.kimi.ai/coding/v1', api_type: 'responses',
    api_key: 'kimi-test-key', remove_api_key: false, trust_level: 'public',
    pseudonymization_enabled: true, memory_policy: 'inherit'
  }))
})

it('recognizes a saved Kimi connection without replacing its protocol, name, or credential', async () => {
  const { updateProvider } = await mountDialog(ProviderConfigDialog, { provider: {
    id: 'kimi', name: 'Mein Kimi', adapterType: 'openai-compatible', hasCredential: true,
    trustLevel: 'public', pseudonymizationEnabled: true,
    config: { baseUrl: 'https://api.kimi.com/coding/v1', apiType: 'chat_completions' }
  } })
  expect(field('Provider').textContent).toContain('Kimi Code (Abonnement)')
  save('Änderungen speichern')
  await vi.waitFor(() => expect(updateProvider).toHaveBeenCalledWith('kimi', {
    name: 'Mein Kimi', base_url: 'https://api.kimi.com/coding/v1', api_type: 'chat_completions',
    api_key: null, remove_api_key: false, trust_level: 'public',
    pseudonymization_enabled: true, memory_policy: 'inherit'
  }))
})

it('saves the image response format opt-out for an OpenAI-compatible provider', async () => {
  const { updateProvider } = await mountDialog(ProviderConfigDialog, { provider: {
    id: 'images', name: 'Bilder', adapterType: 'openai-compatible',
    config: { baseUrl: 'https://images.example/mai/v1' }
  } })
  document.querySelector('.provider-dialog .q-checkbox').click()
  save('Änderungen speichern')
  await vi.waitFor(() => expect(updateProvider).toHaveBeenCalledWith('images', expect.objectContaining({
    send_image_response_format: false
  })))
})

it.each([
  ['Azure', 'azure-openai-realtime', 'https://my-resource.openai.azure.com'],
  ['OpenAI-kompatibel', 'openai-realtime', 'https://voice.example.com/custom/v1']
])('creates %s through the shared Realtime provider form', async (service, adapterType, endpoint) => {
  const { createProvider } = await mountDialog()
  await selectProvider('Realtime')
  field('Dienst').querySelector('.q-field__native').click()
  const option = await vi.waitUntil(() => [...document.querySelectorAll('.q-item__label')]
    .find((element) => element.textContent === service))
  option.closest('.q-item').click()
  await nextTick()
  await fill('Name', 'Meine Sprachverbindung')
  await fill('Base URL', endpoint)
  await fill('API-Key (optional)', 'test-key')
  save()
  await vi.waitFor(() => expect(createProvider).toHaveBeenCalledWith(adapterType, {
    name: 'Meine Sprachverbindung', base_url: endpoint, api_key: 'test-key',
    remove_api_key: false, trust_level: 'public', pseudonymization_enabled: true,
    memory_policy: 'inherit'
  }))
})

it.each([
  ['Azure', 'azure-openai-realtime', 'https://my-resource.openai.azure.com/openai/v1'],
  ['OpenAI-kompatibel', 'openai-realtime', 'https://voice.example.com/custom/v1']
])('preserves a saved %s connection in the shared Realtime form', async (service, adapterType, endpoint) => {
  const { updateProvider } = await mountDialog(ProviderConfigDialog, { provider: {
    id: 'voice', name: 'Meine Sprachverbindung', adapterType, hasCredential: true,
    trustLevel: 'private', pseudonymizationEnabled: false, memoryPolicy: 'deny',
    config: { baseUrl: endpoint }
  } })
  expect(field('Provider').textContent).toContain('Realtime')
  expect(field('Dienst').textContent).toContain(service)
  expect(field('Dienst').classList.contains('q-field--disabled')).toBe(true)
  save('Änderungen speichern')
  await vi.waitFor(() => expect(updateProvider).toHaveBeenCalledWith('voice', {
    name: 'Meine Sprachverbindung', base_url: endpoint, api_key: null,
    remove_api_key: false, trust_level: 'private', pseudonymization_enabled: false,
    memory_policy: 'deny'
  }))
})

it.each([
  'https://my-speech.cognitiveservices.azure.com',
  'https://westeurope.api.cognitive.microsoft.com'
])('creates Azure Speech with its HTTPS resource endpoint %s and public defaults', async (endpoint) => {
  const { createProvider } = await mountDialog()
  await selectProvider('Azure Speech')
  expect(field('API-Protokoll')).toBeUndefined()
  expect(document.querySelector('.provider-dialog').textContent).toContain('Das Originalaudio wird ohne Pseudonymisierung an Azure gesendet')
  expect(document.querySelector('.provider-dialog').textContent).toContain('Keine Live-Transkription')
  await fill('Name', 'Azure Speech')
  await fill('Azure-Speech-Endpunkt', endpoint)
  await fill('Azure-Speech-API-Key', 'test-key')
  save()
  await vi.waitFor(() => expect(createProvider).toHaveBeenCalledWith('azure-speech', {
    name: 'Azure Speech', base_url: endpoint, api_key: 'test-key', remove_api_key: false,
    trust_level: 'public', pseudonymization_enabled: true, memory_policy: 'inherit'
  }))
})

it('requires a new key and rejects non-HTTPS or non-origin Azure endpoints', async () => {
  const { createProvider } = await mountDialog()
  await selectProvider('Azure Speech')
  await fill('Name', 'Azure Speech')
  await fill('Azure-Speech-Endpunkt', 'https://my-speech.cognitiveservices.azure.com')
  save()
  await vi.waitFor(() => expect(field('Azure-Speech-API-Key').textContent).toContain('Pflichtfeld'))
  expect(createProvider).not.toHaveBeenCalled()
  await fill('Azure-Speech-API-Key', 'test-key')
  for (const endpoint of [
    'http://my-speech.cognitiveservices.azure.com',
    'https://my-speech.cognitiveservices.azure.com/speechtotext/transcriptions:transcribe',
    'https://my-speech.cognitiveservices.azure.com?api-version=2025-10-15',
    'https://my-speech.cognitiveservices.azure.com#fragment',
    'https://user:password@my-speech.cognitiveservices.azure.com'
  ]) {
    await fill('Azure-Speech-Endpunkt', endpoint)
    save()
    await vi.waitFor(() => expect(field('Azure-Speech-Endpunkt').textContent)
      .toContain('Bitte gib einen HTTPS-Endpunkt'))
    expect(createProvider).not.toHaveBeenCalled()
  }
})

it.each([false, true])('retains or explicitly removes a saved Azure credential (remove=%s)', async (removeKey) => {
  const { updateProvider } = await mountDialog(ProviderConfigDialog, { provider: {
    id: 'azure', name: 'Azure Speech', adapterType: 'azure-speech', hasCredential: true,
    trustLevel: 'public', pseudonymizationEnabled: true, memoryPolicy: 'inherit',
    config: { base_url: 'https://westeurope.api.cognitive.microsoft.com' }
  } })
  expect(field('Azure-Speech-Endpunkt').querySelector('input').value)
    .toBe('https://westeurope.api.cognitive.microsoft.com')
  expect(field('API-Protokoll')).toBeUndefined()
  expect(field('Neuer API-Key (optional)').textContent).toContain('Leer lassen')
  if (removeKey) {
    await fill('Neuer API-Key (optional)', 'replacement-key')
    document.querySelector('.provider-dialog .q-checkbox').click()
    await nextTick()
    expect(document.querySelector('.provider-dialog').textContent).toContain('Ohne API-Key sind weder Transkription noch Spracherzeugung möglich.')
  }
  save('Änderungen speichern')
  await vi.waitFor(() => expect(updateProvider).toHaveBeenCalledWith('azure', {
    name: 'Azure Speech', base_url: 'https://westeurope.api.cognitive.microsoft.com',
    api_key: null, remove_api_key: removeKey, trust_level: 'public',
    pseudonymization_enabled: true, memory_policy: 'inherit'
  }))
})

it('replaces chat with the exclusive decision capability on an OpenAI-compatible model', async () => {
  const { updateModel } = await mountDialog(ModelConfigDialog, {
    provider: direct,
    model: {
      id: 'manual', modelId: 'system-one', enabled: true, capabilities: ['chat'], reasoningEffort: 'low',
      trustLevel: 'private', pseudonymizationEnabled: false
    }
  })
  await selectOption('Modellfähigkeiten', 'Entscheidungsmodell')
  document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', keyCode: 27, bubbles: true }))
  await nextTick()
  expect(document.querySelector('.model-runtime-expansion')).toBeNull()
  expect(field('Vertrauenslevel').textContent).toContain('Privat')
  expect(field('Schutz von Kennungen und Secrets').textContent).toContain('Inaktiv')
  await selectOption('Vertrauenslevel', 'Öffentlich')
  expect(field('Schutz von Kennungen und Secrets').textContent).toContain('Aktiv')
  await selectOption('Schutz von Kennungen und Secrets', 'Provider übernehmen')
  save('Änderungen speichern')
  await vi.waitFor(() => expect(updateModel).toHaveBeenCalledWith('manual', expect.objectContaining({
    capabilities: ['decision'], supports_tools: false, reasoning_effort: null,
    trust_level: 'public', pseudonymization_enabled: null
  })))
})

it('saves manually selected capabilities for a discovered OpenAI-compatible Azure model', async () => {
  const { updateModel } = await mountDialog(ModelConfigDialog, {
    provider: { id: 'azure', name: 'Azure OpenAI', adapterType: 'openai-compatible' },
    model: {
      id: 'chat', modelId: 'azure-chat', origin: 'discovered', enabled: true,
      capabilities: []
    }
  })
  field('Modellfähigkeiten').querySelector('.q-field__native').click()
  const option = await vi.waitUntil(() => [...document.querySelectorAll('.q-item__label')]
    .find((element) => element.textContent === 'Chat'))
  option.closest('.q-item').click()
  document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', keyCode: 27, bubbles: true }))
  await nextTick()
  save('Änderungen speichern')
  await vi.waitFor(() => expect(updateModel).toHaveBeenCalledWith(
    'chat', expect.objectContaining({ capabilities: ['chat'] })
  ))
})

it('keeps the discovered Azure model transcription-only when editing its display name', async () => {
  const { updateModel } = await mountDialog(ModelConfigDialog, {
    provider: { id: 'azure', name: 'Azure Speech', adapterType: 'azure-speech' },
    model: {
      id: 'transcription', modelId: 'azure-speech-fast-transcription',
      name: 'Fast Transcription', origin: 'discovered', enabled: true,
      capabilities: ['audio_transcription'], inputModalities: ['audio'],
      supportsTools: false, supportsParallelToolCalls: false, supportsStreaming: false
    }
  })
  expect(field('Modell-ID').querySelector('input').readOnly).toBe(true)
  expect(field('Modellfähigkeiten').classList.contains('q-field--readonly')).toBe(true)
  expect(document.querySelector('.provider-dialog').textContent).toContain('verbindlich vor')
  expect(document.querySelector('.provider-dialog').textContent).toContain('Die LLM-Laufzeitfelder gelten nur für Chatmodelle.')
  await fill('Anzeigename (optional)', 'Meine Transkription')
  save('Änderungen speichern')
  await vi.waitFor(() => expect(updateModel).toHaveBeenCalled())
  expect(updateModel.mock.calls[0][1]).toMatchObject({
    name: 'Meine Transkription', supports_tools: false,
    supports_parallel_tool_calls: false, supports_streaming: false
  })
  expect(updateModel.mock.calls[0][1]).not.toHaveProperty('capabilities')
})
