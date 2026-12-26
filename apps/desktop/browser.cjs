'use strict'

const { randomUUID, randomBytes, createHash } = require('node:crypto')
const { homedir } = require('node:os')
const { join, isAbsolute, basename } = require('node:path')
const fs = require('node:fs')
const { once } = require('node:events')
const { setTimeout: delay } = require('node:timers/promises')

const uuid = /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/i
const loopback = '127.0.0.1'
const allowed = url => url === 'about:blank' || /^https?:\/\//i.test(url)

// Only page-scoped domains are delegated to the debugger of this exact WebContents.
// Never forward browser, target discovery, cross-context storage or IPC commands.
function pageCommand(method, params) {
  if (method === 'Page.navigate') return allowed(params.url)
  if (method === 'Target.setAutoAttach') return params.flatten === true
  if (method.startsWith('Network.')) return !/Cookie|Cache|Browser/.test(method) || method === 'Network.setCacheDisabled'
  return /^(Accessibility|DOM|CSS|Runtime|Input|Log|Emulation|Performance|Fetch|IO)\./.test(method) ||
    /^Page\.(enable|disable|addScriptToEvaluateOnNewDocument|removeScriptToEvaluateOnNewDocument|getFrameTree|getLayoutMetrics|getNavigationHistory|navigateToHistoryEntry|bringToFront|captureScreenshot|setInterceptFileChooserDialog|handleJavaScriptDialog|setLifecycleEventsEnabled|stopLoading|reload|startScreencast|stopScreencast|screencastFrameAck|createIsolatedWorld|printToPDF|setBypassCSP)$/.test(method)
}

async function captureHiddenPage(contents) {
  // Before the first frame Electron can reject for a missing surface or return an empty image.
  let failure
  for (const wait of [0, 50, 150]) {
    if (wait) {
      // Reapply the preference to the loaded widget so Electron paints it while hidden.
      contents.backgroundThrottling = false
      await delay(wait)
    }
    try {
      const image = await contents.capturePage(undefined, { stayHidden: true })
      if (!image.isEmpty()) return image
      failure = new Error('Empty browser screenshot')
    } catch (error) {
      if (error.message !== 'Current display surface not available for capture') throw error
      failure = error
    }
  }
  throw failure
}

