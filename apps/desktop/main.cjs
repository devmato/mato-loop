'use strict'

const { app, BrowserWindow, Menu, Tray, Notification, ipcMain, nativeImage, session, dialog, shell, screen, clipboard, systemPreferences, powerMonitor } = require('electron')
const fs = require('node:fs')
const path = require('node:path')
const { pathToFileURL } = require('node:url')
const { originOf, sameOrigin, sessionReference, instancePartition, linkTarget } = require('./server.cjs')
const notifications = require('./notifications.cjs')
const { frontend, shellPage, instanceSocket } = require('./frontend.cjs')
const { checkUpdates, scheduleUpdate, download, verifyInstaller } = require('./updates.cjs')
const { desktopBrowser } = require('./browser.cjs')
const { setupAgent } = require('./agent.cjs')
const { externalLogin, externalLoginTarget } = require('./external-login.cjs')
const { desktopSetup, useSetupProfile, prepareUpdate } = require('./setup.cjs')
const { loginItem } = require('./login.cjs')
const { restoreWindow, saveWindow } = require('./window-state.cjs')
const mac = process.platform === 'darwin' ? require('./macos.cjs') : null

const smoke = !app.isPackaged && process.argv.includes('--smoke-test')
const bundled = app.isPackaged || smoke
const isClient = bundled ? shellPage : sameOrigin
const setup = pathToFileURL(path.join(__dirname, 'connect.html')).href
const logo = path.join(__dirname, 'logo.png')
const macTitleBar = mac
  ? fs.readFileSync(path.join(__dirname, 'mac-titlebar.css'), 'utf8') : null
const managed = app.isPackaged && desktopSetup()
if (managed) useSetupProfile(app, managed)
const config = path.join(app.getPath('userData'), 'desktop.json')
const placement = path.join(app.getPath('userData'), 'window.json')
let window, tray, browser, quitting, failed, server, authenticated, prompted
let presenceClientId, isSuspended
let menuTabs = []
let microphoneUntil = 0
const notices = new Map()
const testId = Symbol('test')
let noticeGeneration = 0
const bundledProfiles = new WeakSet()
let updateOffer = null, updateCheck = 0, updating = false
let updateTiming = {}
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
  return local ? event.senderFrame.url === setup : isClient(event.senderFrame.url, server)
}

function closeBanners() {
  noticeGeneration++
  for (const n of notices.values()) n.close()
  notices.clear()
}

function closePreviews() {
  for (const child of window.getChildWindows()) {
    if (child.webContents.session === window.webContents.session) child.destroy()
  }
}

function clearNotices() {
  clearTimeout(updateTiming.timer)
  updateTiming = {}
  updateCheck++
  updateOffer?.setup?.cancel()
  updateOffer = null
  closeBanners()
  microphoneUntil = 0
  if (mac) {
    app.dock.setBadge('')
    menuTabs = []
  }
}

function instanceSession(origin) {
  const profile = session.fromPartition(instancePartition(origin, bundled))
  if (bundled && !bundledProfiles.has(profile)) {
    const root = smoke ? path.join(__dirname, '../frontend/dist/spa') : path.join(process.resourcesPath, 'frontend')
    const api = smoke ? () => Response.json({ authenticated: false }) : profile.fetch.bind(profile)
    const pdfRoot = smoke ? path.join(__dirname, 'node_modules/pdfjs-dist') : path.join(process.resourcesPath, 'pdfjs')
    profile.protocol.handle('https', frontend(origin, root, api, pdfRoot))
    profile.webRequest.onBeforeRequest({ urls: ['wss://*/*', 'ws://*/*'] }, ({ url }, done) => {
      done({ cancel: !instanceSocket(url, origin) })
    })
    bundledProfiles.add(profile)
  }
  return profile
}

