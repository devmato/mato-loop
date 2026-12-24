'use strict'

const { app, BrowserWindow, Menu, Tray, Notification, ipcMain, nativeImage, session, dialog, shell, screen, clipboard, systemPreferences } = require('electron')
const fs = require('node:fs')
const path = require('node:path')
const { pathToFileURL } = require('node:url')
const { createHash } = require('node:crypto')
const { originOf, sameOrigin, sessionReference } = require('./server.cjs')
const notifications = require('./notifications.cjs')
const { desktopBrowser } = require('./browser.cjs')
const { setupAgent } = require('./agent.cjs')
const { loginItem } = require('./login.cjs')
const { restoreWindow, saveWindow } = require('./window-state.cjs')
const mac = process.platform === 'darwin' ? require('./macos.cjs') : null

const smoke = !app.isPackaged && process.argv.includes('--smoke-test')
const setup = pathToFileURL(path.join(__dirname, 'connect.html')).href
const logo = path.join(__dirname, 'logo.png')
const macTitleBar = mac
  ? fs.readFileSync(path.join(__dirname, 'mac-titlebar.css'), 'utf8') : null
const config = path.join(app.getPath('userData'), 'desktop.json')
const placement = path.join(app.getPath('userData'), 'window.json')
let window, tray, browser, quitting, failed, server, authenticated, prompted
let menuTabs = []
let microphoneUntil = 0
const notices = new Map()
const testId = Symbol('test')
let noticeGeneration = 0
app.setAppUserModelId(notifications.appId)
app.enableSandbox()

function show() {
  if (!window || window.isDestroyed()) return
  if (window.isMinimized()) window.restore()
  window.show()
  window.focus()
}

function trusted(event, local = false) {
  if (!window || window.isDestroyed() || event.sender !== window.webContents ||
      !event.senderFrame || event.senderFrame !== event.sender.mainFrame) return false
  return local ? event.senderFrame.url === setup : sameOrigin(event.senderFrame.url, server)
}

function closeBanners() {
  noticeGeneration++
  for (const n of notices.values()) n.close()
  notices.clear()
}

function clearNotices() {
  closeBanners()
  microphoneUntil = 0
  if (mac) {
    app.dock.setBadge('')
    menuTabs = []
  }
}

