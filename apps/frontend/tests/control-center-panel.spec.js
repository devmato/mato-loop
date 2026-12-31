// @vitest-environment jsdom
import { createApp, nextTick } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import { Quasar, QBadge, QBtn, QIcon, QItem, QItemSection, QList, QMenu, QSeparator, QTab, QTabs, QTooltip, ClosePopup, Ripple, Screen } from 'quasar'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))
vi.mock('src/boot/axios', () => ({ api: { get: vi.fn(), post: vi.fn(), patch: vi.fn() } }))
const { confirm } = vi.hoisted(() => ({ confirm: vi.fn() }))
vi.mock('src/composables/confirm', () => ({ useConfirm: () => ({ confirm }) }))
vi.mock('src/app/control-center/apps', async () => {
  const { h } = await import('vue')
  const { controlCenterIntegrationManifest, controlCenterGlobalSectionManifest } = await import('src/app/control-center/manifest')
  const withViews = (items) => items.map((item) => ({
    ...item,
    component: { render: () => h('div', { 'data-app': item.id }, item.label) },
    footerComponent: item.id === 'browser' ? { render: () => h('div', { 'data-footer': 'browser' }) } : null
  }))
  const controlCenterIntegrations = withViews(controlCenterIntegrationManifest)
  const controlCenterGlobalSections = withViews(controlCenterGlobalSectionManifest)
  return {
    controlCenterIntegrations,
    controlCenterGlobalSections,
    controlCenterContentsById: new Map([...controlCenterIntegrations, ...controlCenterGlobalSections].map((item) => [item.id, item]))
  }
})

import ControlCenterPanel from '../src/app/control-center/ControlCenterPanel.vue'
import { useChatStore } from 'src/features/chat/store'
import { useExecutionAgentStore } from 'stores/execution-agents'
import { useControlCenterStore } from '../src/stores/control-center'
import { useApprovalStore } from '../src/stores/approvals'
import { useQuestionStore } from '../src/stores/questions'
import { useInAppNotificationStore } from '../src/stores/in-app-notifications'
import { useTerminalStore } from '../src/stores/terminal'
import { useBrowserStore } from '../src/stores/browser'
import { useMailStore } from '../src/stores/mail'
import { useOneDriveStore } from '../src/stores/onedrive'
import { FakeWebSocket } from './terminal-websocket'
import { api } from 'src/boot/axios'

const components = { QBadge, QBtn, QIcon, QItem, QItemSection, QList, QMenu, QSeparator, QTab, QTabs, QTooltip }
const originalScrollIntoView = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollIntoView')
let app, root, pinia, controlCenter, resizeTabs
let mailAccounts

beforeEach(() => {
  vi.resetAllMocks()
  Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: vi.fn() })
  vi.stubGlobal('innerWidth', 1440)
  pinia = createPinia()
  setActivePinia(pinia)
  controlCenter = useControlCenterStore()
  controlCenter.resetDraft()
  mailAccounts = useMailStore()
  mailAccounts.accountsLoaded = true
  vi.spyOn(useOneDriveStore(), 'fetchAccounts').mockResolvedValue([])
})

it('only shares the selected OneDrive file with its visible session', () => {
  const drive = useOneDriveStore()
  const file = { root: 'onedrive', item_id: 'file', dirty: false }
  drive.activeFile = { sessionId: 'session-one', value: file }
  controlCenter.sessionId = 'session-one'
  controlCenter.activeAppId = 'onedrive'
  controlCenter.pendingReveal = { mode: Screen.lt.md ? 'mobile' : 'desktop' }
  expect(drive.activeFileSnapshot('session-one')).toEqual(file)
  expect(drive.activeFileSnapshot('session-two')).toBeNull()
  controlCenter.activeAppId = 'files'
  expect(drive.activeFileSnapshot('session-one')).toBeNull()
})

afterEach(() => {
  app?.unmount()
  root?.remove()
  if (originalScrollIntoView) Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', originalScrollIntoView)
  else delete HTMLElement.prototype.scrollIntoView
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  expect(api.get).not.toHaveBeenCalled()
  expect(api.post).not.toHaveBeenCalled()
  expect(api.patch).not.toHaveBeenCalled()
})

async function mountPanel(props) {
  root = document.createElement('div')
  document.body.append(root)
  app = createApp(ControlCenterPanel, props)
  app.use(pinia).use(Quasar, { components, directives: { ClosePopup, Ripple } })
  app.component('QResizeObserver', { setup(_props, { emit }) { resizeTabs = width => emit('resize', { width }); return () => null } })
  app.mount(root)
  window.dispatchEvent(new Event('resize'))
  await nextTick()
}

async function draftApp(appId) {
  await controlCenter.save({
    tabs: controlCenter.tabs.some((tab) => tab.appId === appId)
      ? controlCenter.tabs
      : [...controlCenter.tabs, { appId }],
    activeAppId: appId,
    open: true
  })
}

