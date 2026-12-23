'use strict'

const fs = require('node:fs/promises')
const os = require('node:os')
const path = require('node:path')
const { spawn } = require('node:child_process')

function checkOrigin(origin) {
  const url = new URL(origin)
  const loopback = ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname)
  if (origin !== url.origin || !/^https?:\/\/[a-z0-9._:[\]-]+$/.test(origin) ||
      (url.protocol !== 'https:' && !loopback) || url.port === '0') {
    throw new Error('Invalid instance origin')
  }
}

function installRoot() {
  const home = os.homedir()
  if (process.platform === 'win32') return path.join(process.env.LOCALAPPDATA, 'matoloop-agent')
  if (process.env.MATOLOOP_AGENT_INSTALL_ROOT) return process.env.MATOLOOP_AGENT_INSTALL_ROOT
  if (process.platform === 'darwin') return path.join(home, 'Library/Application Support/MatoLoop Agent')
  return path.join(process.env.XDG_DATA_HOME || path.join(home, '.local/share'), 'matoloop-agent')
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
    // Both links are intentional: the private Python and active environment are versioned.
    for (const [name, base] of [['bin/python', 'tools'], ['venv/bin/matoloop-agent', 'venvs']]) {
      const actual = await fs.realpath(path.join(root, name))
      if (!actual.startsWith(path.join(root, base) + path.sep)) return 'blocked'
    }
  }
  return 'pair'
}

async function installationTarget(origin, request = fetch) {
  checkOrigin(origin)
  const response = await request(`${origin}/api/execution-agents/installation-target`, {
    redirect: 'error', credentials: 'omit', cache: 'no-store', signal: AbortSignal.timeout(15000),
  })
  if (response.status !== 200) throw new Error('Installation target unavailable')
  let body = ''
  for await (const chunk of response.body) {
    if (body.length + chunk.length > 4096) throw new Error('Installation target too large')
    body += Buffer.from(chunk).toString('latin1')
  }
  const { revision, version } = JSON.parse(body)
  if (typeof revision !== 'string' || !/^[0-9a-f]{40}$/.test(revision) ||
      typeof version !== 'string' || !/^\d{4}-\d{2}-\d{2}-[0-9a-f]{8}$/.test(version) ||
      !version.endsWith(revision.slice(0, 8))) throw new Error('Invalid installation target')
  return { revision, version }
}

// Terminal.app opens documents, not argument vectors. Keep all data outside the fixed script.
const macLauncher = `#!/bin/sh
set -eu
dir=$(dirname "$0")
{
  IFS= read -r installer
  IFS= read -r action
  IFS= read -r root
  IFS= read -r origin
  IFS= read -r revision
} < "$dir/request"
rm -f "$dir/request" "$0"
rmdir "$dir"
exec /bin/sh "$installer" "$action" "$root" "$origin" "$revision"
`

// Launch a new visible console, not a detached process with redirected standard input.
const windowsLauncher = String.raw`Start-Process -ErrorAction Stop -WorkingDirectory $PWD.Path -FilePath (Join-Path $PSHOME 'powershell.exe') -ArgumentList '-NoProfile -ExecutionPolicy Bypass -File .\install-matoloop-agent.ps1 -Desktop'`

async function launchTerminal(directory, root, origin, action, revision) {
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !/^MATOLOOP_(AGENT|DESKTOP)_/i.test(key)))
  const options = { cwd: directory, env, shell: false, stdio: 'ignore', windowsHide: true }
  let child
  if (process.platform === 'win32') {
    env.MATOLOOP_DESKTOP_ACTION = action
    env.MATOLOOP_DESKTOP_ORIGIN = origin
    env.MATOLOOP_DESKTOP_REVISION = revision
    const exe = path.join(process.env.SystemRoot, 'System32/WindowsPowerShell/v1.0/powershell.exe')
    child = spawn(exe, ['-NoProfile', '-NonInteractive', '-Command', windowsLauncher], options)
  } else {
    const args = [path.join(directory, 'install-matoloop-agent.sh'), `--desktop-${action}`, root, origin, revision]
    if (process.platform === 'darwin') {
      if (args.some(arg => /[\r\n]/.test(arg))) throw new Error('Invalid installer path')
      const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'matoloop-'))
      const launcher = path.join(dir, 'MatoLoop.command')
      await fs.writeFile(path.join(dir, 'request'), args.join('\n') + '\n', { mode: 0o600 })
      await fs.writeFile(launcher, macLauncher, { mode: 0o700 })
      child = spawn('/usr/bin/open', ['-b', 'com.apple.Terminal', launcher], options)
    } else {
      const terminals = [['x-terminal-emulator', '-e'], ['gnome-terminal', '--'], ['konsole', '-e'], ['xterm', '-e']]
      for (const [name, flag] of terminals) {
        const exe = `/usr/bin/${name}`
        if (!await stat(exe)) continue
        child = spawn(exe, [flag, '/bin/sh', ...args], options)
        break
      }
      if (!child) throw new Error('No supported terminal')
    }
  }
  await new Promise((resolve, reject) => {
    child.once('error', reject)
    child.once('exit', code => code === 0 ? resolve() : reject(new Error('Terminal failed')))
    if (process.platform === 'linux') child.once('spawn', () => { child.unref(); resolve() })
  })
}

