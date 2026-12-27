'use strict'

const { contextBridge, ipcRenderer } = require('electron')

if (process.isMainFrame && process.platform === 'darwin') {
  ipcRenderer.on('mac-full-screen', (_, active) => {
    document.documentElement.toggleAttribute('data-mac-fullscreen', active)
  })
}

if (process.isMainFrame && location.protocol === 'https:') {
  window.addEventListener('online', event => { if (event.isTrusted) ipcRenderer.send('desktop-online') })
  const presenceClientId = crypto.randomUUID()
  let suspended = false
  ipcRenderer.on('presence-suspended', (_, value) => {
    suspended = value
    window.dispatchEvent(new CustomEvent('matoloop:presence-suspended', { detail: suspended }))
  })
  // The initial auth check may finish before Vue has mounted its notice area.
  let offer, onUpdate
  ipcRenderer.on('desktop-update', (_, target) => {
    offer = target
    onUpdate?.(offer)
  })
  const mac = process.platform === 'darwin'
  let noticeIntent
  function noticeAction(action) {
    if (action !== 'status') {
      if (noticeIntent !== action || !navigator.userActivation.isActive) return Promise.resolve('unknown')
      noticeIntent = undefined
    }
    return ipcRenderer.invoke('notice-action', action)
  }
  function noticeClick(event) {
    if (!event.isTrusted || (event.type === 'keyup' && !['Enter', ' '].includes(event.key))) return
    const target = event.target.closest?.('.notification-center-app [data-desktop-notices], .notification-center-app [aria-label="Push-Benachrichtigungen aktivieren"]')
    if (!target || target.matches(':disabled, [aria-disabled="true"], [aria-checked="true"]')) return
    noticeIntent = target.dataset.desktopNotices || 'request'
    setTimeout(() => { noticeIntent = undefined }, 0)
    // Older servers only save the switch locally.
    if (mac && !target.hasAttribute('data-desktop-notices')) void noticeAction('request').catch(() => {})
  }
  document.addEventListener('click', noticeClick, true)
  document.addEventListener('keyup', noticeClick, true)
  // The OS grant applies to the whole app. Require a fresh action in the isolated
  // shell for each recording, including when switching to another server.
  if (mac) document.addEventListener('click', event => {
    if (event.isTrusted && event.target.closest?.('button[data-microphone-start], button[aria-label="Sprachnachricht aufnehmen"], button[aria-label="Sprachmodus starten"]')) {
      ipcRenderer.send('microphone-intent')
    }
  }, true)
  let sessions, selectSession, browserFocus = false, previous = '', scheduled = false
  const browserStrip = () => [...document.querySelectorAll('.browser-app [aria-label="Webseiten"]')]
    .find(el => el.checkVisibility())
  function refreshTabs() {
    if (scheduled) return
    scheduled = true
    requestAnimationFrame(() => {
      scheduled = false
      const browser = (browserFocus || document.activeElement?.closest('.browser-app')) && browserStrip()
      const strip = browser || document.querySelector('.session-tabs')
      // Older servers only expose the rendered tabs. Website tabs are never truncated in count.
      const tabs = !browser && sessions ? sessions : [...strip?.querySelectorAll('.app-closable-tab__tab') || []].map(el => ({
        label: el.getAttribute('aria-label') || el.textContent,
        active: el.closest('.app-closable-tab').classList.contains('app-closable-tab--active')
      }))
      const labels = tabs.map(({ label, active }) => ({ label: String(label || 'Ohne Titel').slice(0, 160), active: active === true }))
      const value = JSON.stringify(labels)
      if (value !== previous) { previous = value; ipcRenderer.send('mac-tabs', labels) }
    })
  }
  if (mac) {
    ipcRenderer.on('mac-browser-focus', (_, focused) => { browserFocus = focused; refreshTabs() })
    document.addEventListener('focusin', refreshTabs)
    document.addEventListener('focusout', refreshTabs)
    window.addEventListener('DOMContentLoaded', () => {
      const selector = '.session-tabs, .browser-app [aria-label="Webseiten"]'
      new MutationObserver(records => {
        if (records.some(r => r.target.closest?.(selector) || [...r.addedNodes, ...r.removedNodes]
          .some(n => n.matches?.(selector) || n.querySelector?.(selector)))) refreshTabs()
      }).observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['aria-label', 'aria-selected'] })
      refreshTabs()
    })
  }

  // Use the same controls as the user, including navigation guards and tab locks.
  // Never send a selector, URL or native event object into the page.
  if (mac) ipcRenderer.on('mac-command', (_, command, nativeBrowser) => {
    const shell = document.querySelector('.app-shell')
    if (!shell || document.querySelector('.q-dialog, .q-menu')) return
    if (command === 'new') return shell.querySelector('.drawer-navigation button[aria-label="Neue Session"]')?.click()
    if (command === 'sidebar') {
      const toggle = shell.querySelector('#app-navigation-toggle') || shell.querySelector('.drawer-toolbar button[aria-label="Navigation schließen"]')
      return toggle?.click()
    }
    if (command === 'settings') {
      shell.querySelector('#user-menu-trigger')?.click()
      requestAnimationFrame(() => document.querySelector('.app-user-popup a[href="/settings"]')?.click())
      return
    }

    const focused = document.activeElement
    const browser = nativeBrowser || browserFocus || focused?.closest('.browser-app')
    // A Control Center app is not a session tab. Closing it can remove it from the session.
    if (command === 'close' && !browser && focused?.closest('#control-center-panel')) return
    if (!browser && selectSession && Number.isInteger(command)) {
      const tab = sessions[command - 1]
      if (tab) void selectSession(tab.key)
      return
    }
    const strip = browser ? browserStrip() : shell.querySelector('.session-tabs')
    if (!strip) return
    const tab = command === 'close'
      ? strip.querySelector('.app-closable-tab--active .app-closable-tab__close')
      : strip.querySelectorAll('.app-closable-tab__tab')[command - 1]
    if (tab && !tab.matches(':disabled, [aria-disabled="true"]')) tab.click()
  })

  contextBridge.exposeInMainWorld('matoDesktop', {
    presenceClientId,
    bundled: process.argv.includes('--matoloop-bundled'),
    isSuspended: () => suspended,
    ...(mac ? { nativeMicrophone: true } : {}),
    ...(mac ? { setSessionTabs(tabs, select) {
      sessions = tabs.slice(0, 20)
      selectSession = select
      refreshTabs()
    } } : {}),
    setAuthenticated(active) {
      if (active !== true) offer = null
      ipcRenderer.send('identity', active === true, presenceClientId)
      if (mac) {
        previous = ''
        if (active) refreshTabs()
        else { sessions = selectSession = undefined; browserFocus = false }
      }
    },
    notificationStatus: () => noticeAction('status'),
    requestNotifications: () => noticeAction('request'),
    testNotification: () => noticeAction('test'),
    ...(['darwin', 'win32'].includes(process.platform) ? { openNotificationSettings: () => noticeAction('settings') } : {}),
    notify: ({ id, title, body, category }) => ipcRenderer.send('notice', { id, title, body, category }),
    closeBanners: () => ipcRenderer.send('close-banners'),
    hintUpdate(revision) {
      if (typeof revision === 'string' && /^[0-9a-f]{40}$/.test(revision)) ipcRenderer.send('desktop-online', revision)
    },
    onUpdate(callback) {
      onUpdate = callback
      if (offer) callback(offer)
      return () => { if (onUpdate === callback) onUpdate = null }
    },
    applyUpdate: (revision, action) => navigator.userActivation.isActive &&
      ipcRenderer.invoke('desktop-update-action', revision, action),
    onNotificationClick(callback) {
      const receive = (_, id, action, text) => callback(id, action, text)
      ipcRenderer.on('open-notice', receive)
      return () => ipcRenderer.off('open-notice', receive)
    },
    prepareBrowser: ({ sessionId, agentId }) => ipcRenderer.invoke('prepare-view', { sessionId, agentId }),
    showBrowser: ({ nativeView, tabId, inputEpoch, x, y, width, height }) =>
      ipcRenderer.invoke('show-view', { nativeView, tabId, inputEpoch, x, y, width, height }),
    hideBrowser: id => ipcRenderer.send('hide-view', id)
  })
} else if (process.isMainFrame && location.protocol === 'file:') {
  window.addEventListener('DOMContentLoaded', () => {
    const form = document.querySelector('form')
    const input = form.elements.server
    const status = document.querySelector('[role=status]')
    ipcRenderer.invoke('configuration').then(({ server, failed }) => {
      input.value = server || ''
      if (failed) status.textContent = 'Verbindung fehlgeschlagen. Prüfe Adresse, Netzwerk und Zertifikat.'
    })
    form.addEventListener('submit', async event => {
      event.preventDefault()
      status.textContent = 'Verbindung wird hergestellt …'
      if (!await ipcRenderer.invoke('connect-instance', input.value)) {
        status.textContent = 'Gib eine gültige HTTPS-Adresse ohne Pfad und Zugangsdaten ein.'
      }
    })
  })
}