function open(origin, error = false) {
  const previous = window
  if (mac) saveWindow(placement, previous)
  const saved = mac && restoreWindow(placement, screen)
  browser?.close()
  authenticated = false
  clearNotices()
  failed = error
  const profile = origin ? instanceSession(origin) : session.fromPartition('setup')
  const activeShell = (sender, details) => Boolean(origin && origin === server && authenticated &&
    sender && !sender.isDestroyed() && sender === window?.webContents && sender.isFocused() &&
    details.isMainFrame && sameOrigin(details.requestingUrl, origin) && isClient(sender.getURL(), origin))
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
      additionalArguments: bundled && origin ? ['--matoloop-bundled'] : [],
      preload: path.join(__dirname, 'preload.cjs'), navigateOnDragDrop: false }
  })
  window = win
  previous?.destroy()
  if (saved?.maximized) win.maximize()
  const contents = win.webContents
  browser = origin ? desktopBrowser(win, origin) : null
  const allowed = url => origin ? isClient(url, origin) : url === setup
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
  contents.on('will-navigate', (event, url) => {
    const target = origin && externalLoginTarget(url, origin)
    if (!target) return navigate(event, url)
    // Identity providers run in a separate window; the shell never follows API redirects.
    event.preventDefault()
    if (win === window && allowed(contents.getURL())) void signInExternally(win, origin, target)
  })
  contents.on('will-redirect', navigate)
  contents.setWindowOpenHandler(({ url }) => {
    if (origin && window === win && allowed(contents.getURL())) {
      openLink(win, origin, url).catch(() => {
        if (window === win && !win.isDestroyed()) dialog.showMessageBox(win, {
          type: 'error', message: 'Der Link konnte nicht geöffnet werden.'
        })
      })
    }
    return { action: 'deny' }
  })
  contents.on('did-start-navigation', (_event, _url, inPlace, main) => {
    if (main && !inPlace && win === window) {
      browser?.hide(); clearNotices(); closePreviews(); authenticated = false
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

async function openLink(win, origin, url) {
  const target = linkTarget(url, origin)
  if (!target) throw Error('Unsupported link')
  if (target === 'browser' || target === 'mail') {
    const { response } = await dialog.showMessageBox(win, {
      message: target === 'mail' ? 'Link im E-Mail-Programm öffnen?' : 'Link im Standardbrowser öffnen?',
      detail: url.split(/[?#]/)[0].slice(0, 500), buttons: ['Abbrechen', 'Öffnen'], defaultId: 0, cancelId: 0
    })
    if (response === 1 && win === window && !win.isDestroyed()) await shell.openExternal(new URL(url).href)
    return
  }
  // Keep authenticated previews in the instance partition, never in the OS browser.
  if (!authenticated || !bundled) throw Error('Preview unavailable')
  const preview = new BrowserWindow({ parent: win, show: false, width: 960, height: 760,
    webPreferences: { session: win.webContents.session, sandbox: true, contextIsolation: true,
      nodeIntegration: false, javascript: target === 'print' || target === 'pdf', navigateOnDragDrop: false } })
  preview.removeMenu()
  preview.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))
  preview.webContents.on('will-navigate', event => event.preventDefault())
  preview.webContents.on('will-redirect', event => event.preventDefault())
  try {
    const href = target === 'pdf' ? `${origin}/pdf-preview.html?src=${encodeURIComponent(url)}` : url
    await preview.loadURL(href)
    if (!preview.isDestroyed()) preview.show()
  } catch (error) {
    if (preview.isDestroyed()) return
    preview.destroy()
    throw error
  }
}

async function signInExternally(win, origin, target) {
  const current = () => !quitting && win === window && !win.isDestroyed() && server === origin
  const route = await externalLogin(win, origin, win.webContents.session, target, current)
  if (route && current()) win.loadURL(origin + route).catch(() => {})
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
function scheduleUpdateCheck(revision) {
  if (app.isPackaged && authenticated) scheduleUpdate(updateTiming, checkDesktopUpdate, revision)
}
ipcMain.on('desktop-online', (event, revision) => {
  if (trusted(event)) scheduleUpdateCheck(revision)
})

async function checkDesktopUpdate(win = window) {
  const active = () => !quitting && authenticated && window === win && win && !win.isDestroyed() &&
    isClient(win.webContents.getURL(), server)
  if (!app.isPackaged || !active() || (updating && updateOffer) || updateOffer?.target.action === 'restart') return
  const check = ++updateCheck
  const current = managed && desktopSetup()
  const result = managed && !current ? {} : await checkUpdates(win.webContents.session, server, current)
    .catch(() => ({ retry: true }))
  if (!active() || check !== updateCheck) return
  const { offer } = result
  if (offer && offer.target.revision === updateOffer?.target.revision && offer.sha512 === updateOffer.sha512) return result
  updateOffer?.setup?.cancel()
  updateOffer = offer
  win.webContents.send('desktop-update', offer?.target ?? null)
  return result
}

// Only the main process selects the verified asset. Never open a renderer-supplied URL.
ipcMain.handle('desktop-update-action', async (event, revision, action) => {
  const offer = updateOffer
  const active = () => !quitting && offer === updateOffer && authenticated && trusted(event)
  if (!app.isPackaged || updating || !offer || !active() ||
      revision !== offer.target.revision || action !== offer.target.action) return false
  updating = true
  updateCheck++
  try {
    if (action === 'manual') await shell.openExternal(offer.url)
    else if (action === 'download' || action === 'setup') {
      if (action === 'setup') {
        const current = managed && desktopSetup()
        if (!current || current.origin !== server || current.mode === 'checkout') return { error: 'state' }
        if (current.mode === 'auto' && process.platform !== 'win32' && (await dialog.showMessageBox(window, {
          message: `MatoLoop Desktop auf ${offer.target.version} aktualisieren?`,
          detail: 'Falls kein GitHub-Paket verfügbar ist, wird die App jetzt und bei künftigen Updates lokal aus den offiziellen Quellen gebaut.',
          buttons: ['Abbrechen', 'Update vorbereiten'], defaultId: 1, cancelId: 0
        })).response !== 1) return null
        if (!active()) return false
        offer.setup = await prepareUpdate(current, revision)
      } else offer.updater = await download(offer)
      if (!active()) { offer.setup?.cancel(); return false }
      offer.target.action = 'restart'
      event.sender.send('desktop-update', offer.target)
    } else if (action === 'restart') {
      await (offer.setup ? offer.setup.verify() : verifyInstaller(offer))
      if (!active()) { offer.setup?.cancel(); return false }
      if (offer.setup) {
        await offer.setup.activate()
        updateOffer = null
        app.quit()
        return true
      }
      offer.updater.once('error', () => updateFallback(offer))
      offer.updater.quitAndInstall(false, true)
      return offer.target.action === 'restart'
    } else return false
    return true
  } catch (error) {
    if (action !== 'manual') updateFallback(offer)
    return { error: error.updatePhase || action }
  } finally { updating = false }
})

function updateFallback(offer) {
  if (offer !== updateOffer) return
  offer.setup?.cancel()
  offer.setup = null
  offer.target.action = offer.url ? 'manual' : 'setup'
  window.webContents.send('desktop-update', offer.target)
}

function powerChanged(suspended) {
  if (!authenticated || !window || window.isDestroyed() || !isClient(window.webContents.getURL(), server)) return
  const contents = window.webContents
  if (suspended && presenceClientId) {
    // The renderer may freeze before it receives the suspend event.
    void contents.session.fetch(`${server}/api/notifications/presence`, {
      method: 'PUT', credentials: 'include', redirect: 'error', bypassCustomProtocolHandlers: true,
      headers: { 'Content-Type': 'application/json' }, signal: AbortSignal.timeout(5000),
      body: JSON.stringify({ clientId: presenceClientId, sessionId: null, active: false, pushSeconds: 0 })
    }).catch(() => {})
  }
  contents.send('presence-suspended', suspended)
}

ipcMain.on('identity', (event, active, clientId) => {
  if (!trusted(event) || (authenticated && active)) return
  authenticated = active === true
  presenceClientId = authenticated && typeof clientId === 'string' && /^[a-f0-9-]{36}$/.test(clientId) ? clientId : null
  if (authenticated) event.sender.send('presence-suspended', isSuspended())
  if (!authenticated) {
    clearNotices()
    closePreviews()
    browser?.close()
    browser = desktopBrowser(window, server)
  } else if (!prompted) {
    prompted = true
    try { fs.writeFileSync(config, JSON.stringify({ server, prompted }), { mode: 0o600 }) } catch {}
    const win = window
    void setupAgent(win, server, true).then(() => { if (win === window) scheduleUpdateCheck() })
  } else scheduleUpdateCheck()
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
  function activate(action, text) {
    if (!action || !current() || notices.get(id) !== notification) return
    notices.delete(id)
    // Do not accept decisions from a locked desktop or an unknown lock state.
    if (action !== 'open' && !['active', 'idle'].includes(powerMonitor.getSystemIdleState(1))) action = 'open'
    if (action === 'open') show()
    event.sender.send('open-notice', id, action, text)
  }
  notification.on('click', () => activate('open'))
  notification.on('action', ({ actionIndex }) => {
    if (Number.isInteger(actionIndex)) activate(buttons[actionIndex])
  })
  if (reply) notification.on('reply', event => {
    if (typeof event.reply === 'string' && event.reply.trim()) activate(reply, event.reply)
  })
  const remove = () => { if (notices.get(id) === notification) notices.delete(id) }
  notification.on('close', details => {
    // A timed-out Windows banner is still clickable in Action Center.
    if (details?.reason !== 'timedOut') remove()
  })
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
    isSuspended = notifications.monitorPresence(powerMonitor, powerChanged)
    if (smoke) {
      await open(null)
      const contents = window.webContents
      await contents.executeJavaScript('document.forms[0].requestSubmit()')
      await new Promise(resolve => setTimeout(resolve, 300))
      const valid = await contents.executeJavaScript(`!window.matoDesktop && !window.require &&
        document.querySelector('[role=status]').textContent.includes('HTTPS-Adresse')`)
      if (!valid) return app.exit(1)
      server = 'https://test.invalid'
      await open(server)
      const safe = await window.webContents.executeJavaScript(`(async () => {
        for (let i = 0; i < 100 && !document.querySelector('input[type=password]'); i++) {
          await new Promise(resolve => setTimeout(resolve, 100))
        }
        return location.pathname === '/login' && !!document.querySelector('input[type=password]')
          && typeof window.matoDesktop?.prepareBrowser === 'function' && !window.require && !window.matoDesktop.setupAgent
          && typeof window.matoDesktop.hintUpdate === 'function'
      })()`)
      app.exit(safe ? 0 : 1)
      return
    }
    try {
      const saved = JSON.parse(fs.readFileSync(config, 'utf8'))
      server = originOf(saved.server)
      prompted = saved.prompted === true
    } catch (error) { server = error.code === 'ENOENT' && managed ? managed.origin : null }
    try {
      const icon = mac ? nativeImage.createFromPath(path.join(__dirname, 'TrayTemplate.png'))
        : nativeImage.createFromPath(logo).resize({ width: 20, height: 20 })
      if (mac) icon.setTemplateImage(true)
      tray = new Tray(icon)
      if (!mac) tray.on('click', show)
    } catch { tray = null }
    if (app.isPackaged) {
      setInterval(scheduleUpdateCheck, 15 * 60 * 1000).unref()
      powerMonitor.on('resume', () => scheduleUpdateCheck())
    }
    await open(server)
  }).catch(() => app.exit(1))
}