let busy = false
async function setupAgent(parentBrowserWindow, serverOrigin, onboarding = false) {
  if (busy) return
  const { app, dialog } = require('electron')
  const show = (message, options) => dialog.showMessageBox(parentBrowserWindow, { title: 'MatoLoop Agent', message, ...options })
  busy = true
  try {
    if (!['linux', 'darwin', 'win32'].includes(process.platform) ||
        (process.platform === 'darwin' && process.arch !== 'arm64')) {
      return await show('Der native Agent unterstützt Linux, Windows und macOS mit Apple Silicon.')
    }
    try { checkOrigin(serverOrigin) } catch {
      return await show('Verwende für die Einrichtung HTTPS oder eine lokale Loopback-Adresse.')
    }
    const active = () => !parentBrowserWindow.isDestroyed() &&
      new URL(parentBrowserWindow.webContents.getURL()).origin === serverOrigin
    if (!active()) return
    const root = installRoot()
    const action = await detectAgent(root, serverOrigin)
    if (onboarding && action !== 'install' && action !== 'pair') return
    if (action === 'preserve') return await show('Für diesen Agent sind bereits Kopplungsdaten vorhanden. Sie bleiben unverändert. Prüfe den Status unter Einstellungen → Computer.')
    if (action === 'different') return await show('Die lokale Installation gehört nicht zu dieser Instanz. Sie bleibt unverändert.')
    if (action !== 'install' && action !== 'pair') return await show('Im Installationsordner liegen bereits Daten. Prüfe die Installation im Terminal. Es wird nichts überschrieben.')
    let target
    if (action === 'install') {
      try { target = await installationTarget(serverOrigin) } catch {
        return await show('Die Instanz liefert keinen gültigen Installationsstand. Prüfe die Verbindung und verwende einen veröffentlichten Backend-Build.')
      }
    }
    if (!active()) return
    const detail = target
      ? `Der Installer lädt den von ${serverOrigin} vorgegebenen Stand ${target.version} von GitHub und richtet einen Hintergrunddienst ein. Dafür können Administratorrechte nötig sein.`
      : `Der vorhandene Agent wird mit ${serverOrigin} gekoppelt. Die Installation bleibt unverändert.`
    const choice = await show(target ? 'Lokalen Agent installieren und koppeln?' : 'Lokalen Agent koppeln?', {
      type: 'warning', buttons: ['Abbrechen', target ? 'Installieren und koppeln' : 'Koppeln'], defaultId: 0, cancelId: 0,
      detail: `${detail}\n\nNur mit einer vertrauenswürdigen Instanz fortfahren. Der Agent kann mit deinen Benutzerrechten Dateien bearbeiten und Befehle ausführen.\n\nÖffne unter Einstellungen → Computer die Kopplung und gib Computer-ID und Einmaltoken nur im Terminal ein.`,
    })
    if (choice.response !== 1 || !active()) return
    if (await detectAgent(root, serverOrigin) !== action) return await show('Die lokale Installation hat sich geändert. Prüfe den Status erneut.')
    if (!active()) return
    const directory = app.isPackaged ? path.join(process.resourcesPath, 'installers') : path.resolve(__dirname, '../../scripts')
    await launchTerminal(directory, root, serverOrigin, action, target?.revision || '-')
  } catch {
    if (!parentBrowserWindow.isDestroyed()) await show('Die lokale Einrichtung konnte nicht gestartet werden. Prüfe die Installation und nutze bei Bedarf die Anleitung unter Einstellungen → Computer.')
  } finally { busy = false }
}

module.exports = { setupAgent, detectAgent, installationTarget }