function open(origin, error = false) {
  const previous = window
  if (mac) saveWindow(placement, previous)
  const saved = mac && restoreWindow(placement, screen)
  browser?.close()
  authenticated = false
  clearNotices()
  failed = error
  const partition = origin ? `persist:instance-${createHash('sha256').update(origin).digest('hex')}` : 'setup'
  const profile = session.fromPartition(partition)
  const activeShell = (sender, details) => Boolean(origin && origin === server && authenticated &&
    sender && !sender.isDestroyed() && sender === window?.webContents && sender.isFocused() &&
    details.isMainFrame && sameOrigin(details.requestingUrl, origin) && sameOrigin(sender.getURL(), origin))
  profile.setPermissionCheckHandler((sender, permission, requestingOrigin, details) =>
    permission === 'clipboard-sanitized-write' && sameOrigin(requestingOrigin, origin) && activeShell(sender, details))
  profile.setPermissionRequestHandler((sender, permission, done, details) => {
    if (!activeShell(sender, details)) return done(false)
    if (permission === 'clipboard-sanitized-write') return done(true)
    if (permission !== 'media' || details.mediaTypes?.length !== 1 || details.mediaTypes[0] !== 'audio') return done(false)
    const frame = sender.mainFrame
    const finish = allowed => done(allowed && activeShell(sender, details) && sender.mainFrame === frame)
    if (mac) {
      if (Date.now() > microphoneUntil) return done(false)
      microphoneUntil = 0
      return mac.requestMicrophone(systemPreferences).then(finish, () => done(false))
    }
    dialog.showMessageBox(window, { message: `Mikrofon für ${origin} freigeben?`,
      buttons: ['Abbrechen', 'Einmal erlauben'], defaultId: 0, cancelId: 0 })
      .then(({ response }) => finish(response === 1), () => done(false))
  })
  profile.setDevicePermissionHandler(() => false)
  const win = new BrowserWindow({
    ...(saved?.bounds ?? { width: 1280, height: 840 }), minWidth: 480, minHeight: 420, icon: logo,
    ...(macTitleBar ? { titleBarStyle: 'hidden', trafficLightPosition: { x: 12, y: 14 } } : {}),
    show: previous ? previous.isVisible() : !smoke, title: 'MatoLoop',
    webPreferences: { session: profile, sandbox: true, contextIsolation: true, nodeIntegration: false,
      preload: path.join(__dirname, 'preload.cjs'), navigateOnDragDrop: false }
  })
  window = win
  previous?.destroy()
  if (saved?.maximized) win.maximize()
  const contents = win.webContents
  browser = origin ? desktopBrowser(win, origin) : null
  const allowed = url => origin ? sameOrigin(url, origin) : url === setup
  // Only style the shell, never a site in the Agent's WebContentsViews.
  if (macTitleBar) {
    const syncFullScreen = () => {
      if (allowed(contents.getURL())) contents.send('mac-full-screen', win.isFullScreen())
    }
    win.on('enter-full-screen', syncFullScreen)
    win.on('leave-full-screen', syncFullScreen)
    contents.on('dom-ready', () => {
      if (!allowed(contents.getURL())) return
      void contents.insertCSS(macTitleBar).catch(() => {})
      syncFullScreen()
    })
  }
  if (mac && origin) contents.on('page-title-updated', (_, title) => {
    if (win === window && allowed(contents.getURL())) app.dock.setBadge(mac.unreadBadge(title))
  })
  if (origin) contents.on('did-navigate-in-page', (_event, url, main) => {
    if (win !== window || !main || !authenticated) return
    browser.hideOtherSessions(sessionReference(url, origin)?.id)
    if (mac) updateMenu(origin)
  })
  const navigate = (event, url) => { if (!allowed(url)) event.preventDefault() }
  contents.on('will-navigate', navigate)
  contents.on('will-redirect', navigate)
  contents.setWindowOpenHandler(({ url }) => {
    if (origin && /^https?:\/\//i.test(url)) {
      dialog.showMessageBox(win, { message: 'Link im Standardbrowser öffnen?', detail: url.slice(0, 500),
        buttons: ['Abbrechen', 'Öffnen'], defaultId: 0, cancelId: 0 }).then(({ response }) => {
        if (response === 1 && window === win) shell.openExternal(new URL(url).href).catch(() => {})
      })
    }
    return { action: 'deny' }
  })
  contents.on('did-start-navigation', (_event, _url, inPlace, main) => {
    if (main && !inPlace && win === window) {
      browser?.hide(); clearNotices(); authenticated = false
      if (mac) updateMenu(origin)
    }
  })
  contents.on('render-process-gone', () => { if (win === window && origin && !quitting) open(null, true) })
  win.on('close', event => {
    if (mac && win === window) saveWindow(placement, win)
    if (!quitting && tray && !tray.isDestroyed()) { event.preventDefault(); win.hide() }
  })
  win.on('closed', () => { if (win === window && !quitting) app.quit() })
  updateMenu(origin)
  return win.loadURL(origin || setup).catch(() => {
    if (window !== win || quitting) return
    if (origin) open(null, true)
    else app.exit(1)
  })
}

function currentSession() {
  if (authenticated && window && !window.isDestroyed()) return sessionReference(window.webContents.getURL(), server)
}

function sendCommand(command) {
  if (!window || window.isDestroyed() || !sameOrigin(window.webContents.getURL(), server)) return
  if (command === 'copy-id' || command === 'copy-link') {
    const ref = currentSession()
    if (ref) clipboard.writeText(command === 'copy-id' ? ref.id : ref.link)
    return
  }
  const browserFocused = window.contentView.children.some(view => view.webContents?.isFocused())
  if (!window.isVisible() || window.isMinimized()) show()
  window.webContents.send('mac-command', command, browserFocused)
}

