// @vitest-environment jsdom
import { IDBFactory } from 'fake-indexeddb'
import { createApp, defineComponent, h, nextTick, ref, shallowRef } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({ notify: vi.fn(), copyToClipboard: vi.fn(), api: { post: vi.fn(), get: vi.fn(), patch: vi.fn(), delete: vi.fn() }, recorder: null, mobile: false, ipad: false, touch: false }))
vi.mock('src/boot/axios', () => ({ api: mocks.api }))
vi.mock('quasar', () => ({ Dialog: { create: mocks.notify }, Screen: { lt: { get md() { return mocks.mobile } } }, copyToClipboard: mocks.copyToClipboard, useQuasar: () => ({ notify: mocks.notify, platform: { is: { mobile: mocks.mobile, get ipad() { return mocks.ipad } }, has: { get touch() { return mocks.touch } } }, screen: { gt: { xs: !mocks.mobile, sm: !mocks.mobile }, lt: { sm: mocks.mobile } } }) }))
vi.mock('src/composables/confirm', () => ({ useConfirm: () => ({ confirm: async () => true }) }))
vi.mock('src/features/chat/audio-recorder', () => ({
  useAudioRecorder: (options) => { mocks.onAutoStopped = options.onAutoStopped; return mocks.recorder },
  recorderErrorMessage: () => 'Aufnahme fehlgeschlagen'
}))
vi.mock('src/features/chat/components/SessionSettingsFields.vue', () => ({ default: {
  props: ['disabled'],
  emits: ['update', 'agent-popup-hide'],
  render() {
    return h('div', [this.$slots.before?.(), h('button', {
      type: 'button',
      onClick: () => {
        this.$emit('update', { agent_profile_id: 'agent-b' })
        this.$emit('agent-popup-hide')
      }
    }, 'Agent wechseln')])
  }
} }))
vi.mock('src/features/approvals/ApprovalCard.vue', () => ({ default: { render: () => null } }))
vi.mock('src/features/chat/components/AgentActivityPanel.vue', () => ({ default: {
  inheritAttrs: false,
  props: ['subagents'],
  render() {
    return h('div', {
      'data-subagents': this.subagents?.map((child) => child.id).join(',')
    }, this.$slots.default?.())
  }
} }))
vi.mock('src/shared/ui/AppLogo.vue', () => ({ default: { render: () => null } }))
vi.mock('src/features/home/HomeContent.vue', () => ({ default: { render: () => h('section', { class: 'home-stub' }, 'Übersicht') } }))
vi.mock('src/features/chat/components/ComputerChoiceStrip.vue', () => ({ default: { render: () => null } }))
vi.mock('src/app/control-center/ControlCenterPanel.vue', () => ({ default: { render: () => null } }))
vi.mock('src/features/chat/components/MessageContent.vue', () => ({ default: {
  props: ['content'], render() { return h('div', this.content) }
} }))
vi.mock('src/features/chat/components/ChatFiles.vue', () => ({ default: { render: () => null } }))
vi.mock('src/features/questions/QuestionDock.vue', () => ({ default: { render: () => null } }))
vi.mock('src/features/subagents/SubagentInspector.vue', () => ({ default: { render: () => null } }))

import { useVoiceStore } from '../src/features/voice/store'
import { voiceShortcut } from '../src/mobile/client'
import ChatComposer from '../src/features/chat/components/ChatComposer.vue'
import { quotedMessage } from '../src/features/chat/quote-drafts'
import { fileCommentComposerKey, fileCommentScope, renameFileComments, writeFileComment } from '../src/features/files/file-comments'
import ChatPage from '../src/features/chat/ChatPage.vue'
import { useChatStore } from '../src/features/chat/store'
import { useSessionTabsStore } from '../src/features/chat/session-tabs-store'
import { useUserPreferencesStore } from '../src/features/settings/user-preferences-store'
import { useAgentProfileStore } from '../src/stores/agent-profiles'
import { useProviderStore } from '../src/stores/providers'
import { useToolSettingsStore } from '../src/stores/tool-settings'
import { useInstanceLimitsStore } from '../src/stores/instance-limits'
import { useQuestionStore } from '../src/stores/questions'
import { useControlCenterStore } from '../src/stores/control-center'
import { useExecutionAgentStore } from '../src/features/computers/store'

let app, root, chat, session, stopResolve, showPage, router, sentMessages, stoppedCount, composer, commentBridge
const file = (name = 'aufnahme.wav') => new File(['wav'], name, { type: 'audio/wav' })

async function click(label) {
  const button = [...root.querySelectorAll('button')].find((item) => (
    item.getAttribute('aria-label') === label || item.textContent === label
  ))
  expect(button, label).toBeTruthy()
  button.click()
  await nextTick()
}

beforeEach(async () => {
  mocks.mobile = false
  mocks.ipad = false
  mocks.touch = false
  mocks.scrollTarget = null
  setActivePinia(createPinia())
  chat = useChatStore()
  sentMessages = []
  stoppedCount = 0
  chat.draftOwnerUserId = 'owner'
  chat.current = { id: 'session-1' }
  session = ref(chat.current)
  composer = ref(null)
  const providers = useProviderStore()
  providers.audioTranscriptionModelId = 'audio'
  providers.lastLoadComplete = true
  providers.providers = [{ id: 'realtime-provider', enabled: true, adapterType: 'openai-realtime', hasCredential: true }]
  providers.models = [{ id: 'realtime', providerId: 'realtime-provider', enabled: true, capabilities: ['realtime_audio'], executableCapabilities: ['realtime_audio'] }]
  providers.providers.push({ id: 'local', enabled: true, adapterType: 'openai-compatible' })
  providers.models.push({ id: 'chat', providerId: 'local', enabled: true, supportsTools: true, capabilities: ['chat'] })
  providers.modelDefaults.defaultModelId = 'chat'
  const capabilityOptions = providers.capabilityOptions
  vi.spyOn(providers, 'capabilityOptions', 'get').mockReturnValue((capability) => (
    capability === 'realtime_audio' ? capabilityOptions(capability) : [{ value: 'audio' }]
  ))
  useToolSettingsStore().loaded = true
  mocks.recorder = {
    starting: ref(false), recording: ref(false), finalizing: ref(false),
    durationMs: ref(1000), limitReached: ref(false),
    startRecording: vi.fn(async () => { mocks.recorder.recording.value = true }),
    stopRecording: vi.fn(() => {
      mocks.recorder.recording.value = false
      mocks.recorder.finalizing.value = true
      return new Promise((resolve) => {
        stopResolve = (value) => { mocks.recorder.finalizing.value = false; resolve(value) }
      })
    }),
    cancelRecording: vi.fn(async () => {
      mocks.recorder.recording.value = false
      mocks.recorder.starting.value = false
    })
  }
  vi.stubGlobal('URL', { createObjectURL: vi.fn(() => 'blob:audio'), revokeObjectURL: vi.fn() })
  root = document.createElement('div')
  document.body.append(root)
  showPage = ref(false)
  router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', name: 'chat', component: ChatPage }] })
  await router.push('/?session=session-1')
  app = createApp({
    render: () => showPage.value ? h(ChatPage) : h(ChatComposer, {
      ref: composer,
      session: session.value,
      draft: chat.activeDraft,
      running: chat.running,
      queueMode: chat.messageQueueActive,
      attachments: chat.activeAttachmentDraft,
      onUpdate: (patch) => chat.updateActive(patch),
      'onUpdate:draft': (value) => chat.setDraft(value),
      onSend: (content, options) => sentMessages.push({ content, options }),
      onStop: () => { stoppedCount += 1 },
      'onAdd-attachments': (files, done, options) => {
        const result = chat.addAttachmentFiles(files, options)
        done?.(result)
      },
      'onRemove-attachment': (id) => chat.removeAttachmentFile(id)
    })
  })
  app.use(router)
  commentBridge = shallowRef(null)
  app.provide(fileCommentComposerKey, commentBridge)
  app.config.globalProperties.$q = { screen: { lt: { get sm() { return mocks.mobile } }, gt: { get xs() { return !mocks.mobile } } } }
  app.component('QBtn', defineComponent({
    props: ['label', 'icon', 'disable', 'loading'],
    setup: (props, { slots }) => () => h('button', {
      'data-icon': props.icon,
      disabled: props.disable || props.loading
    }, props.label || (['arrow_drop_down', 'account_tree'].includes(props.icon) ? slots.default?.() : null))
  }))
  app.component('QItem', defineComponent({
    emits: ['click'],
    setup: (_, { emit, slots }) => () => h('button', { onClick: () => emit('click') }, slots.default?.())
  }))
  for (const name of ['QList', 'QItemSection', 'QItemLabel', 'QLinearProgress']) {
    app.component(name, { render() { return h('div', this.$slots.default?.()) } })
  }
  app.component('QMenu', defineComponent({
    methods: { updatePosition() {} },
    emits: ['hide'],
    setup: (_, { emit, slots }) => () => h('div', { onClick: () => emit('hide') }, slots.default?.())
  }))
  app.component('QInput', {
    props: ['disable', 'modelValue'],
    emits: ['update:modelValue'],
    methods: { focus() { this.$el.focus() } },
    render() { return h('textarea', { disabled: this.disable, value: this.modelValue, onInput: event => this.$emit('update:modelValue', event.target.value) }) }
  })
  app.component('QSelect', {
    props: ['modelValue', 'options', 'disable'], emits: ['update:modelValue'],
    render() { return h('select', { value: this.modelValue ?? '', disabled: this.disable, onChange: event => this.$emit('update:modelValue', event.target.value || null) }, this.options.map(option => h('option', { value: option.value ?? '' }, option.label))) }
  })
  for (const name of ['QCard', 'QCardActions', 'QForm', 'QIcon', 'QSpace', 'QTooltip', 'QSpinner', 'QChip', 'QPopupProxy', 'QToolbar', 'QToolbarTitle', 'QSeparator', 'QCardSection']) {
    app.component(name, { methods: { focus() {} }, render() { return h('div', this.$slots.default?.()) } })
  }
  app.component('QBanner', { render() { return h('div', [this.$slots.default?.(), this.$slots.action?.()]) } })
  app.directive('close-popup', {})
  app.component('QPage', { render() { return h('div', this.$slots.default?.()) } })
  app.component('QScrollArea', { methods: { getScrollTarget() { return mocks.scrollTarget } }, render() { return h('div', this.$slots.default?.()) } })
  const { QInfiniteScroll } = await import('quasar/dist/quasar.client.js')
  app.component('QInfiniteScroll', QInfiniteScroll)
  app.component('QSkeleton', { render: () => null })
  app.component('QResizeObserver', { render: () => null })
  app.component('QDialog', { render: () => null })
  app.mount(root)
})

