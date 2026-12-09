// @vitest-environment jsdom
import { createApp, nextTick } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import { Quasar, QBtn, QCardActions, QIcon, QInput, QItem, QItemLabel, QItemSection, QList, QScrollArea, QSeparator, QToolbar, QToolbarTitle, Ripple } from 'quasar'
import { afterEach, expect, it, vi } from 'vitest'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))
vi.mock('src/boot/axios', () => ({ api: { get: vi.fn() } }))
vi.mock('src/composables/confirm', () => ({ useConfirm: () => ({ confirm: vi.fn().mockResolvedValue(false) }) }))
vi.mock('src/features/files/components/PdfViewerPanel.vue', () => ({ default: { template: '<div />' } }))
vi.mock('src/shared/ui/AppSelect.vue', () => ({ default: { template: '<div />' } }))

import OneDriveApp from '../src/features/onedrive/OneDriveApp.vue'
import { useOneDriveStore } from '../src/stores/onedrive'
import { useControlCenterStore } from '../src/stores/control-center'
import { useChatStore } from '../src/features/chat/store'

let app
let root
afterEach(() => {
  app?.unmount()
  root?.remove()
  vi.restoreAllMocks()
})

it('restores a draft after closing the panel and locks editing during a send', async () => {
  const pinia = createPinia()
  setActivePinia(pinia)
  const drive = useOneDriveStore()
  const controlCenter = useControlCenterStore()
  const chat = useChatStore()
  const folder = { id: 'folder', name: 'Ordner', path: '/Ordner', isFolder: true }
  const item = { id: 'file', name: 'text.txt', path: '/Ordner/text.txt', etag: 'etag', size: 5 }
  drive.accounts = [{ id: 'account', name: 'Konto', config: { write_files: true } }]
  drive.accountsLoaded = true
  drive.drafts['session-1'] = {
    accountId: 'account', item, folders: [folder], editorText: 'Entwurf',
    originalText: 'Original', preserveCrlf: true
  }
  vi.spyOn(drive, 'fetchAccounts').mockResolvedValue(drive.accounts)
  vi.spyOn(drive, 'fetchRoots').mockResolvedValue([folder])
  vi.spyOn(drive, 'fetchItems').mockResolvedValue({ items: [item] })
  controlCenter.sessionId = 'session-1'
  chat.current = { id: 'session-1', messages: [] }
  chat.outboxLoaded = true
  root = document.createElement('div')
  document.body.append(root)
  const mount = () => {
    app = createApp(OneDriveApp).use(pinia).use(Quasar, {
      components: { QBtn, QCardActions, QIcon, QInput, QItem, QItemLabel, QItemSection, QList, QScrollArea, QSeparator, QToolbar, QToolbarTitle },
      directives: { Ripple }
    })
    app.mount(root)
  }
  mount()
  await vi.waitFor(() => expect(root.querySelector('textarea')?.value).toBe('Entwurf'))
  root.querySelector('textarea').value = 'Änderung'
  root.querySelector('textarea').dispatchEvent(new Event('input', { bubbles: true }))
  await nextTick()
  app.unmount()
  mount()
  await vi.waitFor(() => expect(root.querySelector('textarea')?.value).toBe('Änderung'))
  chat.outboxSaving = true
  await nextTick()
  const locked = root.querySelector('textarea').readOnly
  chat.outboxSaving = false
  await nextTick()
  expect([locked, root.querySelector('textarea').readOnly, drive.drafts['session-1'].originalText, drive.drafts['session-1'].preserveCrlf])
    .toEqual([true, false, 'Original', true])
})

it('does not replace another session’s draft when a previous save finishes', async () => {
  const pinia = createPinia()
  setActivePinia(pinia)
  const drive = useOneDriveStore()
  const controlCenter = useControlCenterStore()
  const chat = useChatStore()
  const folder = { id: 'folder', name: 'Ordner', path: '/Ordner', isFolder: true }
  const item = { id: 'file', name: 'text.txt', path: '/Ordner/text.txt', etag: 'etag', size: 5 }
  drive.accounts = [{ id: 'account', name: 'Konto', config: { write_files: true } }]
  drive.accountsLoaded = true
  for (const [session, text] of [['session-1', 'Erster Entwurf'], ['session-2', 'Zweiter Entwurf']]) {
    drive.drafts[session] = { accountId: 'account', item, folders: [folder], editorText: text, originalText: 'Original' }
  }
  vi.spyOn(drive, 'fetchAccounts').mockResolvedValue(drive.accounts)
  vi.spyOn(drive, 'fetchRoots').mockResolvedValue([folder])
  vi.spyOn(drive, 'fetchItems').mockResolvedValue({ items: [item] })
  let finish
  vi.spyOn(drive, 'replace').mockImplementation(() => new Promise(resolve => { finish = resolve }))
  controlCenter.sessionId = 'session-1'
  chat.current = { id: 'session-1', messages: [] }
  chat.outboxLoaded = true
  root = document.createElement('div')
  document.body.append(root)
  app = createApp(OneDriveApp).use(pinia).use(Quasar, {
    components: { QBtn, QCardActions, QIcon, QInput, QItem, QItemLabel, QItemSection, QList, QScrollArea, QSeparator, QToolbar, QToolbarTitle },
    directives: { Ripple }
  })
  app.mount(root)
  await vi.waitFor(() => expect(root.querySelector('textarea')?.value).toBe('Erster Entwurf'))
  ;[...root.querySelectorAll('button')].find(button => button.textContent.includes('Speichern')).click()
  await vi.waitFor(() => expect(finish).toBeTypeOf('function'))
  chat.current = { id: 'session-2', messages: [] }
  controlCenter.sessionId = 'session-2'
  await vi.waitFor(() => expect(root.querySelector('textarea')?.value).toBe('Zweiter Entwurf'))
  finish({ ...item, etag: 'new-etag' })
  await nextTick()
  expect(drive.drafts['session-2'].editorText).toBe('Zweiter Entwurf')
})
