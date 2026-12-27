'use strict'

const fs = require('node:fs/promises')
const os = require('node:os')
const path = require('node:path')
const { spawn } = require('node:child_process')
const { setTimeout: delay } = require('node:timers/promises')
const { instancePartition, sameOrigin } = require('./server.cjs')
const { agentRoot } = require('./setup.cjs')

function checkOrigin(origin) {
  const url = new URL(origin)
  const loopback = ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname)
  if (origin !== url.origin || !/^https?:\/\/[a-z0-9._:[\]-]+$/.test(origin) ||
      (url.protocol !== 'https:' && !loopback) || url.port === '0') {
    throw new Error('Invalid instance origin')
  }
}

async function stat(file) {
  try { return await fs.lstat(file) } catch (error) {
    if (error.code !== 'ENOENT') throw error
  }
}

// Credential files can contain a pending pairing as well as an active one. Never read either.
async function detectAgent(root, origin, windows = process.platform === 'win32') {
  if (!path.isAbsolute(root) || /[\r\n]/.test(root) || path.resolve(root) !== root) return 'blocked'
  for (let dir = root; dir !== path.dirname(dir); dir = path.dirname(dir)) {
    const info = await stat(dir)
    if (info && !info.isDirectory()) return 'blocked'
  }
  const rootInfo = await stat(root)
  if (!rootInfo) return 'install'
  if (!windows && (rootInfo.uid !== process.getuid() || rootInfo.mode & 0o022)) return 'blocked'
  const file = (name) => stat(path.join(root, name))
  if (!(await file('.managed-by-matoloop-agent'))?.isFile() || !(await file('data'))?.isDirectory()) return 'blocked'
  const state = await file('data/agent-state')
  if (state && !state.isDirectory()) return 'blocked'
  const paired = await file('data/agent-state/credential.json') || await file('data/agent-state/credential.dat')
  const metadata = await file('install.json')
  if (!metadata?.isFile() || metadata.size > 65536) return 'blocked'
  const installation = JSON.parse(await fs.readFile(path.join(root, 'install.json'), 'utf8'))
  if (installation?.instanceUrl !== origin) return 'different'
  if (paired) return 'preserve'
  if (!(await file('data/config.json'))?.isFile()) return 'blocked'
  if (windows) {
    if (!(await file('installer.ps1'))?.isFile()) return 'blocked'
  } else {
    if (!(await file('bin'))?.isDirectory() || !(await file('bin/matoloop-agent'))?.isFile() ||
        !(await file('installer.py'))?.isFile()) return 'blocked'
    // The active release and (only on source installations) Python are versioned links.
    const stamp = await file('venv/revision.txt')
    if (stamp && !stamp.isFile()) return 'blocked'
    if (stamp && installation.wrapperPath && (!path.isAbsolute(installation.wrapperPath) ||
        await fs.realpath(installation.wrapperPath) !== path.join(root, 'bin/matoloop-agent'))) return 'blocked'
    const runtime = stamp && process.platform === 'darwin'
      ? 'venv/MatoLoop Agent.app/Contents/MacOS/matoloop-agent' : 'venv/bin/matoloop-agent'
    const paths = [[runtime, 'venvs']]
    if (!stamp) paths.push(['bin/python', 'tools'])
    for (const [name, base] of paths) {
      if (!await file(name)) return 'blocked'
      const actual = await fs.realpath(path.join(root, name))
      if (!actual.startsWith(path.join(root, base) + path.sep) || !(await stat(actual))?.isFile()) return 'blocked'
    }
  }
  return 'pair'
}

async function installationTarget(origin, request = fetch, component = 'agent') {
  checkOrigin(origin)
  if (component !== 'desktop' && component !== 'agent') throw new Error('Invalid installation component')
  const response = await request(`${origin}/api/execution-agents/installation-target?component=${component}`, {
    redirect: 'error', credentials: 'omit', cache: 'no-store', signal: AbortSignal.timeout(15000),
  })
  const { revision, version } = await readJson(response, 200, 4096)
  if (typeof revision !== 'string' || !/^[0-9a-f]{40}$/.test(revision) ||
      typeof version !== 'string' || !/^\d{4}-\d{2}-\d{2}-[0-9a-f]{8}$/.test(version) ||
      !version.endsWith(revision.slice(0, 8))) throw new Error('Invalid installation target')
  return { revision, version }
}