afterEach(() => {
  app?.unmount()
  chat.cancelQueueDrain()
  chat.clearAllAttachmentDrafts()
  root?.remove()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

it('submits a fully typed bare command directly but only completes an unfinished command', async () => {
  mocks.api.post.mockResolvedValueOnce({ data: { items: [{ name: 'plan', source: 'workflow', description: 'Vorhaben planen' }] } })
  chat.setDraft('/pla')
  await vi.waitFor(() => expect(root.querySelector('[role="option"]')?.textContent).toContain('/plan'))

  const enter = () => root.querySelector('textarea[role="combobox"]').dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
  enter()
  expect(sentMessages).toHaveLength(0)
  expect(chat.activeDraft).toBe('/plan ')

  chat.setDraft('/plan')
  await vi.waitFor(() => expect(root.querySelector('[role="option"]')).not.toBeNull())
  enter()
  expect(sentMessages.map(message => message.content)).toEqual(['/plan'])
})

describe('voice attachment composer', () => {
  it('only starts a fresh voice shortcut once, after verifying the target chat and owner', async () => {
    const request = { session: 'session-1', owner: 'owner', expires: Date.now() + 15000 }
    const start = vi.spyOn(useVoiceStore(), 'start').mockResolvedValue()
    chat.outboxLoaded = true
    voiceShortcut.value = { ...request, owner: 'other' }
    await nextTick()
    voiceShortcut.value = { ...request, expires: Date.now() - 1 }
    await nextTick()
    chat.sessionVerifying = true
    voiceShortcut.value = request
    await nextTick()
    expect(start).not.toHaveBeenCalled()
    chat.sessionVerifying = false
    await nextTick()
    expect(start).toHaveBeenCalledTimes(1)
    expect(voiceShortcut.value).toBeNull()
  })

  it('keeps a private draft unsent until a public fallback is explicitly selected', async () => {
    session.value.modelId = 'removed'
    session.value.trustLevel = 'private'
    chat.setDraft('Continue')
    await nextTick()
    await click('Nachricht senden')
    expect(sentMessages).toHaveLength(0)
    session.value.modelId = 'chat'
    await nextTick()
    await click('Nachricht senden')
    expect(sentMessages.map(({ content }) => content)).toEqual(['Continue'])
  })

  it('replaces the send action with the headset only while voice is available and the composer is empty', async () => {
    const icons = []
    const providers = useProviderStore()
    chat.current = null
    for (const update of [
      () => { providers.loading = true },
      () => { providers.loading = false; providers.models[0].enabled = false },
      () => { providers.models[0].enabled = true; providers.modelDefaults.realtimeModelId = 'missing' },
      () => { providers.modelDefaults.realtimeModelId = 'realtime' },
      () => { providers.modelDefaults.realtimeModelId = null },
      () => chat.setDraft('Hallo'),
      () => chat.setDraft('  '),
      () => chat.addAttachmentFiles([file()]),
      () => { chat.clearAllAttachmentDrafts(); chat.setDraft(quotedMessage([{ type: 'quote', text: 'Antwort' }])) },
      () => { chat.setDraft(''); mocks.recorder.recording.value = true }
    ]) {
      update()
      await nextTick()
      icons.push([...root.querySelectorAll('button[data-icon="headset_mic"], button[data-icon="arrow_upward"]')]
        .map(button => button.dataset.icon))
    }
    expect(icons).toEqual([['arrow_upward'], ['arrow_upward'], ['arrow_upward'], ['headset_mic'], ['headset_mic'], ['arrow_upward'], ['headset_mic'], ['arrow_upward'], ['arrow_upward'], ['arrow_upward']])
  })

  it('focuses the message input when pressing the card padding', () => {
    const event = new MouseEvent('pointerdown', { bubbles: true, cancelable: true })
    Object.defineProperty(event, 'pointerType', { value: 'mouse' })
    root.querySelector('.chat-composer__card').dispatchEvent(event)
    expect(document.activeElement).toBe(root.querySelector('.chat-composer__input'))
  })

  it('leaves the composer unfocused when the page requests automatic focus on a touch device', () => {
    mocks.touch = true
    composer.value.focus({ automatic: true })
    expect(document.activeElement).not.toBe(root.querySelector('.chat-composer__input'))
  })

  it('shows the message hint only in an entirely empty composer', async () => {
    const initial = root.querySelector('.chat-composer__input').getAttribute('placeholder')
    await composer.value.insertQuote({ text: 'Selected answer', comment: '' })
    expect([initial, [...root.querySelectorAll('.chat-composer__input')].map(field => field.getAttribute('placeholder'))])
      .toEqual(['Eine Nachricht an MatoLoop senden', [null]])
  })

  it('removes a quote without changing the remaining quote or the message being sent', async () => {
    const remaining = { type: 'quote', text: 'Keep this', comment: 'My comment' }
    chat.setDraft(quotedMessage([{ type: 'quote', text: 'Remove this', comment: '' }, remaining, { type: 'text', text: 'My message' }]))
    await nextTick()
    await click('Zitat entfernen')
    const input = root.querySelector('.chat-composer__input')
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    expect([input.value, sentMessages])
      .toEqual(['My message', [{ content: quotedMessage([{ type: 'text', text: 'My message' }, remaining]), options: { interrupt: false } }]])
  })

  it('merges older draft text into one input and shows quotes in insertion order before attachments', async () => {
    const existing = { type: 'quote', text: 'Existing answer', comment: 'Keep this comment' }
    chat.setDraft(quotedMessage([{ type: 'text', text: 'Before' }, existing, { type: 'text', text: 'After' }]))
    chat.addAttachmentFiles([new File(['notes'], 'notes.txt', { type: 'text/plain' })])
    await nextTick()
    const input = root.querySelector('.chat-composer__input')
    await composer.value.insertQuote({ text: 'Selected answer', comment: 'Why?' })
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    const previews = [...root.querySelectorAll('.composer-attachments .composer-quote span.ellipsis, .composer-attachments strong')].map(element => element.textContent)
    expect([root.querySelectorAll('.chat-composer__input').length, input.value, previews, sentMessages[0]?.content])
      .toEqual([1, 'Before\n\nAfter', ['Existing answer', 'Selected answer', 'notes.txt'], quotedMessage([{ type: 'text', text: 'Before\n\nAfter' }, existing, { type: 'quote', text: 'Selected answer', comment: 'Why?' }])])
  })

  it('can reattach a saved file comment and sends its snapshot only on submit', async () => {
    const quote = { type: 'quote', text: 'const value = 1', comment: 'Bitte prüfen',
      file: { path: '/src/note.js', firstLine: 3, lastLine: 3, commentId: '00000000-0000-4000-8000-000000000001' } }
    await composer.value.insertQuote(quote, { focus: false })
    await nextTick()
    expect(root.querySelector('.composer-quote__source').textContent).toBe('note.js:3')
    await click('Zitat entfernen')
    await composer.value.insertQuote(quote, { focus: false })
    await nextTick()
    await composer.value.insertQuote(quote, { focus: false })
    expect(sentMessages).toEqual([])
    root.querySelector('.chat-composer__input').dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    expect(sentMessages).toEqual([{ content: quotedMessage([quote]), options: { interrupt: false } }])
  })

  it('adds a file comment only to its active chat and opens its stored file target from the card', async () => {
    chat.outboxLoaded = true
    mocks.api.get.mockImplementation(async url => ({ data: url === '/sessions/session-1'
      ? { id: 'session-1', messages: [] } : { items: [] } }))
    const target = { scope: 'session', path: 'note.txt', name: 'note.txt', rootIdentity: 'root' }
    const stored = writeFileComment(fileCommentScope('owner', target), { body: 'Bitte prüfen.' })
    const quote = { text: 'Selected text', comment: stored.body,
      file: { path: target.path, firstLine: 1, lastLine: 1, commentId: stored.id } }
    const open = vi.spyOn(useControlCenterStore(), 'openFile').mockResolvedValue('file-tab')
    try {
      showPage.value = true
      await vi.waitFor(() => expect(commentBridge.value?.available.value).toBe(true))
      expect(await commentBridge.value.attach(quote, 'session-2', 'owner')).toBe(false)
      expect(await commentBridge.value.attach(quote, 'session-1', 'owner')).toBe(true)
      renameFileComments('owner', target, 'renamed.txt')
      await click('note.txt:1')
      expect(open).toHaveBeenCalledWith({ ...target, path: 'renamed.txt', name: 'renamed.txt' })
    } finally {
      open.mockRestore()
      localStorage.clear()
    }
  })

  it('copies only the complete assistant answer, including Markdown', async () => {
    mocks.api.get.mockResolvedValue({ data: { items: [] } })
    await router.push('/?project=draft')
    showPage.value = true
    await vi.waitFor(() => expect(root.querySelector('.home-stub')).not.toBeNull())
    const content = '**Answer**\n\n```js\nconst value = 1\n```'
    chat.current = { id: 'session-1', messages: [{ id: 'answer', role: 'assistant', content }] }
    await nextTick()
    await click('Antwort kopieren')
    expect(mocks.copyToClipboard).toHaveBeenCalledWith(content)
  })

  it('moves pending requests outside the inert chat during voice and restores them on return', async () => {
    mocks.api.get.mockImplementation(async url => ({ data: url === '/sessions/session-1'
      ? { id: 'session-1', messages: [] } : { items: [] } }))
    showPage.value = true
    await vi.waitFor(() => expect(root.querySelector('.chat-transcript')).not.toBeNull())
    useQuestionStore().add({ id: 'question-1', sessionId: 'session-1', questions: [] })
    await nextTick()
    const dock = root.querySelector('[aria-label="Offene Anfragen"]')
    const voice = useVoiceStore()
    voice.$patch({ sessionId: 'session-1', phase: 'listening' })
    await nextTick()
    expect(root.querySelector('.chat-composer').closest('[inert]')).not.toBeNull()
    expect(dock.closest('.chat-voice')).not.toBeNull()
    voice.disposeLocal()
    await nextTick()
    expect(dock.closest('.chat-transcript')).not.toBeNull()
  })

  it.each(['', 'Entwurf'])('starts voice from Home only if the fresh personal chat is ready (draft=%s)', async draft => {
    const start = vi.spyOn(useVoiceStore(), 'start').mockResolvedValue()
    chat.personalChatSessionId = 'outdated'
    chat.outboxLoaded = true
    chat.setDraft(draft, { sessionId: 'personal' })
    mocks.api.get.mockImplementation(async url => ({ data: url === '/sessions/personal'
      ? { id: 'personal', messages: [] } : { items: [] } }))
    await router.push('/')
    showPage.value = true
    await nextTick()
    mocks.api.post.mockResolvedValueOnce({ data: { sessionId: 'personal' } })
    await click('Sprachmodus starten')
    await vi.waitFor(() => expect(chat.current?.id).toBe('personal'))
    expect(start.mock.calls.map(([id]) => id)).toEqual(draft ? [] : ['personal'])
  })

  it('switches the live voice session in both directions without echoing a server navigation', async () => {
    mocks.api.get.mockImplementation(async url => ({ data: /^\/sessions\/session-\d$/.test(url)
      ? { id: url.split('/').at(-1), projectId: url.endsWith('session-3') ? 'project-3' : null,
          messages: [] } : { items: [] } }))
    showPage.value = true
    await vi.waitFor(() => expect(chat.current?.id).toBe('session-1'))
    const voice = useVoiceStore()
    voice.$patch({ sessionId: 'session-1', connectionId: 'live', phase: 'listening' })
    const send = vi.spyOn(voice, 'sendControl').mockResolvedValue()
    await router.push('/?session=session-2')
    await nextTick()
    voice.receiveControl({ type: 'session.changed', sessionId: 'session-2' })
    await nextTick()
    voice.receiveControl({ type: 'session.changed', sessionId: 'session-3', projectId: 'project-3' })
    await vi.waitFor(() => expect(chat.current?.id).toBe('session-3'))
    expect(router.currentRoute.value.query).toMatchObject({ session: 'session-3', project: 'project-3' })
    expect(voice.connectionId).toBe('live')
    expect(send).toHaveBeenCalledExactlyOnceWith({ type: 'session.switch', sessionId: 'session-2' })
    await router.push('/?new=1')
    await vi.waitFor(() => expect(voice.active).toBe(false))
  })

  it.each([false, true])('restores the session profile and lets voice rejoin without cancelling work (already running=%s)', async (running) => {
    vi.stubGlobal('EventSource', class extends EventTarget { close() {} })
    chat.outboxLoaded = true
    const { providers, models } = useProviderStore()
    let data = { id: 'session-1', messages: [], agentProfileId: 'agent-a' }
    mocks.api.get.mockImplementation(async url => ({ data: url === '/sessions/session-1' ? data
      : url === '/providers' ? { providers, models } : { items: [] } }))
    showPage.value = true
    await vi.waitFor(() => expect(root.querySelector('.chat-transcript')).not.toBeNull())
    chat.drafts.sessionAgentProfiles[data.id] = 'agent-a'
    if (running) chat.watchRun(data.id, 'run', { status: 'running', agentProfileId: 'agent-a' })
    await nextTick()
    const voice = useVoiceStore()
    const launch = vi.spyOn(voice, 'start').mockResolvedValue()
    await click('Sprachmodus starten')
    expect(launch).toHaveBeenCalledOnce()
    voice.$patch({ sessionId: data.id, connectionId: 'live', phase: 'listening' })
    await nextTick()
    data = { id: data.id, agentProfileId: 'agent-b', messages: [{
      id: 'spoken', role: 'user', content: 'Meine Frage', voice: true,
      voiceContext: [{ user: '<b>Hallo</b>', assistant: 'Hallo!' }, { user: 'Noch etwas' }]
    }],
      activeRun: { id: 'run', status: 'running', agentProfileId: 'agent-b', modelName: 'Neues Modell' } }
    await voice.end()
    await nextTick()
    expect([chat.activeAgentProfileId, chat.runAgentProfileId]).toEqual(['agent-b', 'agent-b'])
    expect(root.querySelector('.chat-transcript').textContent).toContain('Meine Frage')
    const context = root.querySelector('[data-message-id="spoken"] details')
    context.querySelector('summary').click()
    expect([...context.querySelectorAll('details[open] p')].map(p => p.textContent))
      .toEqual(['Du: <b>Hallo</b>', 'Assistent: Hallo!', 'Du: Noch etwas'])
    expect(root.querySelector('[aria-label="Agent-Anfrage stoppen"]').disabled).toBe(false)
    const start = root.querySelector('[aria-label="Sprachmodus starten"]')
    expect(start.disabled).toBe(false)
    chat.current.activeRun.id = 'stale-run'
    await nextTick()
    expect(start.disabled).toBe(true)
    expect(mocks.api.post).not.toHaveBeenCalledWith('/sessions/session-1/runs/run/cancel')
    await click('Agent-Anfrage stoppen')
    expect(mocks.api.post).toHaveBeenCalledWith('/sessions/session-1/runs/run/cancel')
  })

  it('keeps the composer available while a question is pending', async () => {
    mocks.api.get.mockResolvedValue({ data: { items: [] } })
    await router.push('/?project=draft')
    showPage.value = true
    await vi.waitFor(() => expect(root.querySelector('.home-stub')).not.toBeNull())
    chat.current = { id: 'session-1', messages: [] }
    useQuestionStore().add({ id: 'question-1', sessionId: 'session-1', questions: [] })
    await nextTick()

    expect(root.querySelector('.chat-composer__input')).not.toBeNull()
  })

  it.each(['sidebar', 'restored tab'])('edits the routed draft from a %s while details and the outbox are pending', async (source) => {
    chat.setDraft('Other session draft')
    const target = { id: 'session-2', readOnly: false, archived: false, messages: [] }
    if (source === 'sidebar') chat.ensureSessionList().items = [target]
    else useSessionTabsStore().applySummaryUpdates([target.id], {
      [target.id]: { id: target.id, readOnly: false, archived: false, archivedAt: null }
    })
    chat.drafts.sessionMessages[target.id] = 'Saved draft'
    const send = vi.spyOn(chat, 'send')
    let finishLoad
    const details = new Promise(resolve => { finishLoad = resolve })
    mocks.api.get.mockImplementation(async url => url === '/sessions/session-2' ? details : { data: { items: [] } })
    await router.push('/?session=session-2')
    showPage.value = true
    await vi.waitFor(() => expect(mocks.api.get).toHaveBeenCalledWith('/sessions/session-2', expect.anything()))

    const input = root.querySelector('.chat-composer__input')
    const initial = { text: input.value, disabled: input.disabled, focused: document.activeElement === input }
    const append = text => {
      input.value += text
      input.dispatchEvent(new Event('input', { bubbles: true }))
    }
    append(' plus more')
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    finishLoad({ data: target })
    await vi.waitFor(() => expect(chat.current?.id).toBe(target.id))

    chat.outboxLoaded = true
    chat.outboxSaving = true
    await nextTick()
    const disabledWhileSaving = input.disabled
    append(' while saving')
    await nextTick()
    expect({
      initial, text: chat.activeDraft, otherDraft: chat.drafts.sessionMessages['session-1'], disabledWhileSaving,
      newDraft: chat.drafts.newSession.message, sendAttempts: send.mock.calls,
      sendDisabled: root.querySelector('[aria-label="Nachricht senden"]').disabled
    }).toEqual({
      initial: { text: 'Saved draft', disabled: false, focused: true }, text: 'Saved draft plus more while saving',
      disabledWhileSaving: false,
      otherDraft: 'Other session draft', newDraft: '', sendAttempts: [], sendDisabled: true
    })
  })

  it('keeps the file dropzone active across child elements and adds dropped files to the draft', async () => {
    const files = [file('notiz.txt'), file('bild.png')]
    const transfer = { types: ['Files'], files, dropEffect: 'none' }
    const drag = (target, type) => {
      const event = new Event(type, { bubbles: true, cancelable: true })
      Object.defineProperty(event, 'dataTransfer', { value: transfer })
      target.dispatchEvent(event)
      return event
    }
    const card = root.querySelector('.chat-composer__card')
    const input = root.querySelector('textarea')
    drag(card, 'dragenter')
    drag(input, 'dragenter')
    drag(card, 'dragleave')
    await nextTick()
    expect(root.querySelector('[role="status"]')?.textContent).toContain('Dateien hier ablegen')
    expect(drag(input, 'dragover').defaultPrevented).toBe(true)
    expect(transfer.dropEffect).toBe('copy')
    expect(drag(input, 'drop').defaultPrevented).toBe(true)
    await nextTick()
    expect(chat.activeAttachmentDraft.map(attachment => attachment.file)).toEqual(files)
    expect(root.querySelector('.chat-composer__dropzone')).toBeNull()
    expect(sentMessages).toEqual([])
  })

  it.each(['unavailable', 'recording'])('does not attach dropped files while %s', async (state) => {
    if (state === 'unavailable') session.value = null
    else mocks.recorder.recording.value = true
    await nextTick()
    const card = root.querySelector('.chat-composer__card')
    for (const type of ['dragenter', 'dragover', 'drop']) {
      const event = new Event(type, { bubbles: true, cancelable: true })
      Object.defineProperty(event, 'dataTransfer', { value: { types: ['Files'], files: [file()] } })
      card.dispatchEvent(event)
      expect(event.defaultPrevented).toBe(true)
    }
    await nextTick()
    expect(chat.activeAttachmentDraft).toEqual([])
    expect(root.querySelector('.chat-composer__dropzone')).toBeNull()
  })

  it('hides a stale cached tail and keeps the skeleton until the switched transcript has been positioned', async () => {
    chat.cacheSessionWindow({ id: 'session-2', messages: [{ id: 'cached-tail', role: 'user' }] })
    let resolveSession
    const nextSession = new Promise(resolve => { resolveSession = resolve })
    mocks.api.get.mockImplementation(async url => ({ data: url === '/sessions/session-1'
      ? { id: 'session-1', messages: [{ id: 'answer', role: 'assistant', content: 'Answer' }] }
      : url === '/sessions/session-2' ? await nextSession : { items: [] } }))
    showPage.value = true
    await vi.waitFor(() => expect(root.querySelector('.chat-transcript:not(.invisible) [data-message-id="answer"]')).not.toBeNull())
    chat.invalidateSessionHistory('session-2')
    await router.push('/?session=session-2')
    await vi.waitFor(() => expect(root.querySelector('[aria-label="Session wird geladen"]')).not.toBeNull())
    expect(root.querySelector('[data-message-id="cached-tail"]')).toBeNull()
    const skeleton = root.querySelector('[aria-label="Session wird geladen"]')
    resolveSession({ id: 'session-2', messages: [{ id: 'next', role: 'assistant', content: 'Next' }] })
    await vi.waitFor(() => expect(root.querySelector('.chat-transcript.invisible [data-message-id="next"]')).not.toBeNull(), { interval: 1 })
    expect(root.querySelector('[aria-label="Session wird geladen"]')).toBe(skeleton)
    await vi.waitFor(() => expect(root.querySelector('.chat-transcript:not(.invisible) [data-message-id="next"]')).not.toBeNull())
    expect(skeleton.isConnected).toBe(false)
  })

  it('ends a stalled open and ignores its late response after a manual retry', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    chat.drafts.sessionMessages['session-1'] = 'Keep draft'
    let release, signal
    mocks.api.get.mockImplementation(async (url, config) => {
      if (url !== '/sessions/session-1') return { data: [] }
      if (!signal) {
        signal = config.signal
        return new Promise(resolve => { release = resolve })
      }
      return { data: { id: 'session-1', title: 'Retry', messages: [] } }
    })
    showPage.value = true
    await nextTick()
    await vi.advanceTimersByTimeAsync(10000)
    const failed = [signal.aborted, chat.loading, chat.sessionLoadPromise, root.textContent.includes('zu lange gedauert')]
    await click('Erneut versuchen')
    await chat.sessionLoadPromise
    release({ data: { id: 'session-1', title: 'Late', messages: [] } })
    await vi.advanceTimersByTimeAsync(0)
    expect([failed, chat.current?.title, chat.activeDraft]).toEqual([[true, false, null, true], 'Retry', 'Keep draft'])
  })

  it.each(['window', 'messages'])('retries a hung /%s jump without fetching the session again', async endpoint => {
    const id = '550e8400-e29b-41d4-a716-446655440003'
    await router.push(`/?session=session-1&message=${id}`)
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'requestAnimationFrame', 'cancelAnimationFrame'] })
    let signal, loads = 0
    mocks.api.get.mockImplementation(async (url, config) => {
      if (url === '/sessions/session-1') {
        loads++
        return { data: { id: 'session-1', messages: [{ id: 'latest', role: 'user' }], nextMessageCursor: 'latest' } }
      }
      if (endpoint === 'messages' && url.endsWith('/window')) return { data: { requiresPaging: true } }
      if (!url.endsWith(`/${endpoint}`)) return { data: [] }
      if (signal) return { data: { items: [{ id, role: 'user', content: 'Target' }], newerCursor: id } }
      signal = config.signal
      return new Promise(() => {})
    })
    showPage.value = true
    await nextTick()
    await vi.advanceTimersByTimeAsync(10100)
    await click('Erneut versuchen')
    await vi.advanceTimersByTimeAsync(100)
    expect([signal.aborted, loads, root.querySelector('.chat-transcript:not(.invisible) .chat-message--search-target')?.dataset.messageId])
      .toEqual([true, 1, id])
  })

  it('reconciles a failed cached transcript from its retry button', async () => {
    const message = { id: 'cached', role: 'user', content: 'Cached', createdAt: '2026-01-01T00:00:00Z' }
    const target = document.createElement('div')
    Object.defineProperties(target, { clientHeight: { value: 400 }, scrollHeight: { value: 400 } })
    target.getBoundingClientRect = () => ({ top: 0, bottom: 400, height: 400 })
    mocks.scrollTarget = target
    chat.cacheSessionWindow({ id: 'session-1', messages: [message], nextMessageCursor: message.id })
    let rejectLoad
    const load = vi.fn().mockReturnValueOnce(new Promise((_, reject) => { rejectLoad = reject }))
      .mockResolvedValue({ id: 'session-1', messages: [{ ...message, content: 'Reconciled' }] })
    mocks.api.get.mockImplementation(async url => ({ data: url === '/sessions/session-1' ? await load() : { items: [] } }))
    showPage.value = true
    await vi.waitFor(() => expect(root.querySelector('.chat-transcript:not(.invisible) [data-message-id="cached"]')).not.toBeNull())
    target.dispatchEvent(new WheelEvent('wheel', { deltaY: -30 }))
    await nextTick()
    expect(root.textContent).not.toContain('Ältere Nachrichten konnten nicht geladen werden.')
    rejectLoad(new Error('Interrupted'))
    await vi.waitFor(() => expect(chat.cachedTranscript).toBe(true))
    await click('Verlauf abgleichen')
    await vi.waitFor(() => expect([chat.cachedTranscript, chat.current?.messages[0]?.content]).toEqual([false, 'Reconciled']))
  })

  it('reveals a warm reading position before REST and preserves it as the preview reconciles', async () => {
    const target = document.createElement('div')
    const earlierHeight = () => root.querySelector('[data-message-id="earlier"]') ? 350 : 0
    Object.defineProperties(target, { clientHeight: { value: 400 }, scrollHeight: { get: () => 1400 + earlierHeight() } })
    target.getBoundingClientRect = () => ({ top: 0, bottom: 400, height: 400 })
    mocks.scrollTarget = target
    const makeMessage = (id, minute) => ({ id, role: 'user', content: id, createdAt: `2026-01-01T00:0${minute}:00Z` })
    const saved = makeMessage('saved', 2)
    const cached = makeMessage('cached', 3)
    const newest = makeMessage('newest', 6)
    const bridge = makeMessage('bridge', 5)
    const earlier = makeMessage('earlier', 1)
    chat.applySessionResult({ id: 'session-1', messages: [saved, cached], nextMessageCursor: saved.id })
    useSessionTabsStore().readingPositions['session-1'] = { id: saved.id, messageId: saved.id, offsetTop: -20 }
    const getBounds = HTMLElement.prototype.getBoundingClientRect
    const bounds = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function () {
      if (this.dataset.messageId !== saved.id) return getBounds.call(this)
      const top = 120 + earlierHeight() - target.scrollTop
      return { top, bottom: top + 180 }
    })
    let releaseSession
    mocks.api.get.mockImplementation(async (url, config) => ({ data: url === '/sessions/session-1'
      ? await new Promise(resolve => { releaseSession = resolve })
      : url.endsWith('/messages') && config?.params.cursor === newest.id
        ? { items: [earlier, saved, bridge], nextCursor: earlier.id }
        : { items: [] } }))
    const savedOffset = () => root.querySelector('.chat-transcript:not(.invisible) [data-message-id="saved"]')?.getBoundingClientRect().top
    try {
      showPage.value = true
      await vi.waitFor(() => expect([savedOffset(), chat.loading, chat.sessionVerifying]).toEqual([-20, false, true]))
      releaseSession({ id: 'session-1', messages: [newest], nextMessageCursor: newest.id })
      await vi.waitFor(() => expect([savedOffset(), chat.current.messages.map(m => m.id)])
        .toEqual([-20, ['earlier', 'saved', 'bridge', 'newest']]))
    } finally {
      bounds.mockRestore()
    }
  })

  it('offers an inline diff for a deleted workspace file with the Control Center closed', async () => {
    vi.unstubAllGlobals()
    const sessionId = '550e8400-e29b-41d4-a716-446655440000'
    const executionAgentId = '550e8400-e29b-41d4-a716-446655440003'
    const currentDirectory = '/repo'
    const path = '/repo/old.txt'
    const query = new URLSearchParams({ scope: 'filesystem', path, session_id: sessionId,
      execution_agent_id: executionAgentId, current_directory: currentDirectory })
    const action = { operation: 'delete', kind: 'file', root: 'workspace', filename: 'old.txt', path,
      executionAgentId, currentDirectory, downloadUrl: `/api/workspace/files/download?${query}` }
    const messages = [
      { id: 'user', role: 'user', content: 'Remove the file' },
      { id: 'tool', role: 'assistant', toolCalls: [{ id: 'call', name: 'delete_path', arguments: {} }] },
      { id: 'result', role: 'tool', toolCallId: 'call', fileActions: [action] },
      { id: 'final', role: 'assistant', content: 'Done' }
    ]
    useExecutionAgentStore().$patch({ loaded: true, items: [{ id: executionAgentId, connected: true, operations: ['git.changes'] }] })
    await router.push(`/?session=${sessionId}`)
    mocks.api.get.mockImplementation(async url => ({ data: url === `/sessions/${sessionId}`
      ? { id: sessionId, preferredExecutionAgentId: executionAgentId, currentDirectory, messages }
      : url === '/workspace/git-changes'
        ? { repository: currentDirectory, files: [{ path: 'old.txt', status: 'deleted', additions: 0, deletions: 1 }] }
        : { items: [] } }))
    showPage.value = true
    await vi.waitFor(() => expect(root.querySelector('[aria-label="Diff öffnen: /repo/old.txt"]')).not.toBeNull())
  })

  it('opens a cold section directly and scrolls forward one page at a time into the live tail', async () => {
    const id = '550e8400-e29b-41d4-a716-446655440003'
    const makeMessage = (id, minute) => ({ id, role: 'user', content: id, createdAt: `2026-01-01T00:0${minute}:00Z` })
    const target = document.createElement('div')
    Object.defineProperties(target, {
      clientHeight: { value: 400 }, scrollHeight: { value: 400 }, scrollTop: { get: () => 0, set: () => {} }
    })
    target.getBoundingClientRect = () => ({ top: 0, bottom: 400, height: 400 })
    mocks.scrollTarget = target
    let releasePage
    const firstPage = new Promise(resolve => { releasePage = resolve })
    const requests = () => mocks.api.get.mock.calls.filter(([url]) => url.startsWith('/sessions/session-1/messages'))
    await router.push(`/?session=session-1&message=${id}`)
    mocks.api.get.mockImplementation(async (url, config) => ({
      data: url === '/sessions/session-1' ? { id: 'session-1', messages: [makeMessage('latest', 3)], nextMessageCursor: 'latest' }
        : url.endsWith('/window') ? { items: [makeMessage(id, 1)], newerCursor: id }
          : config?.params.newer ? config.params.cursor === id ? await firstPage
            : { items: [makeMessage('latest', 3)], nextCursor: 'latest' } : { items: [] }
    }))
    showPage.value = true
    await vi.waitFor(() => expect(root.querySelector('.chat-transcript:not(.invisible) .chat-message--search-target')?.dataset.messageId).toBe(id))
    expect(requests().map(([url]) => url)).toEqual([`/sessions/session-1/messages/${id}/window`])
    const down = () => target.dispatchEvent(new WheelEvent('wheel', { deltaY: 100 }))
    down()
    down()
    expect(requests().slice(1).map(([, config]) => config.params)).toEqual([{ cursor: id, pageSize: 8, newer: true }])
    releasePage({ items: [makeMessage('middle', 2)], nextCursor: 'middle' })
    await vi.waitFor(() => expect(root.querySelector('[data-message-id="middle"]')).not.toBeNull())
    expect(root.querySelector('[data-message-id="latest"]')).toBeNull()
    down()
    await vi.waitFor(() => expect([...root.querySelectorAll('.chat-transcript:not(.invisible) [data-message-id]')]
      .map(element => element.dataset.messageId)).toEqual([id, 'middle', 'latest']))
    expect(requests().slice(1).map(([, config]) => config.params.cursor)).toEqual([id, 'middle'])
    down()
    await vi.waitFor(() => expect(chat.liveTranscriptSessionId).toBe('session-1'))
  })

  it('loads newer history after an older prefetch without a second scroll gesture', async () => {
    const id = '550e8400-e29b-41d4-a716-446655440003'
    const message = (id, minute) => ({ id, role: 'user', content: id, createdAt: `2026-01-01T00:0${minute}:00Z` })
    const target = document.createElement('div')
    Object.defineProperties(target, {
      clientHeight: { value: 400 }, scrollHeight: { value: 400 }, scrollTop: { get: () => 0, set: () => {} }
    })
    target.getBoundingClientRect = () => ({ top: 0, bottom: 400, height: 400 })
    const older = Promise.withResolvers()
    mocks.scrollTarget = target
    await router.push(`/?session=session-1&message=${id}`)
    mocks.api.get.mockImplementation(async (url, config) => ({
      data: url === '/sessions/session-1' ? { id: 'session-1', messages: [message('latest', 3)], nextMessageCursor: 'latest' }
        : url.endsWith('/window') ? { items: [message(id, 2)], nextCursor: id, newerCursor: id }
          : url.endsWith('/messages') ? config.params.newer ? { items: [message('latest', 3)] } : await older.promise
            : { items: [] }
    }))
    const pageRequests = () => mocks.api.get.mock.calls.filter(([url]) => url.endsWith('/messages')).map(([, config]) => Boolean(config.params.newer))
    showPage.value = true
    await vi.waitUntil(() => pageRequests().length === 1)
    target.dispatchEvent(new WheelEvent('wheel', { deltaY: 100 }))
    expect(pageRequests()).toEqual([false])
    older.resolve({ items: [message('earlier', 1)] })
    await vi.waitFor(() => expect(root.querySelector('[data-message-id="latest"]')).not.toBeNull())
    expect(pageRequests()).toEqual([false, true])
  })

  it('follows new requests only after the user scrolls back to the bottom', async () => {
    const target = document.createElement('div')
    Object.defineProperties(target, {
      clientHeight: { value: 400 },
      scrollHeight: { get: () => root.querySelector('[aria-label="Offene Anfragen"]') ? 1600 : 1400 }
    })
    mocks.scrollTarget = target
    mocks.api.get.mockResolvedValue({ data: { id: 'session-1', messages: [{ id: 'latest', role: 'user' }] } })
    showPage.value = true
    await vi.waitUntil(() => target.scrollTop === 1000 && root.querySelector('.chat-transcript:not(.invisible)'))
    const arrow = () => root.querySelector('button[aria-label="Zu den neuesten Nachrichten"]')

    vi.useFakeTimers()
    target.dispatchEvent(new WheelEvent('wheel', { deltaY: -100 }))
    target.scrollTop = 500
    target.dispatchEvent(new Event('scroll'))
    await vi.advanceTimersByTimeAsync(250)
    await vi.waitUntil(arrow)

    target.scrollTop = 1000
    target.dispatchEvent(new Event('scroll'))
    await nextTick()
    expect(arrow()).not.toBeNull()
    target.dispatchEvent(new WheelEvent('wheel', { deltaY: 100 }))
    await nextTick()
    expect(arrow()).toBeNull()

    useQuestionStore().add({ id: 'question', sessionId: 'session-1', questions: [{ id: 'choice', question: 'Weiter?' }] })
    // The request must be visible while the downward gesture is still active.
    await vi.advanceTimersByTimeAsync(32)
    expect(target.scrollTop).toBe(1200)
  })

  it('jumps from an older section to the latest message with the down arrow', async () => {
    const id = '550e8400-e29b-41d4-a716-446655440003'
    const target = document.createElement('div')
    Object.defineProperties(target, { clientHeight: { value: 400 }, scrollHeight: { value: 1400 } })
    mocks.scrollTarget = target
    await router.push(`/?session=session-1&message=${id}`)
    mocks.api.get.mockImplementation(async url => ({
      data: url === '/sessions/session-1'
        ? { id: 'session-1', messages: [{ id: 'latest', role: 'user' }], nextMessageCursor: 'latest' }
        : url.endsWith('/window') ? { items: [{ id, role: 'user' }], newerCursor: id } : { items: [] }
    }))
    const arrow = () => root.querySelector('button[aria-label="Zu den neuesten Nachrichten"]')
    showPage.value = true
    await vi.waitUntil(() => root.querySelector('.chat-transcript:not(.invisible) .chat-message--search-target') && arrow())
    arrow().click()
    const latest = () => root.querySelector('.chat-transcript:not(.invisible) [data-message-id="latest"]')
    await vi.waitFor(() => expect(latest() && !arrow()).toBe(true))
  })

  it.each(['limit', 'server error'])('keeps verified history when the reopen bridge stops at the %s', async (reason) => {
    const message = minute => ({ id: `m${minute}`, role: 'user', createdAt: `2026-01-01T00:0${minute}:00Z` })
    chat.cacheSessionWindow({ id: 'session-1', messages: [message(0)] })
    let releasePage
    const firstPage = new Promise(resolve => { releasePage = resolve })
    const page = vi.fn(async ({ params: { cursor } }) => {
      if (cursor === 'm6') await firstPage
      if (reason === 'server error' && cursor === 'm5') throw { response: { status: 500 } }
      const older = message(Number(cursor.slice(1)) - 1)
      return { data: { items: [older], nextCursor: older.id } }
    })
    mocks.api.get.mockImplementation((url, config) => url.endsWith('/messages') ? page(config) : Promise.resolve({
      data: { id: 'session-1', messages: [message(6)], nextMessageCursor: 'm6' }
    }))

    showPage.value = true
    await vi.waitFor(() => expect(page).toHaveBeenCalled())
    expect(chat.sessionVerifying).toBe(false)
    releasePage()
    await vi.waitUntil(() => !chat.sessionHistoryBridging)
    expect(root.textContent.includes('Ältere Nachrichten erneut laden')).toBe(reason === 'server error')
    expect([page.mock.calls.length, chat.current?.messages.map(item => item.id), chat.current?.nextMessageCursor, chat.loadError])
      .toEqual(reason === 'limit' ? [2, ['m4', 'm5', 'm6'], 'm4', null] : [2, ['m5', 'm6'], 'm5', null])
  })

  it('withdraws a warm transcript when revalidation denies access', async () => {
    chat.applySessionResult({ id: 'session-1', messages: [{ id: 'cached', role: 'user' }] })
    let denySession
    mocks.api.get.mockImplementation(url => url === '/sessions/session-1'
      ? new Promise((_, reject) => { denySession = reject })
      : Promise.resolve({ data: { items: [] } }))
    showPage.value = true
    const cached = () => root.querySelector('.chat-transcript:not(.invisible) [data-message-id="cached"]')
    await vi.waitFor(() => expect(cached()).not.toBeNull())
    denySession({ response: { status: 404, data: { error: { code: 'session.notFound' } } } })
    await vi.waitFor(() => expect(root.textContent).toContain('Session konnte nicht geladen werden'))
    expect([cached(), chat.sessionDetails]).toEqual([null, []])
  })

  it.each(['verified', 'forbidden', 'archived', 'deleted', 'network error', 'switched'])('handles a held warm send when the session is %s', async outcome => {
    vi.stubGlobal('indexedDB', new IDBFactory())
    const message = { id: 'cached', role: 'user', content: 'Cached target' }
    chat.cacheSessionWindow({ id: 'session-1', messages: [message] })
    chat.drafts.sessionMessages['session-1'] = 'Target draft'
    chat.drafts.sessionMessages['session-2'] = 'Other draft'
    chat.outboxLoaded = true
    let finish, deny
    const response = new Promise((resolve, reject) => { finish = resolve; deny = reject })
    mocks.api.get.mockImplementation(url => url === '/sessions/session-1' ? response : Promise.resolve({
      data: url === '/sessions/session-2' ? { id: 'session-2', messages: [] } : { items: [] }
    }))
    mocks.api.post.mockResolvedValue({ data: { message: { id: 'submitted', role: 'user', content: 'Target draft' } } })
    const sent = () => mocks.api.post.mock.calls.filter(([url]) => /^\/sessions\/[^/]+\/messages$/u.test(url))
    showPage.value = true
    await vi.waitFor(() => expect(root.querySelector('.chat-transcript:not(.invisible) [data-message-id="cached"]')).not.toBeNull())
    const input = root.querySelector('.chat-composer__input')
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    await nextTick()
    expect([input.value, root.textContent.includes('Versand nach der Prüfung'), sent()]).toEqual(['Target draft', true, []])

    if (outcome === 'switched') await router.push('/?session=session-2')
    if (outcome === 'deleted' || outcome === 'forbidden') deny({ response: { status: outcome === 'deleted' ? 404 : 403 } })
    else if (outcome === 'network error') deny(new Error('Interrupted'))
    else finish({ data: { id: 'session-1', messages: [message], archived: outcome === 'archived' } })

    if (outcome === 'verified') {
      await vi.waitFor(() => expect(sent()).toEqual([['/sessions/session-1/messages', expect.objectContaining({ content: 'Target draft' }), expect.anything()]]))
    } else {
      await vi.waitFor(() => expect([chat.sessionVerifying, root.textContent.includes('Versand nach der Prüfung')]).toEqual([false, false]))
      expect([sent(), chat.drafts.sessionMessages['session-1'], chat.drafts.sessionMessages['session-2']])
        .toEqual([[], 'Target draft', 'Other draft'])
    }
  })

  it('opens at the bottom without fetching a saved reading anchor outside the loaded history', async () => {
    const target = document.createElement('div')
    Object.defineProperties(target, { clientHeight: { value: 400 }, scrollHeight: { value: 1400 } })
    target.scrollTop = 250
    mocks.scrollTarget = target
    const deleted = '550e8400-e29b-41d4-a716-446655440001'
    useSessionTabsStore().readingPositions['session-1'] = { id: deleted, messageId: deleted, offsetTop: 0 }
    mocks.api.get.mockImplementation(async url => ({ data: url === '/sessions/session-1'
      ? { id: 'session-1', messages: [{ id: 'latest', role: 'user', content: 'Latest' }], nextMessageCursor: 'older' }
      : { items: [] } }))
    showPage.value = true
    await vi.waitFor(() => expect(root.querySelector('.chat-transcript:not(.invisible) [data-message-id="latest"]') && target.scrollTop).toBe(1000))
    expect(mocks.api.get.mock.calls.map(([url]) => url).filter(url => url.startsWith('/sessions/session-1/messages')))
      .toEqual([])
  })

  it('reveals an explicit message link after retrying a failed history page', async () => {
    const target = document.createElement('div')
    Object.defineProperties(target, { clientHeight: { value: 400 }, scrollHeight: { value: 1400 } })
    target.getBoundingClientRect = () => ({ top: 0, bottom: 400, height: 400 })
    mocks.scrollTarget = target
    const id = '550e8400-e29b-41d4-a716-446655440002'
    await router.push(`/?session=session-1&message=${id}`)
    const getBounds = HTMLElement.prototype.getBoundingClientRect
    const bounds = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function () {
      if (this.dataset.messageId === id) return { top: 120 - target.scrollTop, bottom: 300 - target.scrollTop }
      return getBounds.call(this)
    })
    const saved = { id, role: 'user', content: 'Linked message' }
    let fail = true
    mocks.api.get.mockImplementation(async (url, config) => {
      if (url === '/sessions/session-1') return { data: { id: 'session-1', messages: [{ id: 'latest', role: 'user' }], nextMessageCursor: 'first' } }
      if (url.endsWith(`${id}/window`)) return { data: { requiresPaging: true } }
      if (url === '/sessions/session-1/messages') {
        if (config.params.cursor === 'first') {
          if (fail) throw { response: { status: 500 } }
          return { data: { items: [{ id: 'newer-than-anchor', role: 'user' }], nextCursor: 'second' } }
        }
        return { data: { items: [saved] } }
      }
      return { data: { items: [] } }
    })
    try {
      showPage.value = true
      await vi.waitFor(() => expect(root.textContent).toContain('Die gewünschte Stelle im Verlauf konnte nicht geladen werden.'))
      fail = false
      await click('Erneut versuchen')
      await vi.waitFor(() => expect(root.querySelector('.chat-transcript:not(.invisible) .chat-message--search-target')?.dataset.messageId).toBe(id))
    } finally {
      bounds.mockRestore()
    }
  })

  it('keeps a shortened cached message visible and falls back when reconciliation removes it', async () => {
    const target = document.createElement('div')
    const contentHeight = () => 160
      + (Number.parseFloat(root.querySelector('.chat-page__scroll-content')?.style.paddingBottom) || 0)
    let scrollTop = 0
    Object.defineProperties(target, {
      clientHeight: { value: 400 }, scrollHeight: { get: () => Math.max(400, contentHeight()) },
      scrollTop: { get: () => scrollTop, set: value => { scrollTop = Math.min(Math.max(0, value), target.scrollHeight - 400) } }
    })
    target.getBoundingClientRect = () => ({ top: 0, bottom: 400, height: 400 })
    mocks.scrollTarget = target
    const id = '550e8400-e29b-41d4-a716-446655440004'
    const saved = { id, role: 'user', createdAt: '2026-01-01T00:00:00Z' }
    const newest = { id: 'latest', role: 'user', createdAt: '2026-01-02T00:00:00Z' }
    const getBounds = HTMLElement.prototype.getBoundingClientRect
    const bounds = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function () {
      if (this.dataset.messageId === id) return { top: 30 - target.scrollTop, bottom: 120 - target.scrollTop }
      if (this.classList.contains('chat-page__scroll-content')) return { height: contentHeight() }
      return getBounds.call(this)
    })
    chat.cacheSessionWindow({ id: 'session-1', messages: [saved] })
    useSessionTabsStore().readingPositions['session-1'] = { id, messageId: id, offsetTop: -350 }
    let releaseSession
    mocks.api.get.mockImplementation(async url => ({ data: url === '/sessions/session-1'
      ? await new Promise(resolve => { releaseSession = resolve })
      : { items: [] } }))
    try {
      showPage.value = true
      await vi.waitFor(() => expect(root.querySelector(`.chat-transcript:not(.invisible) [data-message-id="${id}"]`)
        ?.getBoundingClientRect().bottom).toBe(120))
      releaseSession({ id: 'session-1', messages: [newest], nextMessageCursor: newest.id })
      await vi.waitFor(() => expect(root.querySelector('.chat-transcript:not(.invisible) [data-message-id="latest"]')).not.toBeNull())
      expect(mocks.api.get.mock.calls.some(([url]) => url.endsWith('/window'))).toBe(false)
    } finally {
      bounds.mockRestore()
    }
  })

  it('keeps the final touch-scroll position when reconciliation occurs during the gesture', async () => {
    const message = { id: 'message', role: 'user', content: 'Text' }
    chat.cacheSessionWindow({ id: 'session-1', messages: [message] })
    let releaseSession
    mocks.api.get.mockImplementation(url => url === '/sessions/session-1'
      ? new Promise(resolve => { releaseSession = resolve }) : Promise.resolve({ data: { items: [] } }))
    const target = document.createElement('div')
    Object.defineProperties(target, {
      clientHeight: { value: 400 },
      scrollHeight: { value: 1400 }
    })
    target.getBoundingClientRect = () => ({ top: 0, bottom: 400, height: 400 })
    mocks.scrollTarget = target
    showPage.value = true
    await vi.waitFor(() => expect(root.querySelector('.chat-transcript:not(.invisible) [data-message-id="message"]')).not.toBeNull())
    vi.useFakeTimers()
    root.querySelector('[data-message-id="message"]').getBoundingClientRect = () => {
      const shift = root.querySelector('[data-message-id="reply"]') ? 80 : 0
      return { top: 100 + shift - target.scrollTop, bottom: 1100 + shift - target.scrollTop }
    }
    target.dispatchEvent(new Event('scroll'))
    target.dispatchEvent(new TouchEvent('touchstart', { touches: [{ clientY: 150 }] }))
    target.dispatchEvent(new TouchEvent('touchmove', { touches: [{ clientY: 200 }] }))
    target.scrollTop = 600
    target.dispatchEvent(new Event('scroll'))
    releaseSession({ data: { id: 'session-1', messages: [message, { id: 'reply', role: 'assistant', content: 'Antwort' }] } })
    await nextTick()
    await vi.advanceTimersByTimeAsync(64)
    expect(target.scrollTop).toBe(600)
    target.dispatchEvent(new Event('touchend'))
    await vi.advanceTimersByTimeAsync(100)
    target.scrollTop = 300
    target.dispatchEvent(new Event('scroll'))
    await vi.advanceTimersByTimeAsync(250)

    expect(target.scrollTop).toBe(300)
  })

  it('keeps the message under the finger when the live tail grows during older paging', async () => {
    const target = document.createElement('div')
    const older = Promise.withResolvers()
    const loaded = () => root.querySelector('[data-message-id="earlier"]')
    const addedHeight = () => loaded() ? 530 : 0
    let tailGrowth = 0
    Object.defineProperties(target, {
      clientHeight: { value: 400 }, scrollHeight: { get: () => 1400 + addedHeight() + tailGrowth }
    })
    target.getBoundingClientRect = () => ({ top: 0, bottom: 400, height: 400 })
    mocks.scrollTarget = target
    mocks.api.get.mockImplementation(async url => ({ data: url === '/sessions/session-1/messages' ? await older.promise
      : url === '/sessions/session-1' ? { id: 'session-1', messages: [{ id: 'latest', role: 'user' }], nextMessageCursor: 'latest' }
        : { items: [] } }))
    showPage.value = true
    const latest = () => root.querySelector('.chat-transcript:not(.invisible) [data-message-id="latest"]')
    await vi.waitUntil(latest)
    latest().getBoundingClientRect = () => {
      const top = 315 + addedHeight() - target.scrollTop
      return { top, bottom: top + 90 }
    }
    target.dispatchEvent(new TouchEvent('touchstart', { touches: [{ clientY: 100 }] }))
    target.dispatchEvent(new TouchEvent('touchmove', { touches: [{ clientY: 180 }] }))
    target.scrollTop = 300
    target.dispatchEvent(new Event('scroll'))
    await vi.waitUntil(() => mocks.api.get.mock.calls.some(([url]) => url.endsWith('/messages')))
    const offset = latest().getBoundingClientRect().top
    tailGrowth = 180
    older.resolve({ items: [{ id: 'earlier', role: 'user' }] })

    await vi.waitUntil(loaded)
    expect(latest().getBoundingClientRect().top).toBe(offset)
  })

  it('fills a collapsed opening preview without waiting for a scroll gesture', async () => {
    const older = vi.fn(async () => {
      await new Promise(resolve => setTimeout(resolve, 120))
      return { data: {
        items: [{ id: 'earlier', role: 'user', content: 'Earlier request', createdAt: '2025-12-31T23:00:00Z' }],
        nextCursor: 'older'
      } }
    })
    const target = document.createElement('div')
    const earlierHeight = () => root.querySelector('[data-message-id="earlier"]') ? 530 : 0
    Object.defineProperties(target, {
      clientHeight: { value: 400 },
      scrollHeight: { get: () => 400 + earlierHeight() }
    })
    target.getBoundingClientRect = () => ({ top: 0, bottom: 400, height: 400 })
    mocks.scrollTarget = target
    const messages = Array.from({ length: 60 }, (_, index) => ({
      id: `reply-${index}`, role: 'assistant', content: 'Reply',
      createdAt: new Date(Date.UTC(2026, 0, 1, 0, index)).toISOString()
    }))
    mocks.api.get.mockImplementation(async url => ({ data: url === '/sessions/session-1'
      ? { id: 'session-1', messages, nextMessageCursor: 'older' }
      : url === '/sessions/session-1/messages' ? (await older()).data : { items: [] } }))
    const getBounds = HTMLElement.prototype.getBoundingClientRect
    const bounds = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function () {
      const top = 75 + earlierHeight() - target.scrollTop
      return this.dataset.messageId === 'reply-59' ? { top, bottom: top + 50 } : getBounds.call(this)
    })
    try {
      vi.useFakeTimers()
      showPage.value = true
      await nextTick()
      await vi.advanceTimersByTimeAsync(1000)
      const latest = root.querySelector('.chat-transcript:not(.invisible) [data-message-id="reply-59"]')
      expect([older.mock.calls.length, latest?.getBoundingClientRect().top]).toEqual([1, 75])
    } finally {
      bounds.mockRestore()
    }
  })

  it('keeps the newest message in view after resizing while older history is pending', async () => {
    const target = document.createElement('div')
    let height = 400, resize
    Object.defineProperties(target, { clientHeight: { get: () => height }, scrollHeight: { value: 500 } })
    mocks.scrollTarget = target
    vi.stubGlobal('ResizeObserver', class {
      constructor(callback) { resize = callback }
      observe() {}
      disconnect() {}
    })
    const older = vi.fn(() => new Promise(() => {}))
    mocks.api.get.mockImplementation(async url => ({ data: url === '/sessions/session-1'
      ? { id: 'session-1', messages: [{ id: 'latest', role: 'user' }], nextMessageCursor: 'older' }
      : url.endsWith('/messages') ? await older() : { items: [] } }))
    showPage.value = true
    await vi.waitUntil(() => older.mock.calls.length === 1)
    height = 250
    resize()
    await vi.waitFor(() => expect(target.scrollTop).toBe(250))
  })

  it('keeps an older partial section outside the preview on a background refresh', async () => {
    const older = { id: 'older', role: 'assistant', createdAt: '2026-01-01T00:00:00.000001Z', toolCalls: [{ id: 'old-call' }] }
    const boundary = { id: 'boundary', role: 'user', createdAt: '2026-01-01T00:00:00.000002Z' }
    const oldResult = { id: 'result', role: 'tool', createdAt: '2026-01-01T00:00:00.000003Z', toolCallId: 'old-call' }
    const newer = { id: 'newer', role: 'assistant', createdAt: '2026-01-01T00:00:01Z' }
    mocks.api.get.mockResolvedValueOnce({ data: { id: 'session-1', messages: [boundary], nextMessageCursor: boundary.id } })
      .mockResolvedValueOnce({ data: { id: 'session-1', messages: [older, boundary, oldResult, newer], nextMessageCursor: older.id } })
    await chat.loadSession('session-1')
    await chat.refreshSession('session-1')
    expect([chat.current.messages, chat.current.nextMessageCursor]).toEqual([[boundary, newer], boundary.id])
  })

  it('reveals a search result merged into the final assistant message', async () => {
    const focus = HTMLElement.prototype.focus
    const focusSpy = vi.spyOn(HTMLElement.prototype, 'focus').mockImplementation(function (options) {
      if (!this.closest('[inert="true"], [inert=""]')) focus.call(this, options)
    })
    chat.outboxLoaded = true
    mocks.api.get.mockImplementation(async (url) => ({ data: url === '/sessions/session-1'
      ? { id: 'session-1', messages: [
          { id: 'user', role: 'user', content: 'Start' },
          { id: 'source', role: 'assistant', content: 'Unique plan text' },
          { id: 'final', role: 'assistant', content: 'Done' }
        ] }
      : url.endsWith('/children') ? [] : { items: [] } }))
    await router.push('/?session=session-1&message=source')
    showPage.value = true
    try {
      await vi.waitFor(() => expect(document.activeElement).toBe(root.querySelector('[data-message-id="final"].chat-message--search-target')))
    } finally { focusSpy.mockRestore() }
  })

  it('highlights the linked intermediate reply itself after joining newer turns', async () => {
    const id = '550e8400-e29b-41d4-a716-446655440005'
    const message = (id, role, second) => ({ id, role, content: id, createdAt: `2026-01-01T00:00:0${second}Z` })
    const section = [message('user', 'user', 1), { ...message(id, 'assistant', 2), continuationSegment: true }, message('reply', 'assistant', 3)]
    mocks.api.get.mockImplementation(async url => ({ data: url === '/sessions/session-1'
      ? { id: 'session-1', messages: [...section, message('later-user', 'user', 4), message('latest', 'assistant', 5)], nextMessageCursor: 'user' }
      : url.endsWith('/window') ? { items: section, newerCursor: 'reply' } : { items: [] } }))
    await router.push(`/?session=session-1&message=${id}`)
    showPage.value = true
    await vi.waitFor(() => expect(root.querySelector('.chat-transcript:not(.invisible) .chat-message--search-target')?.dataset.messageId).toBe(id))
  })

  it('shows the saved command prompt instead of its invocation in the user message', async () => {
    mocks.api.get.mockResolvedValue({ data: { items: [] } })
    await router.push('/?project=draft')
    showPage.value = true
    await vi.waitFor(() => expect(root.querySelector('.home-stub')).not.toBeNull())
    const prompt = 'Review the working changes.\n\nOnly parser changes.'
    chat.current = { id: 'session-1', messages: [{ id: 'command', role: 'user', content: '/git-review only parser changes', commandPrompt: prompt }] }
    await nextTick()
    expect(root.querySelector('[data-message-id="command"] .chat-message__content')?.textContent).toBe(prompt)
  })

  it('renders the context measurement inside the composer card', async () => {
    useUserPreferencesStore().composerStatusEnabled = true
    mocks.api.get.mockImplementation(async url => ({ data: url === '/sessions/session-1'
      ? { id: 'session-1', messages: [] }
      : url.endsWith('/model-context') ? { estimatedInputTokens: 24_000, inputBudgetTokens: 96_000, cacheHitPercentage: 100 }
        : url.endsWith('/statistics') ? { cacheHitPercentage: 97 } : { items: [] } }))
    showPage.value = true

    await vi.waitFor(() => expect(root.querySelector('.chat-composer__card > .composer-status button')?.textContent).toContain('≈ 25 %'))
    await vi.waitFor(() => expect(root.querySelector('.chat-composer__card > .composer-status button + button')?.textContent).toContain('97 %'))

    let resolveSession
    const pendingSession = new Promise(resolve => { resolveSession = resolve })
    const get = mocks.api.get.getMockImplementation()
    mocks.api.get.mockImplementation((url, config) => url === '/sessions/session-2' ? pendingSession : get(url, config))
    await router.push('/?session=session-2')
    try {
      await vi.waitFor(() => {
        expect([...root.querySelectorAll('.composer-status button .composer-status__percent')].map(label => label.textContent.trim()))
          .toEqual(['0 %', '0 %'])
      })
    } finally {
      resolveSession({ data: { id: 'session-2', messages: [] } })
    }
  })

  it('shows the Copilot dollar value in the status bar and the reported credits in its tooltip', async () => {
    useUserPreferencesStore().composerStatusEnabled = true
    mocks.api.get.mockImplementation(async url => ({ data: url === '/sessions/session-1'
      ? { id: 'session-1', messages: [] }
      : url.endsWith('/statistics') ? { providerUsage: { amount: '29.70904', unit: 'github_ai_credit', source: 'reported' } }
        : { items: [] } }))
    showPage.value = true
    await vi.waitFor(() => {
      const usage = root.querySelector('.composer-status [aria-label^="Gemeldeter Verbrauch"]')
      expect([usage?.querySelector('span')?.textContent, usage?.querySelector('div')?.textContent])
        .toEqual(['0,30 US‑$', '29,70904 AI Credits · Verbrauchswert, kein Rechnungsbetrag'])
    })
  })

  it('moves the partial cost explanation into a focusable status hint', async () => {
    useUserPreferencesStore().composerStatusEnabled = true
    mocks.api.get.mockImplementation(async url => ({ data: url === '/sessions/session-1'
      ? { id: 'session-1', messages: [] }
      : url.endsWith('/statistics') ? { providerUsage: { amount: '26.82', unit: 'USD', source: 'estimated', missingAttempts: 1 } }
        : { items: [] } }))
    showPage.value = true
    const usage = await vi.waitFor(() => {
      const button = root.querySelector('.composer-status button[aria-label^="Geschätzte API-Kosten"]')
      if (!button) throw new Error('Partial cost hint not available yet')
      return button
    })
    usage.focus()
    await nextTick()
    expect([usage.querySelector('span')?.textContent, Boolean(usage.querySelector('[name="info_outline"]')),
      usage.querySelector('[model-value="true"]')?.textContent])
      .toEqual(['≈ 26,82 US‑$', true, 'Für einige Aufrufe fehlen Kostendaten. Der Betrag enthält nur die erfassten Aufrufe.'])
  })

  it('can stop an existing background shell job in an archived chat', async () => {
    chat.outboxLoaded = true
    const job = { id: 'job', command: 'sleep 10', status: 'running', background: true, actions: ['stop'] }
    mocks.api.get.mockImplementation(async url => ({ data: url === '/sessions/session-1'
      ? { id: 'session-1', archived: true, messages: [] }
      : url.endsWith('/shell-jobs') ? [job] : url.endsWith('/children') ? [] : { items: [] } }))
    mocks.api.post.mockResolvedValue({ data: { ...job, status: 'stopping', actions: [] } })
    showPage.value = true
    const stop = () => root.querySelector('button[aria-label="Shell-Befehl stoppen: sleep 10"]')
    await vi.waitFor(() => {
      if (!stop()) throw new Error('Shell stop button not available yet')
    })
    await click('Shell-Befehl stoppen: sleep 10')
    expect(mocks.api.post).toHaveBeenCalledWith('/sessions/session-1/shell-jobs/job/stop')
  })

  it('keeps focus in the locked draft while a running-session send waits for settings', async () => {
    chat.outboxLoaded = true
    mocks.api.get.mockImplementation(async url => ({ data: url === '/sessions/session-1'
      ? { id: 'session-1', messages: [] } : url.endsWith('/children') ? [] : { items: [] } }))
    showPage.value = true
    await vi.waitFor(() => expect(chat.selectedSessionId).toBe('session-1'))
    await chat.sessionLoadPromise
    chat.running = true
    chat.sessionSettingsPromise = new Promise(() => {})
    chat.setDraft('Folgenachricht')
    await nextTick()
    const send = root.querySelector('button[aria-label="Nachricht jetzt senden"]')
    send.focus()
    send.click()
    await nextTick()
    expect(document.activeElement).toBe(root.querySelector('.chat-composer__input[readonly]:enabled'))
  })

  it('reads the work overview without sending a chat message', async () => {
    chat.outboxLoaded = true
    const send = vi.spyOn(chat, 'send').mockResolvedValue()
    mocks.api.get.mockImplementation(async url => ({ data: url === '/sessions/session-1'
      ? { id: 'session-1', messages: [] } : url === '/sessions/work' ? 'Coding: Abgeschlossen' : { items: [] } }))
    showPage.value = true
    await vi.waitFor(() => expect(chat.selectedSessionId).toBe('session-1'))
    await chat.sessionLoadPromise
    chat.setDraft('/work')
    await nextTick()
    await click('Befehl ausführen')
    await vi.waitFor(() => expect(mocks.notify).toHaveBeenCalledWith(expect.objectContaining({ message: 'Coding: Abgeschlossen' })))
    expect(send).not.toHaveBeenCalled()
  })

  it('runs /stop during a non-queued response without sending or consuming attached draft material', async () => {
    chat.outboxLoaded = true
    mocks.api.get.mockImplementation(async url => ({ data: url === '/sessions/session-1'
      ? { id: 'session-1', messages: [] } : url.endsWith('/children') ? [] : { items: [] } }))
    showPage.value = true
    await vi.waitFor(() => expect(chat.selectedSessionId).toBe('session-1'))
    await chat.sessionLoadPromise
    const stop = vi.spyOn(chat, 'stop').mockResolvedValue()
    const send = vi.spyOn(chat, 'send').mockResolvedValue()
    const quote = { type: 'quote', text: 'Keep this quote' }
    chat.addAttachmentFiles([file()])
    chat.setDraft(quotedMessage([{ type: 'text', text: '/stop' }, quote]))
    await vi.waitFor(() => expect(root.querySelector('.chat-composer__input')?.value).toBe('/stop'))
    chat.running = true
    await nextTick()
    expect(root.querySelector('button[aria-label="Befehl ausführen"]')?.disabled).toBe(false)
    await click('Befehl ausführen')
    expect(stop).toHaveBeenCalledOnce()
    await vi.waitFor(() => expect(chat.activeDraft).toBe(quotedMessage([quote])))
    expect(send).not.toHaveBeenCalled()
    expect(chat.activeAttachmentDraft).toHaveLength(1)
  })

  it.each([false, true])('selects a command with the keyboard, keeps attached quotes (%s), and sends it after arguments are entered', async withQuote => {
    const quotes = withQuote ? [{ type: 'quote', text: 'Selected answer', comment: '' }] : []
    mocks.api.post.mockResolvedValue({ data: { items: [
      { name: 'example-one', description: 'Erster Auftrag', source: 'example' },
      { name: 'example-two', description: 'Zweiter Auftrag', source: 'example' }
    ] } })
    chat.setDraft(quotedMessage([{ type: 'text', text: '/' }, ...quotes]))
    await vi.waitFor(() => expect(root.querySelectorAll('[role="option"]')).toHaveLength(2))
    const input = root.querySelector('textarea')
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }))
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    await nextTick()
    expect([chat.activeDraft, sentMessages]).toEqual([quotedMessage([{ type: 'text', text: '/example-two ' }, ...quotes]), []])
    input.value = '/example-two additional arguments'
    input.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    expect(sentMessages).toEqual([{ content: quotedMessage([{ type: 'text', text: '/example-two additional arguments' }, ...quotes]), options: { interrupt: false } }])
  })
  it('uses the account message size instead of the legacy session value', async () => {
    mocks.api.get.mockImplementation(async url => ({ data: url === '/sessions/session-1'
      ? { id: 'session-1', sessionProfile: { messageSize: 'small' }, messages: [{ id: 'message', role: 'user', content: 'Text' }] }
      : { items: [] } }))
    showPage.value = true
    await vi.waitFor(() => expect(chat.current?.sessionProfile?.messageSize).toBe('small'))
    const previousInput = root.querySelector('.chat-composer__input')
    expect(previousInput.classList.contains('chat-composer__input--small')).toBe(false)

    useUserPreferencesStore().messageSize = 'small'

    await vi.waitFor(() => expect(root.querySelector('.chat-transcript-content.chat-messages--small')).not.toBeNull())
    expect(root.querySelector('.chat-composer__input--small')).not.toBeNull()
    expect(previousInput.isConnected).toBe(false)
  })

  it('shows the first outgoing message in the transcript with its delivery state', async () => {
    mocks.api.get.mockResolvedValue({ data: { items: [] } })
    await router.push('/?project=draft')
    showPage.value = true
    await vi.waitFor(() => expect(root.querySelector('.home-stub')).not.toBeNull())
    const entry = { id: 'pending', content: 'Erste Nachricht', attachments: [], paused: false }
    chat.queuedMessages[chat.activeQueueKey] = [entry]
    const states = []
    for (const status of ['queued', 'sending', 'failed']) {
      chat.queueSendingEntryId = status === 'sending' ? entry.id : null
      chat.activeQueuedMessages[0].paused = status === 'failed'
      await nextTick()
      const message = root.querySelector('.chat-transcript .chat-message--user')
      states.push([
        message?.querySelector('.chat-message__content')?.textContent,
        message?.querySelector('[role="status"]')?.textContent,
        message?.parentElement.classList.contains('chat-transcript__item--sending')
      ])
    }
    expect(states).toEqual([
      ['Erste Nachricht', 'Geplant', false],
      ['Erste Nachricht', 'Wird gesendet …', true],
      ['Erste Nachricht', 'Nicht gesendet', false]
    ])
    const pendingRow = root.querySelector('.chat-message--user')
    chat.activeQueuedMessages[0].sentMessageId = 'confirmed'
    chat.current = { id: 'created', messages: [{ id: 'confirmed', renderId: entry.id, role: 'user', content: entry.content }] }
    chat.selectedSessionId = 'created'
    chat.queuedMessages = {}
    await router.replace('/?session=created')
    await nextTick()
    expect(root.querySelector('[data-message-id="confirmed"]')).toBe(pendingRow)
  })

  it('renders host failures as message content with a red metadata retry action', async () => {
    mocks.api.get.mockResolvedValue({ data: { items: [] } })
    await router.push('/?project=draft')
    showPage.value = true
    await vi.waitFor(() => expect(root.querySelector('.home-stub')).not.toBeNull())
    const failure = { id: 'failure', role: 'assistant', origin: 'host', kind: 'runtime_error',
      state: 'error', content: 'The agent run failed.', error: { code: 'agent.failed' }, retryAvailable: true }
    chat.current = { id: 'session-1', messages: [failure] }
    const retry = vi.spyOn(chat, 'retryFailedMessage').mockResolvedValue(null)
    await nextTick()
    await click('Erneut versuchen')
    const message = root.querySelector('[data-message-id="failure"]')
    expect([
      message.querySelector('.chat-message__content')?.textContent,
      message.querySelector('.chat-message__content')?.getAttribute('role'),
      message.querySelector('.chat-message__meta [aria-label="Erneut versuchen"]')?.getAttribute('color'),
      retry.mock.calls[0]?.[0]?.id
    ]).toEqual(['Die Agent-Anfrage ist fehlgeschlagen.', 'alert', 'negative', 'failure'])
    chat.current.messages = [{ id: 'stop', role: 'assistant', generationStatus: 'interrupted', retryAvailable: true }]
    await nextTick()
    await click('Erneut versuchen')
    expect(retry.mock.lastCall[0].id).toBe('stop')
  })

  it('keeps the previous assistant reply unchanged while submitting the next message', async () => {
    mocks.api.get.mockResolvedValue({ data: { items: [] } })
    await router.push('/?project=draft')
    showPage.value = true
    await vi.waitFor(() => expect(root.querySelector('.home-stub')).not.toBeNull())
    chat.current = { id: 'created', messages: [
      { id: 'first', role: 'user', content: 'Frage' },
      { id: 'answer', role: 'assistant', content: 'Antwort', activeDurationMs: 1000 }
    ] }
    await nextTick()
    const previousReply = root.querySelector('[data-message-id="answer"]')
    chat.running = true
    chat.setActivity('submitting')
    await nextTick()
    const labelDuringSend = previousReply.querySelector('.chat-message__meta-agent')?.textContent
    const repliesDuringSend = root.querySelectorAll('.chat-message--assistant').length
    chat.current.messages.push({ id: 'second', role: 'user', content: 'Nächste Frage' })
    chat.setActivity('waiting_model')
    await nextTick()
    expect([root.querySelector('[data-message-id="answer"]') === previousReply, labelDuringSend, repliesDuringSend])
      .toEqual([true, 'Allgemein', 1])
    expect(root.querySelectorAll('.chat-message--assistant')).toHaveLength(2)
  })

  it('keeps sent-message undo and queue recovery visible after local cleanup fails', async () => {
    mocks.api.get.mockResolvedValue({ data: { items: [] } })
    await router.push('/?project=draft')
    showPage.value = true
    await vi.waitFor(() => expect(root.querySelector('.home-stub')).not.toBeNull())
    const message = { id: 'sent', role: 'user', content: 'Angenommen', createdAt: new Date().toISOString() }
    chat.current = { id: 'session-1', messages: [message] }
    chat.queuedMessages['session-1'] = [{ id: 'pending', sentMessageId: 'sent', paused: true, attachments: [] }]
    const undo = vi.spyOn(chat, 'undoUserMessage').mockResolvedValue(null)
    await nextTick()
    await click('Nachricht rückgängig machen')
    expect([Boolean(root.querySelector('[aria-label="Versand fortsetzen"]')), undo.mock.calls[0]?.[0]?.id])
      .toEqual([true, 'sent'])
  })

  it('shows distinct static delivery icons and allows undo while sending', async () => {
    mocks.api.get.mockResolvedValue({ data: { items: [] } })
    await router.push('/?project=draft')
    showPage.value = true
    await vi.waitFor(() => expect(root.querySelector('.home-stub')).not.toBeNull())
    chat.current = { id: 'session-1', messages: [] }
    chat.queuedMessages['session-1'] = [
      { id: 'sending', content: 'Sending', attachments: [] },
      { id: 'planned', content: 'Planned', attachments: [] },
      { id: 'failed', content: 'Failed', attachments: [], paused: true },
      { id: 'paused', content: 'Paused', attachments: [], paused: true, serverQueued: true, errorCode: 'file.pathNotFound' },
      { id: 'unconfirmed', content: 'Unconfirmed', attachments: [], paused: true, deliveryUnconfirmed: true }
    ]
    chat.queueSendingEntryId = 'sending'
    chat.loading = true
    const undo = vi.spyOn(chat, 'restoreQueuedMessage').mockResolvedValue(null)
    await nextTick()
    const status = (id) => root.querySelector(`[data-message-id="${id}"] [role="status"]`)
    await click('Nachricht rückgängig machen')
    expect([['sending', 'planned', 'failed', 'paused', 'unconfirmed'].map((id) => [status(id).textContent, status(id).querySelector('[name]')?.getAttribute('name')]),
      undo.mock.calls[0]?.[0]]).toEqual([
      [['Wird gesendet …', 'send'], ['Geplant', 'schedule'], ['Nicht gesendet', 'error_outline'],
        ['Verarbeitung pausiert· Die Datei oder der Ordner wurde nicht gefunden.', 'error_outline'], ['Versand nicht bestätigt', 'error_outline']], 'sending'
    ])
  })

  it.each([false, true])('keeps the project draft composer through chat transitions (mobile=%s)', async (mobile) => {
    mocks.mobile = mobile
    chat.outboxLoaded = true
    mocks.api.get.mockImplementation(async (url) => ({ data: url.startsWith('/sessions/session-')
      ? { id: url.split('/').pop(), messages: [] } : { items: [] } }))
    await chat.setSessionScope('draft')
    await router.push('/?project=draft')
    showPage.value = true
    await vi.waitFor(() => expect(root.querySelector('.chat-start-project')).not.toBeNull())
    expect(root.querySelector('.home-stub')).not.toBeNull()
    chat.setDraft('Entwurf für Home')
    await chat.addAttachmentFiles([file('entwurf.wav')])
    await nextTick()
    const input = root.querySelector('.chat-input-dock textarea')
    expect(document.activeElement).not.toBe(input)
    expect(mocks.api.post).not.toHaveBeenCalledWith('/sessions', expect.anything())

    await router.push('/?new=1&project=draft')
    await vi.waitFor(() => expect(root.querySelector('h1')?.textContent).toBe('Neue Session'))
    expect(root.querySelector('.home-stub')).toBeNull()
    expect(root.querySelector('.chat-input-dock textarea')).toBe(input)
    expect(input.value).toBe('Entwurf für Home')
    await router.push('/?project=draft')
    await vi.waitFor(() => expect(root.querySelector('.chat-start-project')).not.toBeNull())

    await router.push('/?session=session-2')
    await vi.waitFor(() => expect(chat.current?.id).toBe('session-2'))
    expect(root.querySelector('.chat-start-project')).toBeNull()
    await router.push('/?project=draft')
    await vi.waitFor(() => expect(root.querySelector('.chat-input-dock textarea')?.value).toBe('Entwurf für Home'))
    expect(chat.activeAttachmentDraft[0].file.name).toBe('entwurf.wav')
  })

  it('removes a draft project with its content only after navigation succeeds', async () => {
    chat.outboxLoaded = true
    mocks.api.get.mockResolvedValue({ data: { items: [] } })
    await chat.setSessionScope('project-1')
    await router.push('/?new=1&project=project-1')
    showPage.value = true
    await vi.waitFor(() => expect(chat.current).toBeNull())
    chat.setDraft('Entwurf mit Anhang')
    chat.addAttachmentFiles([file('mitnehmen.wav')])
    await nextTick()
    const guard = vi.fn(() => false)
    const unblock = router.beforeEach(guard)
    const select = root.querySelector('#draft-project-select')
    select.value = ''
    select.dispatchEvent(new Event('change'))
    await vi.waitFor(() => expect(guard).toHaveBeenCalled())
    await vi.waitFor(() => expect(chat.sessionSettingsPending).toBe(0))
    expect([router.currentRoute.value.query.project, chat.activeDraft, chat.activeAttachmentDraft[0].file.name])
      .toEqual(['project-1', 'Entwurf mit Anhang', 'mitnehmen.wav'])
    unblock()
    select.value = ''
    select.dispatchEvent(new Event('change'))
    await vi.waitFor(() => expect(router.currentRoute.value.query).toEqual({ new: '1' }))
    await vi.waitFor(() => expect(chat.activeDraft).toBe('Entwurf mit Anhang'))
    expect(chat.activeAttachmentDraft[0].file.name).toBe('mitnehmen.wav')
  })

  it('keeps focus through running, idle and new-session agent switches and sends with Enter', async () => {
    chat.selectedSessionId = 'session-1'
    chat.current.agentProfileId = 'agent-a'
    chat.running = true
    chat.runId = 'run-1'
    chat.setDraft('Folgenachricht')
    const profiles = useAgentProfileStore()
    profiles.defaultAgentProfileId = 'agent-a'
    profiles.agents = [{ id: 'agent-a' }, { id: 'agent-b' }]
    await nextTick()
    const input = root.querySelector('.chat-composer__input')
    input.focus()
    const shortcut = (shiftKey = false, options = {}) => {
      const event = new KeyboardEvent('keydown', {
        key: shiftKey ? ':' : '.', code: 'Period', ctrlKey: true, shiftKey,
        bubbles: true, cancelable: true, ...options
      })
      input.dispatchEvent(event)
      window.dispatchEvent(new KeyboardEvent('keyup', { key: options.metaKey ? 'Meta' : 'Control' }))
      return event
    }

    expect(shortcut().defaultPrevented).toBe(true)
    expect(document.activeElement).toBe(input)
    expect(chat.activeAgentProfileId).toBe('agent-b')
    expect(chat.current.agentProfileId).toBe('agent-a')
    expect(shortcut().defaultPrevented).toBe(true)
    expect(chat.activeAgentProfileId).toBe('agent-a')
    shortcut(false, { repeat: true })
    shortcut(false, { isComposing: true })
    expect(chat.activeAgentProfileId).toBe('agent-a')
    expect(shortcut(true).defaultPrevented).toBe(true)
    await nextTick()
    expect(root.querySelector('button[aria-label="Nachricht vormerken"]').dataset.icon).toBe('schedule_send')
    expect(sentMessages).toEqual([])
    shortcut(true, { metaKey: true, ctrlKey: false })
    await nextTick()
    expect(root.querySelector('button[aria-label="Nachricht jetzt senden"]').dataset.icon).toBe('arrow_upward')
    expect(document.activeElement).toBe(input)
    expect(sentMessages).toEqual([])
    document.body.dispatchEvent(new KeyboardEvent('keydown', { code: 'Period', ctrlKey: true, bubbles: true }))
    expect(chat.activeAgentProfileId).toBe('agent-a')

    chat.running = false
    chat.runId = null
    mocks.api.patch.mockReturnValue(new Promise(() => {}))
    await nextTick()
    shortcut()
    await nextTick()
    expect(document.activeElement).toBe(input)
    expect(input.disabled).toBe(false)
    expect(chat.activeAgentProfileId).toBe('agent-b')
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }))
    expect(sentMessages).toEqual([{ content: 'Folgenachricht', options: { interrupt: false } }])

    chat.current = null
    session.value = chat.activeContext
    chat.setDraft('Erste Nachricht')
    mocks.api.post.mockReturnValueOnce(new Promise(() => {}))
    await nextTick()
    shortcut(false, { metaKey: true, ctrlKey: false })
    await nextTick()
    expect([chat.sessionSettingsPending, input.disabled, document.activeElement,
      root.querySelector('button[aria-label="Nachricht senden"]').disabled])
      .toEqual([1, false, input, false])
  })

  it('cycles on each iPadOS Command-period until Command is released', async () => {
    mocks.ipad = true
    chat.selectedSessionId = 'session-1'
    chat.current.agentProfileId = 'agent-a'
    useAgentProfileStore().agents = [{ id: 'agent-a' }, { id: 'agent-b' }]
    await nextTick()
    const input = root.querySelector('.chat-composer__input')
    input.focus()
    const escape = () => {
      input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', code: 'Escape', bubbles: true, cancelable: true }))
      input.dispatchEvent(new KeyboardEvent('keyup', { key: 'Escape', code: 'Escape', bubbles: true }))
      return chat.activeAgentProfileId
    }
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Meta', code: 'MetaLeft', metaKey: true, bubbles: true }))
    const first = escape()
    const second = escape()
    input.dispatchEvent(new KeyboardEvent('keyup', { key: 'Meta', code: 'MetaLeft', bubbles: true }))
    expect([first, second, escape()]).toEqual(['agent-b', 'agent-a', 'agent-a'])
  })

  it('cycles only the template keyboard agents and stays on a manually selected excluded agent', async () => {
    chat.selectedSessionId = 'session-1'
    chat.current.agentProfileId = 'plan'
    chat.current.sessionProfile = { agentIds: ['plan', 'interactive', 'build'], keyboardAgentIds: ['plan', 'build'] }
    useAgentProfileStore().agents = [{ id: 'plan' }, { id: 'interactive' }, { id: 'build' }]
    chat.running = true
    await nextTick()
    const input = root.querySelector('.chat-composer__input')
    const shortcut = () => input.dispatchEvent(new KeyboardEvent('keydown', { code: 'Period', ctrlKey: true, bubbles: true, cancelable: true }))

    shortcut()
    expect(chat.activeAgentProfileId).toBe('build')
    shortcut()
    expect(chat.activeAgentProfileId).toBe('plan')
    await chat.updateActive({ agent_profile_id: 'interactive' }, { draftOnly: true })
    expect(shortcut()).toBe(true)
    expect(chat.activeAgentProfileId).toBe('interactive')
  })

  it.each([false, true])('returns focus to the composer after selecting an agent or send mode (touch=%s)', async (touch) => {
    mocks.touch = touch
    chat.selectedSessionId = 'session-1'
    chat.current.agentProfileId = 'agent-a'
    chat.running = true
    chat.runId = 'run-1'
    chat.setDraft('Weiter schreiben')
    await nextTick()
    const input = root.querySelector('.chat-composer__input')
    const agent = [...root.querySelectorAll('button')].find((item) => item.textContent === 'Agent wechseln')
    agent.focus()
    await click('Agent wechseln')
    expect(chat.activeAgentProfileId).toBe('agent-b')
    expect(document.activeElement).toBe(input)

    await click('Nach dem Lauf senden')
    expect(document.activeElement).toBe(input)
    expect(root.querySelector('button[aria-label="Nachricht vormerken"]')).toBeTruthy()
  })

  it('ignores a second tap on Stop immediately after tapping Send', async () => {
    vi.useFakeTimers()
    chat.setDraft('Neue Anfrage')
    await nextTick()
    await click('Nachricht senden')
    chat.running = true
    await nextTick()

    await vi.advanceTimersByTimeAsync(499)
    await click('Agent-Anfrage stoppen')
    const beforeUnlock = stoppedCount
    await vi.advanceTimersByTimeAsync(1)
    await click('Agent-Anfrage stoppen')
    expect([beforeUnlock, stoppedCount]).toEqual([0, 1])
  })

  it('keeps Stop available alongside sending text or attachment drafts', async () => {
    chat.selectedSessionId = 'session-1'
    chat.running = true
    chat.runId = 'run-1'
    await nextTick()

    expect(root.querySelector('button[aria-label="Agent-Anfrage stoppen"]').dataset.icon).toBe('stop')
    expect(root.querySelector('button[aria-label="Versandart auswählen"]')).toBeNull()
    await click('Agent-Anfrage stoppen')
    expect(stoppedCount).toBe(1)
    expect(sentMessages).toEqual([])

    chat.setDraft('Kurs ändern')
    await nextTick()
    expect(root.querySelector('button[aria-label="Agent-Anfrage stoppen"]')).toBeTruthy()
    expect(root.querySelector('button[aria-label="Nachricht jetzt senden"]').dataset.icon).toBe('arrow_upward')
    expect(root.querySelector('button[aria-label="Versandart auswählen"]')).toBeTruthy()

    chat.setDraft('')
    await nextTick()
    expect(root.querySelector('button[aria-label="Agent-Anfrage stoppen"]')).toBeTruthy()
    expect(root.querySelector('button[aria-label="Versandart auswählen"]')).toBeNull()

    chat.addAttachmentFiles([file('beleg.wav')])
    await nextTick()
    await click('Nachricht jetzt senden')
    expect(sentMessages).toEqual([{ content: '', options: { interrupt: true } }])
    chat.clearAttachmentDraft('session-1')
    chat.setDraft('Kurs ändern')
    await click('Sprachnachricht aufnehmen')
    await nextTick()
    expect(root.querySelector('button[aria-label="Aufnahme beenden und senden"]')).toBeTruthy()
    expect(root.querySelector('button[aria-label="Versandart auswählen"]')).toBeTruthy()
  })

  it('switches the icon-only send button immediately and keeps the selected mode', async () => {
    chat.selectedSessionId = 'session-1'
    chat.running = true
    chat.runId = 'run-1'
    chat.setDraft('Kurs ändern')
    await nextTick()

    const mainButton = () => root.querySelector('button[aria-label="Nachricht jetzt senden"], button[aria-label="Nachricht vormerken"]')
    expect(mainButton().dataset.icon).toBe('arrow_upward')
    expect(mainButton().textContent).toBe('')
    expect(root.querySelector('button[aria-label="Versandart auswählen"]').dataset.icon).toBe('arrow_drop_down')

    await click('Nachricht jetzt senden')
    expect(sentMessages).toEqual([{ content: 'Kurs ändern', options: { interrupt: true } }])

    await click('Nach dem Lauf senden')
    expect(mainButton().dataset.icon).toBe('schedule_send')
    expect(mainButton().textContent).toBe('')
    await click('Nachricht vormerken')
    expect(sentMessages[1]).toEqual({ content: 'Kurs ändern', options: { interrupt: false } })
    expect(mainButton().dataset.icon).toBe('schedule_send')

    await click('Jetzt senden')
    expect(mainButton().dataset.icon).toBe('arrow_upward')
    await click('Nachricht jetzt senden')
    expect(sentMessages[2].options).toEqual({ interrupt: true })
  })

  it.each([['Control', 'ctrlKey'], ['Meta', 'metaKey']])('temporarily queues with %s, Enter or a send click', async (key, modifier) => {
    chat.running = true
    chat.runId = 'run-1'
    chat.setDraft('Später senden')
    await nextTick()
    const input = root.querySelector('.chat-composer__input')
    const press = () => input.dispatchEvent(new KeyboardEvent('keydown', { key, [modifier]: true, bubbles: true }))
    press()
    await nextTick()
    expect(root.querySelector('button[aria-label="Nachricht vormerken"]').dataset.icon).toBe('schedule_send')
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', [modifier]: true, bubbles: true, cancelable: true }))
    await click('Nachricht vormerken')
    expect(sentMessages.map(message => message.options.interrupt)).toEqual([false, false])

    window.dispatchEvent(new KeyboardEvent('keyup', { key }))
    await nextTick()
    expect(root.querySelector('button[aria-label="Nachricht jetzt senden"]').dataset.icon).toBe('arrow_upward')
    const newline = new KeyboardEvent('keydown', { key: 'Enter', shiftKey: true, bubbles: true, cancelable: true })
    input.dispatchEvent(newline)
    expect(newline.defaultPrevented).toBe(false)

    press()
    window.dispatchEvent(new Event('blur'))
    await nextTick()
    const sendButton = root.querySelector('button[aria-label="Nachricht jetzt senden"]')
    sendButton.dispatchEvent(new MouseEvent('pointerdown', { [modifier]: true, bubbles: true }))
    sendButton.click()
    await nextTick()
    expect(sentMessages.at(-1).options.interrupt).toBe(false)
  })

  it('shows a disabled composer during loading and hides it before redirecting a child session', async () => {
    chat.outboxLoaded = true
    chat.drafts.newSession.message = 'Entwurf einer neuen Session'
    let releaseChild
    let releaseRedirect
    const stopGuard = router.beforeEach((to) => to.query.subagent === 'session-1'
      ? new Promise((resolve) => { releaseRedirect = resolve }) : true)
    mocks.api.get.mockImplementation(async (url) => ({ data: url === '/sessions/session-1'
      ? await new Promise((resolve) => { releaseChild = resolve })
      : url === '/sessions/parent' ? { id: 'parent', messages: [] }
        : url.endsWith('/children') ? [] : { items: [] } }))
    showPage.value = true
    await vi.waitFor(() => expect(releaseChild).toBeTypeOf('function'))
    const input = root.querySelector('.chat-composer__input')
    expect(input && { disabled: input.disabled, value: input.value }).toEqual({ disabled: true, value: '' })
    releaseChild({ id: 'session-1', readOnly: true, parentSessionId: 'parent', messages: [] })
    await vi.waitFor(() => expect(releaseRedirect).toBeTypeOf('function'))
    expect(chat.current).toBeNull()
    expect(root.querySelector('.chat-composer')).toBeNull()
    releaseRedirect(true)
    await vi.waitFor(() => expect(router.currentRoute.value.query).toEqual({ session: 'parent', subagent: 'session-1' }))
    await vi.waitFor(() => expect(chat.current?.id).toBe('parent'))
    expect(mocks.api.post.mock.calls.some(([url]) => url.startsWith('/sessions/session-1'))).toBe(false)
    stopGuard()
  })

  it('shows active subagents in the dock after a direct message and preserves their start history', async () => {
    const child = { id: 'child', parentSessionId: 'session-1', spawnedByRunId: 'run-1', spawnedByToolCallId: 'spawn', run: { status: 'running' } }
    const finished = { ...child, id: 'finished', run: { status: 'completed' } }
    const messages = [
      { id: 'user', role: 'user', content: 'Prüfe die Dateien' },
      { id: 'original', role: 'assistant', runId: 'run-1', toolCalls: [{ id: 'spawn', name: 'task', arguments: {} }] },
      { id: 'direct', role: 'user', content: 'Prüfe zuerst die Tests' },
      { id: 'latest', role: 'assistant', content: 'Ich passe die Reihenfolge an.' }
    ]
    chat.outboxLoaded = true
    mocks.api.get.mockImplementation(async (url) => ({ data: url === '/sessions/session-1'
      ? { id: 'session-1', messages }
      : url.endsWith('/children') ? [child, finished] : { items: [] } }))
    showPage.value = true

    await vi.waitFor(() => expect({
      chips: root.querySelector('.chat-transcript-overlay .session-activity__chip')?.getAttribute('aria-label'),
      history: [...root.querySelectorAll('.chat-message--assistant [data-subagents]')].map(node => node.dataset.subagents)
    }).toEqual({ chips: 'Subagenten · 1 aktiv', history: ['child,finished', ''] }))
  })

  it('applies the latest same-session deep link when the session finishes loading', async () => {
    chat.outboxLoaded = true
    let releaseSession
    const openApp = vi.spyOn(useControlCenterStore(), 'openApp').mockResolvedValue()
    mocks.api.get.mockImplementation(async (url) => ({ data: url === '/sessions/session-1'
      ? await new Promise((resolve) => { releaseSession = resolve })
      : url.endsWith('/children') ? [] : { items: [] } }))
    showPage.value = true
    await vi.waitFor(() => expect(releaseSession).toBeTypeOf('function'))
    await router.push('/?session=session-1&message=target&controlCenter=automation')
    releaseSession({ id: 'session-1', messages: [{ id: 'target', role: 'assistant', content: 'Result' }] })

    await vi.waitFor(() => expect([
      root.querySelector('.chat-message--search-target')?.dataset.messageId,
      openApp.mock.calls
    ]).toEqual(['target', [['automation']]]))
  })

  it('keeps the mounted parent composer, draft and session when only the subagent URL changes', async () => {
    chat.outboxLoaded = true
    mocks.api.get.mockImplementation(async (url) => ({ data: url === '/sessions/session-1'
      ? { id: 'session-1', messages: [] }
      : url.endsWith('/children') ? [] : { items: [] } }))
    showPage.value = true
    await vi.waitFor(() => expect(mocks.api.get.mock.calls.some(([url]) => url === '/sessions/session-1')).toBe(true))
    await vi.waitFor(() => expect(chat.current?.id).toBe('session-1'))
    await nextTick()
    const parent = chat.current
    chat.setDraft('Unveränderter Elternentwurf')
    mocks.api.get.mockClear()
    mocks.recorder.cancelRecording.mockClear()
    await router.push('/?session=session-1&subagent=child')
    await router.push('/?session=session-1')
    expect(chat.current).toBe(parent)
    expect(chat.activeDraft).toBe('Unveränderter Elternentwurf')
    expect(mocks.api.get.mock.calls.some(([url]) => url === '/sessions/session-1')).toBe(false)
    expect(mocks.recorder.cancelRecording).not.toHaveBeenCalled()
  })

  it.each(['model', 'disabled', 'loading', 'failed'])('records with unavailable transcription: %s', async (reason) => {
    const settings = useToolSettingsStore()
    if (reason === 'model') useProviderStore().audioTranscriptionModelId = null
    if (reason === 'disabled') settings.transcribeAudioAvailable = false
    if (reason === 'loading') settings.loading = true
    if (reason === 'failed') settings.loadFailed = true
    await click('Sprachnachricht aufnehmen')
    expect(mocks.recorder.startRecording).toHaveBeenCalledOnce()
  })

  it('uses the microphone button to start and finish a compact recording', async () => {
    await click('Sprachnachricht aufnehmen')
    expect(root.querySelector('.composer-recording-status')?.textContent).toContain('0:01')

    await click('Sprachnachricht beenden')
    expect(mocks.recorder.stopRecording).toHaveBeenCalledOnce()
    expect(root.querySelector('.composer-recording-status')).toBeNull()

    stopResolve(file())
    await nextTick()
    await nextTick()
    expect(chat.activeAttachmentDraft[0].voiceMessage).toBe(true)
  })

  it.each([
    ['idle', false, false],
    ['direct', true, false],
    ['queued', true, true]
  ])('finishes and sends the voice recording in %s mode', async (_mode, running, queued) => {
    chat.selectedSessionId = 'session-1'
    chat.running = running
    if (running) chat.runId = 'run-1'
    chat.setDraft('Zusätzlicher Text')
    await nextTick()
    await click('Sprachnachricht aufnehmen')
    if (queued) await click('Nach dem Lauf senden')
    const label = queued ? 'Aufnahme beenden und vormerken' : 'Aufnahme beenden und senden'
    expect(root.querySelector(`button[aria-label="${label}"]`).disabled).toBe(false)

    await click(label)
    expect(mocks.recorder.stopRecording).toHaveBeenCalledOnce()
    expect(stoppedCount).toBe(0)
    expect(sentMessages).toEqual([])
    expect(root.querySelector(`button[aria-label="${label}"]`).disabled).toBe(true)
    stopResolve(file())

    await vi.waitFor(() => expect(sentMessages).toEqual([{
      content: 'Zusätzlicher Text', options: { interrupt: running && !queued }
    }]))
    expect(chat.activeAttachmentDraft[0].voiceMessage).toBe(true)
    expect(chat.getAudioDictation('session-1')).toBeNull()
  })

  it('retains a rejected recording without sending or clearing the text draft', async () => {
    useInstanceLimitsStore().maxAttachmentsPerMessage = 0
    chat.selectedSessionId = 'session-1'
    chat.setDraft('Bleibt erhalten')
    await nextTick()
    await click('Sprachnachricht aufnehmen')
    await click('Aufnahme beenden und senden')
    stopResolve(file('abgewiesen.wav'))

    await vi.waitFor(() => expect(chat.getAudioDictation('session-1')?.files[0].name).toBe('abgewiesen.wav'))
    expect(sentMessages).toEqual([])
    expect(chat.activeDraft).toBe('Bleibt erhalten')
    expect(chat.activeAttachmentDraft).toEqual([])
  })

  it('does not send a finished recording to a newly selected session', async () => {
    chat.selectedSessionId = 'session-1'
    await nextTick()
    await click('Sprachnachricht aufnehmen')
    await click('Aufnahme beenden und senden')
    chat.current = { id: 'session-2' }
    session.value = chat.current
    chat.selectedSessionId = 'session-2'
    await nextTick()
    stopResolve(file('alte-session.wav'))

    await vi.waitFor(() => expect(chat.attachmentDrafts.sessionMessages['session-1']?.[0]?.voiceMessage).toBe(true))
    expect(sentMessages).toEqual([])
    expect(chat.activeAttachmentDraft).toEqual([])
  })

  it.each([
    ['recording', false], ['starting', false], ['finalizing', false], ['recording', true]
  ])('hands off actual route navigation while %s (archived destination: %s)', async (state, archived) => {
    chat.outboxLoaded = true
    const destination = { id: 'session-2', archived, messages: [] }
    if (archived) chat.ensureSessionList().items = [destination]
    mocks.api.get.mockImplementation(async (url) => ({ data: {
      '/sessions/session-1': { id: 'session-1', messages: [] },
      '/sessions/session-2': destination
    }[url] || { items: [] } }))
    showPage.value = true
    await vi.waitFor(() => expect(mocks.api.get.mock.calls.some(([url]) => url === '/sessions/session-1')).toBe(true))
    await vi.waitFor(() => expect(chat.current?.id).toBe('session-1'))
    await nextTick()
    await click('Sprachnachricht aufnehmen')
    if (state === 'starting') {
      mocks.recorder.recording.value = false
      mocks.recorder.starting.value = true
    }
    if (state === 'finalizing') await click('Sprachnachricht beenden')
    mocks.api.get.mockClear()
    await router.push('/?session=session-2')
    await nextTick()
    if (state !== 'starting') {
      expect(mocks.recorder.stopRecording).toHaveBeenCalledOnce()
      expect(chat.current.id).toBe('session-1')
      expect(mocks.api.get.mock.calls.some(([url]) => url === '/sessions/session-2')).toBe(false)
      stopResolve(file())
    }
    await vi.waitFor(() => expect(chat.current?.id).toBe('session-2'))
    expect(chat.activeAttachmentDraft).toEqual([])
    if (state === 'starting') {
      expect(mocks.recorder.cancelRecording).toHaveBeenCalled()
      expect(chat.attachmentDrafts.sessionMessages['session-1']).toBeUndefined()
    } else {
      expect(chat.attachmentDrafts.sessionMessages['session-1'][0].voiceMessage).toBe(true)
    }
  })

  it.each(['delete', 'logout'])('does not retain a late recording after explicit %s', async (action) => {
    await click('Sprachnachricht aufnehmen')
    await click('Sprachnachricht beenden')
    if (action === 'delete') {
      mocks.api.delete.mockResolvedValue({})
      await chat.deleteSession('session-1')
    } else chat.setDraftOwner(null)
    stopResolve(file())
    mocks.onAutoStopped(file('late.wav'))
    await nextTick()
    expect(chat.getAudioDictation('session-1')).toBeNull()
    expect(chat.attachmentDrafts.sessionMessages['session-1']).toBeUndefined()
  })

  it('retains multiple recordings as marked, playable attachments without draft transcription', async () => {
    for (const name of ['eins.wav', 'zwei.wav']) {
      await click('Sprachnachricht aufnehmen')
      await click('Sprachnachricht beenden')
      stopResolve(file(name))
      await nextTick()
      await nextTick()
    }
    expect(chat.activeAttachmentDraft.map((item) => item.voiceMessage)).toEqual([true, true])
    expect(root.querySelectorAll('audio[controls]')).toHaveLength(2)
    expect(root.textContent).toContain('Transkription beim Senden')
    expect(mocks.api.post).not.toHaveBeenCalled()
    await click('eins.wav entfernen')
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:audio')
  })

  it('keeps rejected recordings for download and retry without overwriting earlier recordings', async () => {
    useInstanceLimitsStore().maxAttachmentsPerMessage = 0
    for (const name of ['eins.wav', 'zwei.wav']) {
      await click('Sprachnachricht aufnehmen')
      await click('Sprachnachricht beenden')
      stopResolve(file(name))
      await nextTick()
      await nextTick()
    }
    expect(chat.getAudioDictation('session-1').files).toHaveLength(2)
    const download = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    await click('Herunterladen')
    expect(download).toHaveBeenCalledOnce()
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:audio')
    useInstanceLimitsStore().maxAttachmentsPerMessage = 8
    await click('Anhängen')
    expect(chat.activeAttachmentDraft[0].voiceMessage).toBe(true)
    expect(chat.getAudioDictation('session-1').files.map((item) => item.name)).toEqual(['zwei.wav'])
    download.mockRestore()
  })

  it.each(['session', 'project'])('binds an asynchronous stop to the original %s scope', async (scope) => {
    if (scope === 'project') {
      chat.current = null
      session.value = {}
      chat.sessionsProjectId = 'project-1'
      await nextTick()
    }
    await click('Sprachnachricht aufnehmen')
    await click('Sprachnachricht beenden')
    if (scope === 'project') chat.sessionsProjectId = 'project-2'
    else {
      chat.current = { id: 'session-2' }
      session.value = chat.current
    }
    await nextTick()
    stopResolve(file())
    await nextTick()
    await nextTick()
    const attachments = scope === 'project'
      ? chat.attachmentDrafts.newSessions['project-1']
      : chat.attachmentDrafts.sessionMessages['session-1']
    expect(attachments[0].voiceMessage).toBe(true)
    expect(chat.activeAttachmentDraft).toEqual([])
  })

  it('attaches automatically stopped recordings and preserves late stops after unmount', async () => {
    await click('Sprachnachricht aufnehmen')
    mocks.recorder.recording.value = false
    mocks.onAutoStopped(file('auto.wav'))
    await nextTick()
    expect(chat.activeAttachmentDraft[0].voiceMessage).toBe(true)
    await click('Sprachnachricht aufnehmen')
    await click('Sprachnachricht beenden')
    app.unmount()
    stopResolve(file('late.wav'))
    await nextTick()
    expect(chat.getAudioDictation('session-1').files[0].name).toBe('late.wav')
    mocks.onAutoStopped(file('late-auto.wav'))
    expect(chat.getAudioDictation('session-1').files.map((item) => item.name)).toEqual(['late.wav', 'late-auto.wav'])
  })
})