// Playwright expects a browser-level CDP connection. Provide one virtual browser per
// worker rather than exposing the Electron debugging endpoint (including the PWA).
function attachWorker(socket, parent, proof, onClose) {
  const { WebContentsView, session } = require('electron')
  const key = randomUUID()
  const profile = session.fromPartition(`chat-${key}`)
  profile.setPermissionCheckHandler(() => false)
  profile.setPermissionRequestHandler((_contents, _permission, reply) => reply(false))
  profile.setDevicePermissionHandler(() => false)
  profile.webRequest.onBeforeRequest((details, done) => {
    const web = /^(https?|wss?|blob|data|about):/.test(details.url)
    done({ cancel: !web || (details.resourceType === 'mainFrame' && !allowed(details.url)) })
  })
  let downloadPath
  const downloads = new Map()
  const pages = new Map()
  const roots = new Set()
  const views = new Map()
  let current = null
  let locked = true
  let blocked = true
  let closed = false
  let shield
  let geometry = { width: 1280, height: 800 }
  const send = data => { if (socket.readyState === 1) socket.send(JSON.stringify(data)) }
  const emit = (method, params, sessionId) => send({ method, params, sessionId })
  // Use only Playwright's private, disposable artifacts directory. The worker
  // retains its existing staging, ownership checks and download publication.
  const download = (event, item, contents) => {
    const target = [...pages].find(([, page]) => page.view.webContents === contents)
    const limit = 1024 ** 3
    if (!target || closed || !downloadPath || item.getTotalBytes() > limit || downloads.size >= 2) {
      event.preventDefault()
      return
    }
    const guid = randomUUID()
    item.setSavePath(join(downloadPath, guid))
    downloads.set(guid, item)
    emit('Browser.downloadWillBegin', { guid, frameId: target[0], url: item.getURL(), suggestedFilename: item.getFilename() })
    item.on('updated', () => { if (item.getReceivedBytes() > limit) item.cancel() })
    item.once('done', (_, state) => {
      downloads.delete(guid)
      emit('Browser.downloadProgress', { guid, state: state === 'completed' ? 'completed' : 'canceled' })
    })
  }
  profile.on('will-download', download)
  const hide = () => {
    if (!current) return
    if (!parent.isDestroyed()) {
      if (!current.view.webContents.isDestroyed()) {
        if (current.view.webContents.isFocused()) parent.webContents.focus()
        current.view.setVisible(false)
        current.view.setBounds({ x: 0, y: 0, ...geometry })
        // Resume hidden frames now: Playwright needs them for click stability before any capture.
        current.view.webContents.backgroundThrottling = false
      }
      if (shield) parent.contentView.removeChildView(shield)
      if (process.platform === 'darwin') parent.webContents.send('mac-browser-focus', false)
    }
    current = null
  }
  function inputGuard() {
    if (!current) return
    const item = views.get(current.nativeView)
    blocked = locked || !item?.manual || item.inputEpoch !== current.inputEpoch
    if (blocked) {
      // A transparent, empty, sandboxed view intercepts pointer/touch and focus
      // while the agent holds the input lock or the user watches a preview tab.
      if (!shield) {
        shield = new WebContentsView({ webPreferences: { session: profile, sandbox: true } })
        shield.setBackgroundColor('#00000000')
      }
      if (current.view.webContents.isFocused()) parent.webContents.focus()
      shield.setBounds(current.view.getBounds())
      parent.contentView.addChildView(shield)
    } else if (shield) parent.contentView.removeChildView(shield)
  }
  function show(request) {
    const item = views.get(request.nativeView)
    if (!item || item.tabId !== request.tabId || item.inputEpoch !== request.inputEpoch) return false
    const view = pages.get(item.targetId)?.view
    if (!view || parent.isDestroyed() || view.webContents.isDestroyed()) return false
    const zoom = parent.webContents.getZoomFactor()
    const [maxWidth, maxHeight] = parent.getContentSize()
    const [x,y,width,height] = ['x','y','width','height'].map(k => Math.round(request[k] * zoom))
    if (![x,y,width,height].every(Number.isSafeInteger) || x < 0 || y < 0 || width < 1 || height < 1 ||
        x + width > maxWidth + 1 || y + height > maxHeight + 1) return false
    if (current?.view !== view) {
      hide()
      parent.contentView.addChildView(view)
    }
    current = { view, nativeView: request.nativeView, inputEpoch: item.inputEpoch }
    view.setBounds({ x, y, width, height })
    inputGuard()
    view.setVisible(true)
    return true
  }
  async function createPage() {
    if (pages.size >= 32 || closed) throw Error()
    const view = new WebContentsView({ webPreferences: { session: profile, sandbox: true,
      contextIsolation: true, nodeIntegration: false, webSecurity: true, devTools: false,
      backgroundThrottling: false, navigateOnDragDrop: false, focusOnNavigation: false } })
    const contents = view.webContents
    if (process.platform === 'darwin') {
      // On macOS isFocused() also tests whether the application is frontmost.
      const focus = active => {
        if (!parent.isDestroyed() && current?.view === view) parent.webContents.send('mac-browser-focus', active)
      }
      contents.on('focus', () => focus(true))
      contents.on('blur', () => focus(false))
    }
    // Negative coordinates alone don't keep a child hidden across native resizes.
    view.setVisible(false)
    view.setBounds({ x: 0, y: 0, ...geometry })
    parent.contentView.addChildView(view)
    contents.setWindowOpenHandler(() => ({ action: 'deny' }))
    contents.on('will-navigate', (event, url) => { if (!allowed(url)) event.preventDefault() })
    contents.on('before-input-event', (event, input) => {
      if (current?.view !== view || blocked) event.preventDefault()
      if (input.control && input.alt && input.key === 'Escape') parent.webContents.focus()
    })
    await contents.loadURL('about:blank')
    if (closed) { contents.close(); throw Error() }
    contents.debugger.attach('1.3')
    const { frameTree } = await contents.debugger.sendCommand('Page.getFrameTree')
    const targetId = frameTree.frame.id
    const page = { view, sessions: new Set([targetId]), children: new Set() }
    pages.set(targetId, page)
    contents.once('destroyed', () => {
      if (current?.view === view) hide()
      pages.delete(targetId)
      for (const sessionId of page.sessions) emit('Target.detachedFromTarget', { sessionId, targetId })
    })
    contents.debugger.on('message', (_, method, params, child) => {
      if (child && !page.children.has(child)) return
      if (method === 'Target.attachedToTarget') {
        if (!['iframe','worker'].includes(params.targetInfo.type)) return
        page.children.add(params.sessionId)
      } else if (method === 'Target.detachedFromTarget') page.children.delete(params.sessionId)
      else if (method.startsWith('Target.') || method.startsWith('Browser.')) return
      if (child) emit(method, params, child)
      else for (const id of page.sessions) emit(method, params, id)
    })
    page.info = () => ({ targetId, type: 'page', browserContextId: key, attached: true,
      title: contents.getTitle(), url: contents.getURL() })
    emit('Target.attachedToTarget', { sessionId: targetId, targetInfo: page.info(), waitingForDebugger: false })
    return { targetId }
  }
  async function invoke({ method, params = {}, sessionId }) {
    if (sessionId && !roots.has(sessionId)) {
      const page = [...pages.values()].find(p => p.sessions.has(sessionId) || p.children.has(sessionId))
      if (!page) throw Error()
      if (method === 'Target.getTargetInfo') return { targetInfo: page.info() }
      if (method === 'Browser.getWindowForTarget') return { windowId: 1 }
      if (method === 'Browser.getWindowBounds') return { bounds: page.view.getBounds() }
      if (method === 'Browser.setWindowBounds') return {}
      if (!pageCommand(method, params)) throw Error()
      const child = page.children.has(sessionId) ? sessionId : undefined
      if (!child && method === 'Page.captureScreenshot' && current?.view !== page.view) {
        const image = await captureHiddenPage(page.view.webContents)
        return { data: (params.format === 'jpeg' ? image.toJPEG(85) : image.toPNG()).toString('base64') }
      }
      return page.view.webContents.debugger.sendCommand(method, params, child)
    }
    switch (method) {
      case 'Browser.getVersion': return { product: `Chrome/${process.versions.chrome}`, protocolVersion: '1.3',
        userAgent: profile.getUserAgent(), revision: '', jsVersion: process.versions.v8 }
      case 'Browser.setDownloadBehavior':
        if (!sessionId && !downloadPath && params.behavior === 'allowAndName' && isAbsolute(params.downloadPath) &&
            /^playwright-artifacts-[A-Za-z0-9]+$/.test(basename(params.downloadPath)) && fs.lstatSync(params.downloadPath).isDirectory()) {
          downloadPath = params.downloadPath
        }
        return {}
      case 'Browser.cancelDownload': downloads.get(params.guid)?.cancel(); return {}
      case 'Target.setAutoAttach': if (!pages.size) await createPage(); return {}
      case 'Target.getTargetInfo': return { targetInfo: { targetId: key, type: 'browser', title: '', url: '', attached: true } }
      case 'Target.createTarget':
        if (params.url !== 'about:blank') throw Error()
        return createPage()
      case 'Target.closeTarget': pages.get(params.targetId).view.webContents.close(); return { success: true }
      case 'Target.attachToBrowserTarget': {
        const id = randomUUID()
        roots.add(id)
        return { sessionId: id }
      }
      case 'Target.attachToTarget': {
        const id = randomUUID()
        pages.get(params.targetId).sessions.add(id)
        return { sessionId: id }
      }
      case 'Target.detachFromTarget':
        roots.delete(params.sessionId)
        for (const page of pages.values()) page.sessions.delete(params.sessionId)
        emit('Target.detachedFromTarget', { sessionId: params.sessionId }, sessionId)
        return {}
      case 'MatoLoop.proof': return { proof }
      case 'MatoLoop.resize': {
        const { width, height } = params
        if (!Number.isInteger(width) || !Number.isInteger(height) || width < 320 || width > 3840 || height < 240 || height > 2160) throw Error()
        geometry = { width, height }
        for (const { view } of pages.values()) {
          if (current?.view !== view) view.setBounds({ x: 0, y: 0, ...geometry })
        }
        return {}
      }
      case 'MatoLoop.lock':
        locked = params.locked !== false
        // Never restore input for a stale epoch, even after a very short action.
        if (locked) for (const item of views.values()) item.manual = false
        inputGuard()
        return {}
      case 'MatoLoop.view':
        views.set(params.nativeView, params)
        if (current?.nativeView === params.nativeView) {
          if (current.view !== pages.get(params.targetId)?.view) hide()
          else inputGuard()
        }
        return {}
      case 'MatoLoop.drop':
        views.delete(params.nativeView)
        if (current?.nativeView === params.nativeView) hide()
        return {}
      default: throw Error()
    }
  }
  socket.on('message', data => {
    let packet
    try { packet = JSON.parse(data) } catch { socket.terminate(); return }
    if (!packet || typeof packet.method !== 'string' || !Number.isInteger(packet.id)) return socket.terminate()
    const { id, sessionId } = packet
    invoke(packet).then(result => send({ id, sessionId, result: result ?? {} }), error => {
      if (packet.method === 'Page.captureScreenshot') {
        // Keep arbitrary debugger messages, page data and session IDs out of logs.
        const known = ['Current display surface not available for capture', 'Empty browser screenshot',
          'Object has been destroyed', 'Failed to capture frame']
        console.warn('Browser screenshot failed:', known.includes(error?.message) ? error.message : 'Unknown capture error')
      }
      send({ id, sessionId, error: { code: -32000, message: 'Page command unavailable' } })
    })
  })
  socket.on('error', () => socket.terminate())
  socket.once('close', () => {
    closed = true
    profile.off('will-download', download)
    profile.clearStorageData().catch(() => {})
    for (const item of downloads.values()) item.cancel()
    hide()
    if (shield && !shield.webContents.isDestroyed()) shield.webContents.close()
    for (const page of pages.values()) {
      if (!page.view.webContents.isDestroyed()) page.view.webContents.close()
    }
    onClose()
  })
  return { show, hide: id => { if (!id || id === current?.nativeView) hide() }, close: () => socket.terminate() }
}