async function readJson(response, status, limit = 16384) {
  if (response.status !== status || response.redirected) throw new Error('Unexpected response')
  const chunks = []
  for await (const chunk of response.body) {
    limit -= chunk.byteLength
    if (limit < 0) throw new Error('Response too large')
    chunks.push(chunk)
  }
  return JSON.parse(Buffer.concat(chunks).toString('utf8'))
}

const uuid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/

// The session cookie stays in Electron's instance partition. Never delegate these
// requests to a renderer, a custom protocol handler or a redirect destination.
async function account(profile, origin) {
  const response = await profile.fetch(`${origin}/api/auth/me`, {
    credentials: 'include', redirect: 'error', cache: 'no-store',
    bypassCustomProtocolHandlers: true, signal: AbortSignal.timeout(15000),
  })
  const { userId, username } = await readJson(response, 200)
  if (typeof userId !== 'string' || !uuid.test(userId) || typeof username !== 'string' ||
      !username || username.length > 120 || /[\p{C}\p{Zl}\p{Zp}]/u.test(username)) throw new Error('Invalid account')
  return { userId, username }
}

async function createAgent(profile, origin) {
  const response = await profile.fetch(`${origin}/api/execution-agents`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
    credentials: 'include', redirect: 'error', cache: 'no-store',
    bypassCustomProtocolHandlers: true, signal: AbortSignal.timeout(15000),
  })
  const { agent, pairingToken } = await readJson(response, 201)
  if (typeof agent?.id !== 'string' || !uuid.test(agent.id) || agent.pairingState !== 'pending' ||
      typeof pairingToken !== 'string' || !/^[a-zA-Z0-9_-]{64}$/.test(pairingToken)) throw new Error('Invalid pairing')
  return { agentId: agent.id, pairingToken }
}

// Prefer the system's graphical sudo prompt. A terminal is still needed on
// desktops without askpass or when the installer must offer system packages.
async function graphicalSudo() {
  if (!await stat('/usr/bin/rg')) return false
  try { await fs.access('/usr/bin/ssh-askpass', fs.constants.X_OK); return true } catch { return false }
}

// Some terminal launchers detach. Only the installer shell can signal success.
const linuxLauncher = `
dir=$1
shift
trap 'exit 1' HUP TERM INT
trap ': > "$dir/done"' EXIT
: > "$dir/started" || exit 1
export MATOLOOP_DESKTOP_NONINTERACTIVE=1
if /bin/sh "$@"; then
  : > "$dir/success"
fi
`

async function installLinux(args, options) {
  const terminals = [['x-terminal-emulator', '-e'], ['gnome-terminal', '--'], ['konsole', '-e'], ['xterm', '-e']]
  for (const [name, flag] of terminals) {
    const exe = `/usr/bin/${name}`
    if (!await stat(exe)) continue
    const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'matoloop-'))
    try {
      const child = spawn(exe, [flag, '/bin/sh', '-c', linuxLauncher, 'matoloop', dir, ...args], options)
      let failed = false
      child.once('error', () => { failed = true })
      child.once('exit', code => { if (code !== 0) failed = true })
      child.unref()
      const start = Date.now()
      const marker = name => stat(path.join(dir, name))
      while (!await marker('done')) {
        const elapsed = Date.now() - start
        if (failed || elapsed > 3600000 || (elapsed > 30000 && !await marker('started'))) {
          throw new Error('Terminal did not complete installation')
        }
        await delay(500)
      }
      if (!await marker('success')) throw new Error('Installation failed')
      return
    } finally { await fs.rm(dir, { recursive: true, force: true }) }
  }
  throw new Error('No supported terminal')
}

