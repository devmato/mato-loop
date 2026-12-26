// @vitest-environment jsdom
import { createApp, h, nextTick, reactive } from 'vue'
import { createPinia } from 'pinia'
import { afterEach, expect, it, vi } from 'vitest'
import ChatFiles from '../src/features/chat/components/ChatFiles.vue'
import { supportedAttachments, toolOutputAttachments } from '../src/features/files/attachments'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))

vi.mock('src/features/files/components/FileViewerPanel.vue', () => ({ default: {
  props: ['image', 'model', 'pdf'],
  render() { return h('div', {
    'data-preview-url': this.image?.url || this.model?.url || this.pdf?.url,
    'data-download-url': this.image?.downloadUrl || this.model?.downloadUrl || this.pdf?.downloadUrl
  }) }
} }))

const url = '/api/sessions/550e8400-e29b-41d4-a716-446655440000/messages/550e8400-e29b-41d4-a716-446655440001/attachments/550e8400-e29b-41d4-a716-446655440002'
const { get, confirm } = vi.hoisted(() => ({ get: vi.fn(), confirm: vi.fn() }))
vi.mock('src/boot/axios', () => ({ api: { get } }))
vi.mock('src/composables/confirm', () => ({ useConfirm: () => ({ confirm }) }))
let app
function mount(props) {
  const root = document.createElement('div')
  document.body.append(root)
  app = createApp({ render: () => h(ChatFiles, props) }).use(createPinia())
  for (const name of ['QIcon', 'QDialog', 'QCard', 'QBtn']) {
    app.component(name, { render() { return h('div', this.$attrs, this.$slots.default?.()) } })
  }
  app.mount(root)
  return root
}
afterEach(() => {
  app?.unmount()
  document.body.replaceChildren()
  get.mockReset()
  confirm.mockReset()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

it.each(['audio/ogg', 'audio/mpeg', 'audio/webm', 'audio/mp4'])(
  'offers WAV even when %s is unsupported and keeps the original download', (mimeType) => {
    vi.spyOn(HTMLMediaElement.prototype, 'canPlayType').mockImplementation((type) => type === 'audio/wav' ? 'probably' : '')
    const attachment = {
      id: 'audio', kind: 'audio', url, mimeType,
      playbackUrl: `${url}?playback=true`, playbackMimeType: 'audio/wav'
    }
    const root = mount({ attachments: [attachment] })
    expect([...root.querySelectorAll('audio source')].map((source) => [source.getAttribute('src'), source.type])).toEqual([
      [url, mimeType], [`${url}?playback=true`, 'audio/wav']
    ])
    expect(root.querySelector('[icon="download"]').getAttribute('href')).toBe(url)
    for (const playbackUrl of ['https://evil.example/audio.wav', `${url}?playback=true&path=secret`, url.replace('002', '003') + '?playback=true']) {
      expect(supportedAttachments([{ ...attachment, playbackUrl }])[0].audioSources).toEqual([{ src: url, type: mimeType }])
    }
  }
)

it('plays and downloads generated MP4 results from the internal attachment URL', () => {
  vi.spyOn(HTMLMediaElement.prototype, 'canPlayType').mockImplementation(type => type === 'video/mp4' ? 'maybe' : '')
  const attachments = toolOutputAttachments({ name: 'generate_video' }, [{
    id: 'clip', kind: 'video', filename: 'clip.mp4', mimeType: 'video/mp4', presentation: 'result', url
  }])
  const root = mount({ attachments })
  expect(root.querySelector('video[controls] source').getAttribute('src')).toBe(url)
  expect(root.querySelector('[download="clip.mp4"]').getAttribute('href')).toBe(url)
})

it('previews a queued SVG without document navigation and releases its URL on unmount', async () => {
  const createObjectURL = vi.fn(() => 'blob:local-image')
  const revokeObjectURL = vi.fn()
  vi.stubGlobal('URL', { createObjectURL, revokeObjectURL })
  const root = mount({ attachments: [{
    id: 'local', kind: 'image', file: new File(['<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'], 'foto.svg', { type: 'image/svg+xml' })
  }] })
  await nextTick()
  const preview = root.querySelector('img')?.getAttribute('src')
  const navigation = root.querySelector('[target="_blank"]')
  app.unmount()
  app = null
  expect([preview, navigation, revokeObjectURL.mock.calls]).toEqual(['blob:local-image', null, [['blob:local-image']]])
})

it('updates an open local preview to the accepted attachment URL', async () => {
  vi.stubGlobal('URL', { createObjectURL: () => 'blob:preview', revokeObjectURL: vi.fn() })
  const props = reactive({ attachments: [{
    id: 'local', kind: 'image', file: new File(['image'], 'photo.png', { type: 'image/png' })
  }] })
  const root = mount(props)
  root.querySelector('[icon="visibility"]').click()
  await nextTick()
  props.attachments = [{ id: 'accepted', kind: 'image', mimeType: 'image/png', url }]
  await nextTick()
  expect(root.querySelector('[data-download-url]')?.getAttribute('data-download-url')).toBe(url)
})

it.each(['photo.png', 'model.stl', 'model.off', 'manual.pdf'])('opens provided %s in the shared viewer', async (filename) => {
  const sessionId = '550e8400-e29b-41d4-a716-446655440000'
  const downloadUrl = `/api/workspace/files/provided/${sessionId}/550e8400-e29b-41d4-a716-446655440001/0/download`
  const root = mount({ actions: [{
    operation: 'provide', kind: 'file', root: 'session', rootIdentity: sessionId,
    path: filename, filename, sizeBytes: 12, downloadUrl
  }] })
  root.querySelector('[icon="visibility"]').click()
  await nextTick()
  const viewer = root.querySelector('[data-preview-url]')
  expect([viewer?.getAttribute('data-preview-url'), viewer?.getAttribute('data-download-url')])
    .toEqual([downloadUrl.replace(/download$/, 'content'), downloadUrl])
})

it('opens an unmarked HTML file through the existing file target even with auto-open enabled', () => {
  const sessionId = '550e8400-e29b-41d4-a716-446655440000'
  const openFile = vi.fn()
  const root = mount({ autoOpenInteractive: true, onOpenFile: openFile, actions: [{
    operation: 'provide', kind: 'file', root: 'session', rootIdentity: sessionId,
    path: 'report.html', filename: 'report.html', sizeBytes: 12,
    fileId: '550e8400-e29b-41d4-a716-446655440002', fileRevision: 1,
    downloadUrl: `/api/workspace/files/provided/${sessionId}/550e8400-e29b-41d4-a716-446655440001/0/download`
  }] })
  root.querySelector('[icon="visibility"]').click()
  expect([root.querySelector('[aria-expanded]'), openFile.mock.calls[0][0].path]).toEqual([null, 'report.html'])
})

function htmlAction() {
  const sessionId = '550e8400-e29b-41d4-a716-446655440000'
  return {
    operation: 'provide', kind: 'file', root: 'session', rootIdentity: sessionId,
    path: 'report.html', filename: 'report.html', sizeBytes: 16,
    fileId: '550e8400-e29b-41d4-a716-446655440002', fileRevision: 2, presentation: 'interactive',
    downloadUrl: `/api/workspace/files/provided/${sessionId}/550e8400-e29b-41d4-a716-446655440001/0/download`
  }
}

it('shows a placeholder before confirmation and renders the published HTML without a file row', async () => {
  get.mockResolvedValueOnce({ data: { kind: 'text', content: '<p>Version 2</p>' } })
  const root = mount({ actions: [htmlAction()], autoOpenInteractive: true, warnInteractive: true })
  confirm.mockResolvedValueOnce(false).mockResolvedValueOnce(true)
  const start = () => root.querySelector('[label="Starten"]').click()
  expect(root.textContent).toContain('Interaktive Vorschau')
  expect([root.querySelector('iframe'), get.mock.calls.length]).toEqual([null, 0])
  start()
  await nextTick()
  expect([root.querySelector('iframe'), get.mock.calls.length]).toEqual([null, 0])
  start()
  await vi.waitFor(() => expect(root.querySelector('iframe')).not.toBeNull())
  expect(root.querySelector('iframe').getAttribute('srcdoc')).toContain('<p>Version 2</p>')
  expect(root.querySelector('.chat-files__row, [download]')).toBeNull()
})

it('sends the published HTML only on the initial load of the bundled desktop sandbox', async () => {
  vi.stubGlobal('matoDesktop', { bundled: true })
  get.mockResolvedValueOnce({ data: { kind: 'text', content: '<button>Tab</button>' } })
  confirm.mockResolvedValueOnce(true)
  const root = mount({ actions: [htmlAction()] })
  root.querySelector('[label="Starten"]').click()
  await vi.waitFor(() => expect(root.querySelector('iframe')).not.toBeNull())
  const frame = root.querySelector('iframe[src="/html-preview.html"][sandbox="allow-scripts"]:not([srcdoc])')
  const send = vi.spyOn(frame.contentWindow, 'postMessage').mockImplementation(() => {})
  frame.dispatchEvent(new Event('load'))
  frame.dispatchEvent(new Event('load'))
  expect(send.mock.calls).toEqual([[{ type: 'matoloop:html-preview', html: expect.stringContaining('<button>Tab</button>') }, '*']])
})

it('shows an unavailable state without falling back when the published HTML revision is missing', async () => {
  const action = htmlAction()
  get.mockRejectedValueOnce({ response: { status: 404 } })
  confirm.mockResolvedValueOnce(true)
  const root = mount({ actions: [action] })
  root.querySelector('[label="Starten"]').click()
  await vi.waitFor(() => expect(root.querySelector('[role="alert"]')?.textContent).toMatch(/Dateiversion ist nicht mehr verfügbar/))
  expect(get.mock.calls.map(([url, { params }]) => [url, params.file_id])).toEqual([
    ['/workspace/files/revisions/2/preview', action.fileId]
  ])
})

it('auto-opens an interactive preview only when visible', async () => {
  let reportVisibility
  vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
  vi.stubGlobal('IntersectionObserver', class {
    constructor(callback) { reportVisibility = callback }
    observe() {}
    disconnect() {}
  })
  get.mockResolvedValue({ data: { kind: 'text', content: '<p>Auto opened</p>' } })
  const root = mount({ autoOpenInteractive: true, warnInteractive: false, actions: [htmlAction()] })
  await nextTick()
  expect(get).not.toHaveBeenCalled()
  reportVisibility([{ isIntersecting: true, intersectionRatio: 1 }])
  await vi.waitFor(() => expect(root.querySelector('iframe')).not.toBeNull())
  expect(confirm).not.toHaveBeenCalled()
})
