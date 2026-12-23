'use strict'

const { app, BrowserWindow, Menu, Tray, Notification, ipcMain, nativeImage, session, dialog, shell } = require('electron')
const fs = require('node:fs')
const path = require('node:path')
const { pathToFileURL } = require('node:url')
const { createHash } = require('node:crypto')
const { originOf, sameOrigin } = require('./server.cjs')
const { desktopBrowser } = require('./browser.cjs')
const { setupAgent } = require('./agent.cjs')
const { loginItem } = require('./login.cjs')

const smoke = !app.isPackaged && process.argv.includes('--smoke-test')
const setup = pathToFileURL(path.join(__dirname, 'connect.html')).href
const logo = path.join(__dirname, 'logo.png')
const macTitleBar = process.platform === 'darwin'
  ? fs.readFileSync(path.join(__dirname, 'mac-titlebar.css'), 'utf8') : null
const config = path.join(app.getPath('userData'), 'desktop.json')
let window, tray, browser, quitting, failed, server, authenticated, prompted
const notices = new Map()
app.setAppUserModelId('com.devmato.matoloop.desktop')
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

function clearNotices() {
  for (const n of notices.values()) n.close()
  notices.clear()
}

function open(origin, error = false) {
  const previous = window
  browser?.close()
  authenticated = false
  clearNotices()
  failed = error
  const partition = origin ? `persist:instance-${createHash('sha256').update(origin).digest('hex')}` : 'setup'
  const profile = session.fromPartition(partition)
  // Keep the existing voice chat usable without automatically granting media access.
  const audio = (contents, permission, details) => Boolean(origin && permission === 'media' &&
    contents === window?.webContents && sameOrigin(contents.getURL(), origin) &&
    details.isMainFrame && details.mediaTypes?.length === 1 && details.mediaTypes[0] === 'audio')
  profile.setPermissionCheckHandler(() => false)
  profile.setPermissionRequestHandler((contents, permission, done, details) => {
    if (!audio(contents, permission, details)) return done(false)
    dialog.showMessageBox(window, { message: `Mikrofon für ${origin} freigeben?`,
      buttons: ['Abbrechen', 'Einmal erlauben'], defaultId: 0, cancelId: 0 })
      .then(({ response }) => done(response === 1 && audio(contents, permission, details)), () => done(false))
  })
  profile.setDevicePermissionHandler(() => false)
  const win = new BrowserWindow({
    width: 1280, height: 840, minWidth: 480, minHeight: 420, icon: logo,
    ...(macTitleBar ? { titleBarStyle: 'hidden', trafficLightPosition: { x: 12, y: 14 } } : {}),
    show: previous ? previous.isVisible() : !smoke, title: 'MatoLoop',
    webPreferences: { session: profile, sandbox: true, contextIsolation: true, nodeIntegration: false,
      preload: path.join(__dirname, 'preload.cjs'), navigateOnDragDrop: false }
  })
  window = win
  previous?.destroy()
  const contents = win.webContents
  browser = origin ? desktopBrowser(win, origin) : null
  const allowed = url => origin ? sameOrigin(url, origin) : url === setup
  // Only style the shell, never a site in the Agent's WebContentsViews.
  if (macTitleBar) contents.on('dom-ready', () => {
    if (allowed(contents.getURL())) void contents.insertCSS(macTitleBar).catch(() => {})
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
    if (main && !inPlace && win === window) { browser?.hide(); clearNotices(); authenticated = false }
  })
  contents.on('render-process-gone', () => { if (win === window && origin && !quitting) open(null, true) })
  win.on('close', event => {
    if (!quitting && tray && !tray.isDestroyed()) { event.preventDefault(); win.hide() }
  })
  win.on('closed', () => { if (win === window && !quitting) app.quit() })
  updateMenu()
  return win.loadURL(origin || setup).catch(() => {
    if (window !== win || quitting) return
    if (origin) open(null, true)
    else app.exit(1)
  })
}

function updateMenu() {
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
        updateMenu()
      } })
  }
  options.push({ type: 'separator' }, { label: 'Beenden', accelerator: 'CmdOrCtrl+Q', click: () => app.quit() })
  tray?.setContextMenu(Menu.buildFromTemplate(options))
  tray?.setToolTip(authenticated ? 'MatoLoop · Angemeldet' : 'MatoLoop')
  Menu.setApplicationMenu(Menu.buildFromTemplate([
    { label: 'MatoLoop', submenu: options },
    { label: 'Bearbeiten', submenu: ['undo','redo','cut','copy','paste','selectAll'].map(role => ({ role })) },
    { label: 'Ansicht', submenu: [{ role: 'reload' }, { role: 'togglefullscreen' }] }
  ]))
}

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
ipcMain.on('notice', (event, data) => {
  if (!trusted(event) || !authenticated || !Notification.isSupported() || !data) return
  const { id, title, body } = data
  if (![id, title, body].every(v => typeof v === 'string') || !id || id.length > 128 || notices.has(id)) return
  if (notices.size >= 32) {
    const [old, notice] = notices.entries().next().value
    notices.delete(old)
    notice.close()
  }
  const notification = new Notification({ title: title.slice(0, 200), body: body.slice(0, 1000), icon: logo })
  notices.set(id, notification)
  notification.on('click', () => {
    if (notices.get(id) !== notification || !authenticated || !sameOrigin(window.webContents.getURL(), server)) return
    show()
    window.webContents.send('open-notice', id)
  })
  const remove = () => { if (notices.get(id) === notification) notices.delete(id) }
  notification.on('close', remove)
  notification.on('failed', remove)
  notification.show()
})
ipcMain.handle('prepare-view', (event, data) => trusted(event) && authenticated && browser.prepare(data))
ipcMain.handle('show-view', (event, data) => trusted(event) && authenticated && window.isVisible() && browser.show(data))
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
      tray = new Tray(nativeImage.createFromPath(logo).resize({ width: 20, height: 20 }))
      tray.on('click', show)
    } catch { tray = null }
    require('./updates.cjs').initUpdates()
    await open(server)
  }).catch(() => app.exit(1))
}