async function runInstaller(directory, root, origin, revision, pairing, launch = spawn) {
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !/^MATOLOOP_(AGENT|DESKTOP)_/i.test(key)))
  env.MATOLOOP_DESKTOP_NONINTERACTIVE = '1'
  const action = pairing ? 'pair' : 'install'
  const options = { cwd: directory, env, shell: false, stdio: [pairing ? 'pipe' : 'ignore', 'ignore', 'ignore'], windowsHide: true }
  let exe, args
  if (process.platform === 'win32') {
    env.MATOLOOP_DESKTOP_ACTION = action
    env.MATOLOOP_DESKTOP_ORIGIN = origin
    env.MATOLOOP_DESKTOP_REVISION = revision
    exe = path.join(process.env.SystemRoot, 'System32/WindowsPowerShell/v1.0/powershell.exe')
    args = ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File',
      path.join(directory, 'install-matoloop-agent.ps1'), '-Desktop']
  } else {
    exe = '/bin/sh'
    args = [path.join(directory, 'install-matoloop-agent.sh'), `--desktop-${action}`, root, origin, revision]
    if (process.platform === 'linux' && !pairing) {
      if (!await graphicalSudo()) return installLinux(args, options)
      env.SUDO_ASKPASS = '/usr/bin/ssh-askpass'
    }
  }
  await new Promise((resolve, reject) => {
    const child = launch(exe, args, options)
    child.once('error', reject)
    child.once('close', code => code === 0 ? resolve() : reject(new Error('Installer failed')))
    if (pairing) {
      child.stdin.once('error', reject)
      child.stdin.end(JSON.stringify(pairing) + '\n')
    }
  })
}

let busy = false
async function setupAgent(parentBrowserWindow, serverOrigin, onboarding = false) {
  if (busy || parentBrowserWindow.isDestroyed()) return
  busy = true
  try { await configureAgent(parentBrowserWindow, serverOrigin, onboarding, require('electron')) }
  finally { busy = false }
}