function updateMenu(origin = server) {
  const options = [
    { label: 'MatoLoop öffnen', click: show },
    { label: 'Lokalen Agent einrichten …', enabled: Boolean(authenticated), click: () => {
      show()
      if (authenticated) void setupAgent(window, server)
    } },
    { label: 'Server wechseln …', click: () => { show(); open(null) } }
  ]
  if (app.isPackaged) {
    const login = loginItem(app)
    options.push({ label: 'Bei Anmeldung starten', type: 'checkbox', checked: login.enabled,
      click: item => {
        try { login.set(item.checked) } catch {
          dialog.showErrorBox('MatoLoop', 'Der Autostart konnte nicht geändert werden.')
        }
        updateMenu(origin)
      } })
  }
  const withQuit = [...options, { type: 'separator' }, { label: 'Beenden', accelerator: 'CmdOrCtrl+Q', click: () => app.quit() }]
  tray?.setContextMenu(Menu.buildFromTemplate(withQuit))
  tray?.setToolTip(authenticated ? 'MatoLoop · Angemeldet' : 'MatoLoop')
  Menu.setApplicationMenu(Menu.buildFromTemplate(mac ? mac.macMenu(options, Boolean(origin), sendCommand, menuTabs, Boolean(currentSession())) : [
    { label: 'MatoLoop', submenu: withQuit },
    { label: 'Bearbeiten', submenu: ['undo','redo','cut','copy','paste','selectAll'].map(role => ({ role })) },
    { label: 'Ansicht', submenu: [{ role: 'reload' }, { role: 'togglefullscreen' }] }
  ]))
}

if (mac) ipcMain.on('microphone-intent', event => {
  if (trusted(event) && authenticated && event.sender.isFocused()) microphoneUntil = Date.now() + 30000
})

if (mac) ipcMain.on('mac-tabs', (event, tabs) => {
  if (!trusted(event) || !authenticated || !Array.isArray(tabs) || tabs.length > 32 ||
      !tabs.every(tab => typeof tab?.label === 'string' && tab.label.length <= 160 && typeof tab.active === 'boolean')) return
  menuTabs = tabs.map(({ label, active }) => ({ label: label.replace(/[\x00-\x1f\x7f]/g, ' ').trim() || 'Ohne Titel', active }))
  updateMenu()
})

ipcMain.handle('configuration', event => trusted(event, true) ? { server, failed } : {})
ipcMain.handle('connect-instance', (event, value) => {
  const origin = originOf(value)
  if (!trusted(event, true) || !origin) return false
  if (server !== origin) prompted = false
  server = origin
  try { fs.writeFileSync(config, JSON.stringify({ server, prompted }), { mode: 0o600 }) } catch { return false }
  setImmediate(() => open(origin))
  return true
})
ipcMain.on('identity', (event, active) => {
  if (!trusted(event) || (authenticated && active)) return
  authenticated = active === true
  if (!authenticated) {
    clearNotices()
    browser?.close()
    browser = desktopBrowser(window, server)
  } else if (!prompted) {
    prompted = true
    try { fs.writeFileSync(config, JSON.stringify({ server, prompted }), { mode: 0o600 }) } catch {}
    void setupAgent(window, server, true)
  }
  updateMenu()
})
ipcMain.handle('notice-action', async (event, action) => {
  if (!trusted(event) || !authenticated) return 'unknown'
  if (action !== 'status' && !event.sender.isFocused()) return 'unknown'
  if (action === 'settings') {
    if (!notifications.settingsUrl) return false
    return shell.openExternal(notifications.settingsUrl).then(() => true, () => false)
  }
  if (!['request', 'test', 'status'].includes(action)) return 'unknown'
  if (!mac && !Notification.isSupported()) return 'unavailable'
  const generation = noticeGeneration
  const status = await notifications.permission(action === 'request')
  if (generation !== noticeGeneration || !authenticated || !trusted(event)) return 'unknown'
  if (action !== 'test' || ['denied', 'prompt', 'unavailable', 'unregistered'].includes(status) || (mac && status === 'unknown')) return status
  if (!Notification.isSupported()) return 'unavailable'
  if (!event.sender.isFocused() || notices.has(testId)) return 'busy'
  return new Promise(resolve => {
    const test = new Notification({ title: 'MatoLoop', body: 'Das ist eine Testbenachrichtigung.', icon: logo })
    notices.set(testId, test)
    const finish = result => {
      clearTimeout(timer)
      if (notices.get(testId) === test) notices.delete(testId)
      resolve(result)
    }
    const timer = setTimeout(() => finish('unconfirmed'), 5000)
    test.once('show', () => finish('sent'))
    test.once('failed', () => finish('failed'))
    test.once('close', () => finish('unconfirmed'))
    try { test.show() } catch { finish('failed') }
  })
})

ipcMain.on('close-banners', event => { if (trusted(event)) closeBanners() })