function notificationButton() {
  return root.querySelector('[aria-label^="Benachrichtigungen öffnen"]')
}

describe('control center panel', () => {
  it('restores a sleeping terminal without starting it until requested', async () => {
    const agents = useExecutionAgentStore()
    agents.items = [{ id: 'linux', integrated: true, connected: false, powerState: 'sleeping' }]
    useChatStore().activeContext.preferredExecutionAgentId = 'linux'
    const wake = vi.spyOn(agents, 'wake').mockResolvedValue(null)
    await draftApp('terminal')
    await mountPanel()
    expect(wake).not.toHaveBeenCalled()
    ;[...root.querySelectorAll('button')].find(button => button.textContent.includes('Computer starten')).click()
    expect(wake).toHaveBeenCalledExactlyOnceWith('linux')
  })

  it('requests a desktop size toggle only from the tab bar background', async () => {
    await draftApp('browser')
    const onToggleMaximized = vi.fn()
    await mountPanel({ maximizable: true, onToggleMaximized })

    for (const selector of ['.control-center__tabs', '.control-center__tab-scroll']) {
      root.querySelector(selector).dispatchEvent(new MouseEvent('dblclick', { bubbles: true }))
    }
    expect(onToggleMaximized).toHaveBeenCalledTimes(2)

    for (const selector of ['.app-closable-tab__label', '.control-center__tab-add .q-icon', '.control-center__resize .q-icon']) {
      root.querySelector(selector).dispatchEvent(new MouseEvent('dblclick', { bubbles: true }))
    }
    expect(onToggleMaximized).toHaveBeenCalledTimes(2)
  })

  it('does not request a size toggle from the mobile tab bar', async () => {
    const onToggleMaximized = vi.fn()
    await mountPanel({ onToggleMaximized })

    root.querySelector('.control-center__tab-scroll').dispatchEvent(new MouseEvent('dblclick', { bubbles: true }))
    expect(onToggleMaximized).not.toHaveBeenCalled()
  })

  it('discovers mail accounts when opening the panel, not before', async () => {
    mailAccounts.accountsLoaded = false
    api.get.mockResolvedValue({ data: [{ id: 'mail-1' }] })
    try {
      await mountPanel()
      await vi.waitFor(() => expect(mailAccounts.accounts.map(account => account.id)).toEqual(['mail-1']))
    } finally {
      api.get.mockClear()
    }
  })

  it('refreshes OneDrive accounts when reopening the panel after changing permissions', async () => {
    const oneDrive = useOneDriveStore()
    oneDrive.accountsLoaded = true
    await mountPanel()
    expect(oneDrive.fetchAccounts).toHaveBeenCalledOnce()
  })

  it('shows the Browser footer only while its viewer is connected', async () => {
    controlCenter.syncSession({ id: 'session-1', controlCenter: { tabs: [{ appId: 'browser' }], activeAppId: 'browser', open: true } })
    const browser = useBrowserStore()
    await mountPanel()
    expect(root.querySelector('[aria-label="App-Informationen und Steuerelemente"]')).toBeNull()
    Object.assign(browser, {
      sessionId: 'session-1', displayedSessionId: 'session-1', status: 'open', viewStatus: 'open'
    })
    await nextTick()
    expect(root.querySelector('[data-footer="browser"]')).not.toBeNull()
  })

  it('closes an app without confirmation', async () => {
    await draftApp('terminal')
    confirm.mockResolvedValueOnce(false)
    await mountPanel()
    root.querySelector('#control-center-tab-terminal').parentElement.querySelector('.app-closable-tab__close').click()
    await nextTick()
    expect(root.querySelector('#control-center-tab-terminal')).toBeNull()
  })

  it.each([false, true])('only removes the Browser after confirmation (%s)', async (accepted) => {
    controlCenter.syncSession({ id: 'session-1', controlCenter: { tabs: [{ appId: 'browser' }], activeAppId: 'browser' } })
    confirm.mockResolvedValueOnce(accepted)
    const remove = vi.spyOn(controlCenter, 'removeIntegration').mockResolvedValue()
    await mountPanel()
    root.querySelector('[aria-label="Browser aus Session entfernen"]').click()
    await nextTick()
    expect(confirm).toHaveBeenCalledExactlyOnceWith(expect.stringContaining('Tabs und Webseiten-Anmeldungen dieses Chats werden dauerhaft gelöscht'),
      'Browser aus Session entfernen?', { okLabel: 'Entfernen' })
    expect(remove.mock.calls).toEqual(accepted ? [['browser']] : [])
  })

  it.each([false, true])('preserves a OneDrive draft unless tab removal is confirmed (%s)', async (accepted) => {
    controlCenter.syncSession({ id: 'session-1', controlCenter: { tabs: [{ appId: 'onedrive' }], activeAppId: 'onedrive' } })
    const drive = useOneDriveStore()
    drive.drafts['session-1'] = { editorText: 'Entwurf' }
    confirm.mockResolvedValueOnce(accepted)
    const remove = vi.spyOn(controlCenter, 'removeIntegration').mockResolvedValue()
    await mountPanel()
    root.querySelector('#control-center-tab-onedrive').parentElement.querySelector('.app-closable-tab__close').click()
    await vi.waitFor(() => expect(confirm).toHaveBeenCalledOnce())
    await nextTick()
    expect([remove.mock.calls.length, drive.hasDirtyDraft('session-1')]).toEqual(accepted ? [1, false] : [0, true])
  })

  it.each(['success', 'failure'])('never closes the current session shell after an older tab save settles (%s)', async (outcome) => {
    vi.stubGlobal('WebSocket', FakeWebSocket)
    const terminal = useTerminalStore()
    terminal.connect({ sessionId: 'session-1', agentId: 'agent-1' })
    const old = FakeWebSocket.instances.at(-1)
    old.open()
    old.snapshot()
    controlCenter.syncSession({ id: 'session-1', controlCenter: { tabs: [{ appId: 'terminal' }] } })
    let finish, fail
    vi.spyOn(controlCenter, 'removeIntegration').mockImplementationOnce(() => new Promise((resolve, reject) => {
      finish = resolve
      fail = reject
    }))
    await mountPanel()
    root.querySelector('#control-center-tab-terminal').parentElement.querySelector('.app-closable-tab__close').click()
    await nextTick()
    terminal.connect({ sessionId: 'session-2', agentId: 'agent-1' })
    const current = FakeWebSocket.instances.at(-1)
    current.open()
    current.snapshot()
    controlCenter.syncSession({ id: 'session-2', controlCenter: { tabs: [{ appId: 'terminal' }] } })
    if (outcome === 'success') finish({ tabs: [] })
    else fail(new Error('save failed'))
    await nextTick()
    expect(terminal.socket).toBe(current)
    expect(terminal.ready).toBe(true)
    expect(current.close).not.toHaveBeenCalled()
    expect(current.send).not.toHaveBeenCalled()
    expect(old.send).not.toHaveBeenCalled()
    terminal.release()
  })

  it('counts only unread notices even when approvals and questions remain pending', async () => {
    const approvals = useApprovalStore()
    const questions = useQuestionStore()
    const notifications = useInAppNotificationStore()
    approvals.pending = [{ id: 'approval' }]
    questions.pending = [{ id: 'question' }]
    notifications.unreadCount = 3
    await mountPanel()

    const button = notificationButton()
    expect(button.querySelector('.app-unread-dot')?.getAttribute('aria-hidden')).toBe('true')
    expect(button.getAttribute('aria-label')).toBe('Benachrichtigungen öffnen, 3 ungelesen')

    notifications.unreadCount = 0
    await nextTick()
    expect(button.querySelector('.app-unread-dot')).toBeNull()
    expect(button.getAttribute('aria-label')).toBe('Benachrichtigungen öffnen, 0 ungelesen')
    expect(approvals.pending).toHaveLength(1)
    expect(questions.pending).toHaveLength(1)

  })

  it.each(['files', 'file-viewer'])('keeps %s mounted but hidden while global notifications are shown', async (appId) => {
    if (appId === 'file-viewer') {
      await controlCenter.openFile({ scope: 'session', rootIdentity: 'draft', path: 'notes.md' })
    } else {
      await draftApp(appId)
    }
    const activeTabId = controlCenter.activeAppId
    await mountPanel()
    await vi.waitFor(() => expect(root.querySelector(`[data-app="${appId}"]`)).not.toBeNull())
    const content = root.querySelector(`[data-app="${appId}"]`)
    expect(content.style.display).not.toBe('none')
    expect(root.querySelector('[data-app="notifications"]')).toBeNull()

    notificationButton().click()
    await vi.waitFor(() => expect(root.querySelector('[data-app="notifications"]')).not.toBeNull())
    const notifications = root.querySelector('[data-app="notifications"]')
    expect(controlCenter.activeGlobalSectionId).toBe('notifications')
    expect(controlCenter.activeAppId).toBe(activeTabId)
    expect(root.querySelector(`[data-app="${appId}"]`)).toBe(content)
    expect(content.style.display).toBe('none')
    expect(notifications.style.display).not.toBe('none')

    vi.spyOn(controlCenter, 'activate').mockImplementation(async (tabId) => {
      controlCenter.activeGlobalSectionId = null
      controlCenter.activeAppId = tabId
    })
    root.querySelector(`[id="control-center-tab-${activeTabId}"]`).click()
    await nextTick()
    expect(controlCenter.activeGlobalSectionId).toBeNull()
    expect(controlCenter.activeContentId).toBe(activeTabId)
    expect(root.querySelector(`[data-app="${appId}"]`)).toBe(content)
    expect(content.style.display).not.toBe('none')
    expect(notifications.style.display).toBe('none')
  })

  it('closes the draft with the panel close button', async () => {
    await controlCenter.setOpen(true)
    await mountPanel()
    const close = root.querySelector('[aria-label="Control Center schließen"]')
    close.click()
    await nextTick()
    expect(controlCenter.open).toBe(false)
  })

  it('navigates shared tab shells without consuming close-button keys or selecting on focus', async () => {
    await draftApp('agent-coding')
    await draftApp('mail')
    await mountPanel()
    const tabs = [...root.querySelectorAll('.app-closable-tab__tab')]
    expect(tabs).toHaveLength(3)
    tabs[0].focus()

    for (const [key, index] of [['ArrowLeft', 0], ['ArrowRight', 1], ['End', 2], ['ArrowRight', 2], ['ArrowLeft', 1], ['Home', 0]]) {
      const event = new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true })
      document.activeElement.dispatchEvent(event)
      await nextTick()
      expect(event.defaultPrevented).toBe(true)
      expect(document.activeElement).toBe(tabs[index])
      expect(controlCenter.activeAppId).toBe('mail')
    }

    const close = tabs[0].parentElement.querySelector('.app-closable-tab__close')
    expect(tabs[0].contains(close)).toBe(false)
    close.focus()
    for (const key of ['ArrowRight', 'Home', 'End']) {
      const event = new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true })
      close.dispatchEvent(event)
      await nextTick()
      expect(event.defaultPrevented).toBe(false)
      expect(document.activeElement).toBe(close)
    }
    expect(controlCenter.tabs).toHaveLength(4)
  })

  it('forwards drag events and drop markers on the shared shell without selecting it', async () => {
    await draftApp('mail')
    const reorder = vi.spyOn(controlCenter, 'reorderIntegration').mockResolvedValue()
    await mountPanel()
    const source = root.querySelector('#control-center-tab-files').parentElement
    const target = root.querySelector('#control-center-tab-mail').parentElement
    expect(source.draggable).toBe(true)
    expect(target.classList.contains('app-closable-tab--active')).toBe(true)
    vi.spyOn(target, 'getBoundingClientRect').mockReturnValue({ left: 0, width: 240 })
    const dataTransfer = { setData: vi.fn() }
    const drag = (element, type, clientX = 0) => element.dispatchEvent(Object.assign(
      new Event(type, { bubbles: true, cancelable: true }), { dataTransfer, clientX }
    ))
    drag(source, 'dragstart')
    expect(dataTransfer.setData).toHaveBeenCalledWith('text/plain', 'files')
    await nextTick()
    expect(source.classList.contains('control-center__tab--dragging')).toBe(true)
    drag(target, 'dragover', 10)
    await nextTick()
    expect(target.classList.contains('control-center__tab--drop-before')).toBe(true)
    drag(target, 'dragover', 230)
    await nextTick()
    expect(target.classList.contains('control-center__tab--drop-before')).toBe(false)
    expect(target.classList.contains('control-center__tab--drop-after')).toBe(true)
    drag(target, 'drop', 230)
    await nextTick()
    expect(reorder).toHaveBeenCalledExactlyOnceWith('files', 'mail', true)
    expect(source.classList.contains('control-center__tab--dragging')).toBe(false)
    expect(target.classList.contains('control-center__tab--drop-after')).toBe(false)
    expect(controlCenter.activeAppId).toBe('mail')
  })

  it('reveals a hidden tab selected through the overflow menu in a narrow panel', async () => {
    await draftApp('agent-coding')
    await draftApp('files')
    await controlCenter.openApp('notifications')
    await mountPanel()
    resizeTabs(200)
    await nextTick()

    expect(root.querySelector('#control-center-tab-agent-coding')).toBeNull()
    root.querySelector('[aria-label="Geöffnete Tabs anzeigen, 1 ausgeblendet"]').click()
    await vi.waitFor(() => expect(document.querySelector('.q-menu')).not.toBeNull())
    const item = [...document.querySelectorAll('.q-menu .q-item')].find((item) => item.textContent.includes('Agent-Coding'))
    expect(item).toBeDefined()
    vi.spyOn(controlCenter, 'activate').mockImplementation(async (tabId) => {
      controlCenter.activeGlobalSectionId = null
      controlCenter.activeAppId = tabId
    })
    item.click()
    await nextTick()
    expect(controlCenter.activeAppId).toBe('agent-coding')
    expect(controlCenter.activeGlobalSectionId).toBeNull()
    expect(root.querySelector('#control-center-tab-agent-coding').getAttribute('aria-selected')).toBe('true')
  })
})