async function configureAgent(win, origin, onboarding, { app, dialog, session }, root, run = runInstaller) {
  const contents = win.webContents
  const profile = contents.session
  // The packaged UI is local, served at the selected HTTPS origin. Also check
  // the partition chosen by main; never accept an identity from the renderer.
  const active = () => !win.isDestroyed() && !contents.isDestroyed() && win.webContents === contents &&
    contents.session === profile && sameOrigin(contents.getURL(), origin)
  const show = async (message, options) => {
    if (active()) return dialog.showMessageBox(win, { title: 'MatoLoop Agent', message, ...options })
  }
  let changed = false
  const cookieChanged = (_event, cookie) => { if (cookie.httpOnly) changed = true }
  const current = () => {
    if (!active() || changed) throw new Error('Session changed')
  }
  let failure = 'Die lokale Einrichtung ist fehlgeschlagen. Prüfe die Installation unter Einstellungen → Computer.'
  const progress = new AbortController()
  let working = false
  function finish() {
    progress.abort()
    if (working && active()) win.setProgressBar(-1)
    working = false
  }
  try {
    if (!['linux', 'darwin', 'win32'].includes(process.platform) ||
        (process.platform === 'darwin' && process.arch !== 'arm64')) {
      return await show('Der native Agent unterstützt Linux, Windows und macOS mit Apple Silicon.')
    }
    try { checkOrigin(origin) } catch {
      return await show('Verwende für die Einrichtung HTTPS oder eine lokale Loopback-Adresse.')
    }
    if (!active() || profile !== session.fromPartition(instancePartition(origin, app.isPackaged))) return
    root ??= agentRoot()
    if (!root) return await show('Es gibt zwei lokale Agent-Installationen. Prüfe die Installationsordner, bevor du den Agent koppelst.')
    const action = await detectAgent(root, origin)
    if (onboarding && action !== 'install' && action !== 'pair') return
    if (action === 'preserve') return await show('Für diesen Agent sind bereits Kopplungsdaten vorhanden. Sie bleiben unverändert. Prüfe den Status unter Einstellungen → Computer.')
    if (action === 'different') return await show('Die lokale Installation gehört nicht zu dieser Instanz. Sie bleibt unverändert.')
    if (action !== 'install' && action !== 'pair') return await show('Im Installationsordner liegen bereits Daten. Prüfe die Installation im Terminal. Es wird nichts überschrieben.')
    current()
    profile.cookies.on('changed', cookieChanged)
    failure = 'Prüfe deine Anmeldung und die Verbindung zur Instanz. Starte die Einrichtung danach erneut.'
    const owner = await account(profile, origin)
    current()
    let target
    if (action === 'install') {
      try { target = await installationTarget(origin, (url, options) => profile.fetch(url, { ...options, bypassCustomProtocolHandlers: true })) } catch {
        return await show('Die Instanz liefert keinen gültigen Installationsstand. Prüfe die Verbindung und verwende einen veröffentlichten Backend-Build.')
      }
    }
    current()
    const prompt = {
      linux: ' Bestätige die Administratorrechte im Systemdialog oder Terminal.',
      win32: ' Die Windows-Aufgabenplanung benötigt dafür dein Windows-Kontokennwort (nicht die PIN).',
    }
    const detail = target
      ? `Der Installer lädt den von der Instanz vorgegebenen Stand ${target.version} von GitHub und richtet einen Hintergrunddienst ein.${prompt[process.platform] || ''}`
      : 'Die vorhandene Installation bleibt unverändert.'
    const choice = await show(target ? 'Lokalen Agent installieren und koppeln?' : 'Lokalen Agent koppeln?', {
      type: 'warning', buttons: ['Abbrechen', target ? 'Installieren und koppeln' : 'Koppeln'], defaultId: 0, cancelId: 0,
      detail: `Instanz: ${origin}\nKonto: ${owner.username}\n\n${detail} Der Computer wird diesem Konto hinzugefügt und automatisch gekoppelt.\n\nNur mit einer vertrauenswürdigen Instanz fortfahren. Der Agent kann mit deinen Benutzerrechten Dateien bearbeiten und Befehle ausführen.`,
    })
    if (choice?.response !== 1) return
    current()
    const unchanged = async expected => {
      if (await detectAgent(root, origin) !== expected) throw new Error('Installation changed')
      current()
    }
    const directory = app.isPackaged ? path.join(process.resourcesPath, 'installers') : path.resolve(__dirname, '../../scripts')
    if (target) {
      failure = process.platform === 'darwin'
        ? 'Die Installation wurde nicht abgeschlossen. Falls für diesen Stand kein macOS-Paket verfügbar ist, installiere den Agent im Terminal mit dem MatoLoop-Setup:\n\nmatoloop install --agent --build-local\n\nAlternativ kannst du den Installationsbefehl unter Einstellungen → Computer verwenden.'
        : 'Die Installation wurde nicht abgeschlossen. Prüfe die Systemvoraussetzungen und die Installation, bevor du es erneut versuchst.'
      await unchanged('install')
      working = true
      win.setProgressBar(2)
      if (process.platform !== 'linux') {
        void show('Der lokale Agent wird eingerichtet …', {
          detail: 'Das kann einige Minuten dauern. Lass MatoLoop geöffnet.',
          buttons: ['Im Hintergrund fortfahren'], cancelId: 0, signal: progress.signal,
        }).catch(() => {})
      }
      await run(directory, root, origin, target.revision)
    }
    current()
    failure = 'Prüfe deine Anmeldung und den lokalen Agent. Starte die Einrichtung danach erneut.'
    if ((await account(profile, origin)).userId !== owner.userId) throw new Error('Account changed')
    await unchanged('pair')
    failure = 'Die Kopplung konnte nicht bestätigt werden. Prüfe unter Einstellungen → Computer, ob der Computer bereits verbunden ist. Entferne nur ungenutzte Einträge, bevor du es erneut versuchst.'
    const pairing = await createAgent(profile, origin)
    await unchanged('pair')
    await run(directory, root, origin, target?.revision || '-', pairing)
    current()
    finish()
    await show('Der lokale Agent wurde gekoppelt.', { detail: 'Unter Einstellungen → Computer siehst du den Verbindungsstatus und kannst die Zugriffsrechte anpassen.' })
  } catch {
    finish()
    await show(changed ? 'Die Anmeldung hat sich geändert. Prüfe den Status unter Einstellungen → Computer.' : failure, { type: 'error' })
  } finally {
    profile.cookies.removeListener('changed', cookieChanged)
  }
}

module.exports = { setupAgent, detectAgent, installationTarget, configureAgent, runInstaller, readJson }