ipcMain.on('notice', async (event, data) => {
  if (!trusted(event) || !authenticated || !data || window.isFocused()) return
  const { id, title, body } = data
  if (![id, title, body].every(v => typeof v === 'string') || !id || id.length > 128 || notices.has(id)) return
  // Never let an incoming event trigger the initial macOS permission prompt.
  const generation = noticeGeneration
  if (mac && !['granted', 'quiet'].includes(await notifications.permission())) return
  if (generation !== noticeGeneration || notices.has(id) || window.isFocused() || !Notification.isSupported()) return
  if (notices.size >= 32) {
    const [old, notice] = notices.entries().next().value
    notices.delete(old)
    notice.close()
  }
  const { buttons, reply, options } = notifications.shortcuts(data.category)
  const notification = new Notification({ title: title.slice(0, 200), body: body.slice(0, 1000), icon: logo, ...options })
  notices.set(id, notification)
  const current = () => generation === noticeGeneration && authenticated && trusted(event)
  async function activate(action, text) {
    if (!action || !current() || notices.get(id) !== notification) return
    notices.delete(id)
    if (action === 'allow_once' || action === 'allow_session' || action === 'deny') {
      // System banners may truncate details. Confirm the full scope like the iOS sheet.
      const { response } = await dialog.showMessageBox({
        message: notifications.labels[action] + '?', detail: `${title}\n\n${body}`,
        buttons: ['Abbrechen', notifications.labels[action], 'Details im Chat'], defaultId: 0, cancelId: 0
      }).catch(() => ({ response: 0 }))
      if (!current() || response === 0) return
      if (response === 2) action = 'open'
    }
    if (action === 'open') show()
    event.sender.send('open-notice', id, action, text)
  }
  notification.on('click', () => { void activate('open') })
  notification.on('action', ({ actionIndex }) => {
    if (Number.isInteger(actionIndex)) void activate(buttons[actionIndex])
  })
  if (reply) notification.on('reply', event => {
    if (typeof event.reply === 'string' && event.reply.trim()) void activate(reply, event.reply)
  })
  const remove = () => { if (notices.get(id) === notification) notices.delete(id) }
  notification.on('close', remove)
  notification.on('failed', remove)
  notification.show()
})
ipcMain.handle('prepare-view', (event, data) => trusted(event) && authenticated && browser.prepare(data))
ipcMain.handle('show-view', (event, data) => trusted(event) && authenticated && window.isVisible() && browser.show(data, currentSession()?.id))
ipcMain.on('hide-view', (event, id) => { if (trusted(event)) browser?.hide(id) })

if (!app.requestSingleInstanceLock()) app.quit()
else {
  app.on('second-instance', show)
  app.on('activate', show)
  app.on('before-quit', () => { quitting = true; browser?.close(); clearNotices() })
  app.whenReady().then(async () => {
    if (smoke) {
      await open(null)
      const contents = window.webContents
      await contents.executeJavaScript('document.forms[0].requestSubmit()')
      await new Promise(resolve => setTimeout(resolve, 300))
      const valid = await contents.executeJavaScript(`!window.matoDesktop && !window.require &&
        document.querySelector('[role=status]').textContent.includes('HTTPS-Adresse')`)
      if (!valid) return app.exit(1)
      server = 'https://test.invalid'
      const profile = session.fromPartition(`persist:instance-${createHash('sha256').update(server).digest('hex')}`)
      profile.protocol.handle('https', () => new Response('<title>Test</title>', { headers: { 'Content-Type': 'text/html' } }))
      await open(server)
      const safe = await window.webContents.executeJavaScript(`typeof window.matoDesktop?.prepareBrowser === 'function'
        && !window.require && !window.matoDesktop.setupAgent`)
      app.exit(safe ? 0 : 1)
      return
    }
    try {
      const saved = JSON.parse(fs.readFileSync(config, 'utf8'))
      server = originOf(saved.server)
      prompted = saved.prompted === true
    } catch { server = null }
    try {
      const icon = mac ? nativeImage.createFromPath(path.join(__dirname, 'TrayTemplate.png'))
        : nativeImage.createFromPath(logo).resize({ width: 20, height: 20 })
      if (mac) icon.setTemplateImage(true)
      tray = new Tray(icon)
      if (!mac) tray.on('click', show)
    } catch { tray = null }
    require('./updates.cjs').initUpdates()
    await open(server)
  }).catch(() => app.exit(1))
}