function desktopBrowser(parent, origin) {
  const active = new Map()
  const pending = new Map()
  let stopped = false
  async function prepare({ sessionId, agentId }) {
    if (stopped || typeof sessionId !== 'string' || typeof agentId !== 'string' || !uuid.test(sessionId) || !uuid.test(agentId)) return false
    const id = createHash('sha256').update([origin,agentId,sessionId].join('\n')).digest('hex')
    if (active.has(id)) return true
    // A resumed control socket can need a new worker just as the first offer expires.
    if (pending.has(id)) return pending.get(id).renew()
    if (pending.size + active.size >= 8) return false
    const { WebSocketServer } = require('ws')
    const token = randomBytes(32).toString('hex')
    const proof = randomBytes(32).toString('hex')
    const server = new WebSocketServer({ host: loopback, port: 0, maxPayload: 16 * 1024 * 1024,
      verifyClient: ({ req }) => !req.headers.origin && req.headers.authorization === `Bearer ${token}` })
    const path = join(homedir(), `.matoloop-view-${id}`)
    let timer, created = false
    const dispose = () => {
      clearTimeout(timer)
      server.close()
      pending.delete(id)
      if (created) {
        try { fs.unlinkSync(path) } catch {}
        created = false
      }
    }
    const renew = () => {
      if (!created) return false
      clearTimeout(timer)
      timer = setTimeout(dispose, 30000)
      return true
    }
    pending.set(id, { dispose, renew })
    try {
      await once(server, 'listening')
      if (stopped) { dispose(); return false }
      server.on('connection', socket => {
        if (!pending.has(id) || stopped || active.has(id)) { socket.terminate(); return }
        dispose()
        active.set(id, { sessionId, ...attachWorker(socket, parent, proof, () => active.delete(id)) })
      })
      if (fs.existsSync(path)) {
        const info = fs.lstatSync(path)
        if (!info.isFile() || info.size > 512 || Date.now() - info.mtimeMs < 30000) throw Error()
        fs.unlinkSync(path)
      }
      fs.writeFileSync(path, JSON.stringify({ token, proof, port: server.address().port }), { mode: 0o600, flag: 'wx' })
      created = true
      return renew()
    } catch { dispose(); return false }
  }
  return {
    prepare,
    show(data, sessionId) {
      for (const worker of active.values()) {
        if (worker.sessionId !== sessionId || !worker.show(data)) continue
        for (const other of active.values()) if (other !== worker) other.hide()
        return true
      }
      return false
    },
    hideOtherSessions(sessionId) {
      for (const worker of active.values()) if (worker.sessionId !== sessionId) worker.hide()
    },
    hide: id => active.forEach(worker => worker.hide(id)),
    close() {
      stopped = true
      pending.forEach(item => item.dispose())
      active.forEach(worker => worker.close())
    }
  }
}
module.exports = { desktopBrowser, pageCommand, captureHiddenPage }
