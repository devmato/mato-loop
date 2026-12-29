'use strict'

const { sameOrigin } = require('./server.cjs')

const start = /^\/api\/auth\/external\/[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\/(login|link|test)$/i
const callbackPath = '/api/auth/entra/callback'
const stateCookie = 'mato_loop_entra_login'
const failures = {
  login: '/login?authError=auth.externalLoginFailed',
  link: '/?authError=auth.externalLoginFailed',
  test: '/admin/login-providers?providerTest=failed'
}
let pending = null

function externalLoginTarget(value, origin) {
  if (!sameOrigin(value, origin)) return null
  const url = new URL(value)
  const match = start.exec(url.pathname)
  return match ? { url: origin + url.pathname + url.search, operation: match[1].toLowerCase() } : null
}

// Returns 'allow', 'callback', 'block' or the app route that ends the attempt.
function loginNavigation(value, origin, callbackStarted) {
  let url
  try { url = new URL(value) } catch { return 'block' }
  if (url.protocol !== 'https:' || url.username || url.password) return 'block'
  if (url.origin !== origin) return 'allow'
  if (url.pathname === callbackPath) return 'callback'
  if (!callbackStarted || url.pathname.startsWith('/api/') || url.pathname.startsWith('//')) return 'block'
  return { route: url.pathname + url.search }
}

async function sessionCookieName(login, origin) {
  const response = await login.fetch(`${origin}/api/health/ios-client`, {
    credentials: 'omit', redirect: 'error', cache: 'no-store', signal: AbortSignal.timeout(15000)
  })
  const info = response.ok ? await response.json() : null
  if (info?.service !== 'matoloop' || info.protocol !== 1 ||
      !/^[A-Za-z0-9_.-]{1,128}$/.test(info.sessionCookieName)) throw Error('Unsupported instance')
  return info.sessionCookieName
}

async function sessionCookie(profile, origin, name) {
  const cookies = await profile.cookies.get({ url: `${origin}/`, name })
  return cookies.find(cookie => cookie.httpOnly && cookie.path === '/') ?? null
}

// Chromium stores the state cookie from the redirect but does not expose Set-Cookie.
function authorizationUrl(net, login, url) {
  return new Promise((resolve, reject) => {
    const request = net.request({ url, session: login, credentials: 'include', redirect: 'manual', cache: 'no-store' })
    const timer = setTimeout(() => { request.abort(); reject(Error('Timeout')) }, 15000)
    request.on('redirect', (status, _method, location) => {
      clearTimeout(timer)
      request.abort()
      if (status === 307) resolve(location)
      else reject(Error('Unexpected redirect'))
    })
    request.on('response', () => { clearTimeout(timer); request.abort(); reject(Error('No redirect')) })
    request.on('error', error => { clearTimeout(timer); reject(error) })
    request.end()
  })
}

async function begin(net, login, origin, target, previous, name) {
  const linked = target.operation !== 'login'
  // Link and test send the current login only with the start request, never to provider pages.
  if (linked) {
    if (!previous) throw Error('Not signed in')
    await login.cookies.set({ url: target.url, name, value: previous.value, path: new URL(target.url).pathname,
      httpOnly: true, secure: true, sameSite: 'strict' })
  }
  let location
  try { location = new URL(await authorizationUrl(net, login, target.url)) } finally {
    if (linked) await login.cookies.remove(target.url, name)
  }
  const state = await login.cookies.get({ url: origin + callbackPath, name: stateCookie })
  if (location.protocol !== 'https:' || location.username || location.password || location.origin === origin ||
      !state.some(cookie => cookie.httpOnly && cookie.path === '/api/auth/entra')) throw Error('Invalid login start')
  return location.href
}

function signIn(BrowserWindow, parent, origin, profile, login, provider, target, previous, name, current) {
  const failure = failures[target.operation]
  const win = new BrowserWindow({ parent, width: 520, height: 720, minWidth: 360, minHeight: 480, title: 'Anmeldung',
    webPreferences: { session: login, sandbox: true, contextIsolation: true, nodeIntegration: false,
      navigateOnDragDrop: false, spellcheck: false } })
  pending.window = win
  win.removeMenu()
  const contents = win.webContents
  return new Promise(resolve => {
    let callback = false, settled = false
    const settle = route => { if (!settled) { settled = true; resolve(route) } }
    async function finish(route) {
      if (settled) return
      settled = true
      if (target.operation === 'login' && new URL(route, origin).pathname !== '/login') {
        try {
          const created = await sessionCookie(login, origin, name)
          const existing = await sessionCookie(profile, origin, name)
          // Do not replace a login that changed while this window was open.
          if (!current() || existing?.value !== previous?.value) return resolve(null)
          if (!created) return resolve(failure)
          await profile.cookies.set({ url: `${origin}/`, name, value: created.value, path: '/', httpOnly: true,
            secure: created.secure, sameSite: created.sameSite, expirationDate: created.expirationDate })
        } catch { return resolve(current() ? failure : null) }
      }
      resolve(current() ? route : null)
    }
    const decide = (event, url) => {
      const step = loginNavigation(url, origin, callback)
      if (step === 'allow') return
      if (step === 'callback') { callback = true; return }
      event.preventDefault()
      if (step !== 'block') void finish(step.route)
    }
    contents.setWindowOpenHandler(() => ({ action: 'deny' }))
    contents.on('will-navigate', decide)
    contents.on('will-redirect', decide)
    contents.on('page-title-updated', event => event.preventDefault())
    contents.on('did-navigate', (_event, url) => {
      // A callback that renders a page instead of redirecting has failed.
      if (sameOrigin(url, origin)) settle(current() ? failure : null)
      else win.setTitle(`Anmeldung – ${new URL(url).host}`)
    })
    win.on('closed', () => settle(null))
    contents.loadURL(provider).catch(() => {})
  }).finally(() => { if (!win.isDestroyed()) win.destroy() })
}

// Resolves to the app route to load, or null when cancelled or no longer current.
async function externalLogin(parent, origin, profile, target, current) {
  if (pending) {
    pending.window?.focus()
    return null
  }
  pending = { window: null }
  const { BrowserWindow, net, session } = require('electron')
  const login = session.fromPartition('external-login')
  try {
    await login.clearStorageData()
    login.setPermissionRequestHandler((_contents, _permission, done) => done(false))
    login.setPermissionCheckHandler(() => false)
    login.setDevicePermissionHandler(() => false)
    const name = await sessionCookieName(login, origin)
    const previous = await sessionCookie(profile, origin, name)
    const provider = await begin(net, login, origin, target, previous, name)
    if (!current()) return null
    return await signIn(BrowserWindow, parent, origin, profile, login, provider, target, previous, name, current)
  } catch {
    return current() ? failures[target.operation] : null
  } finally {
    await Promise.all([login.clearStorageData(), login.clearCache()]).catch(() => {})
    pending = null
  }
}

module.exports = { externalLogin, externalLoginTarget, loginNavigation }
