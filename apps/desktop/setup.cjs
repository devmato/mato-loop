'use strict'

const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { originOf } = require('./server.cjs')

function installBase(platform, home, env) {
  if (platform === 'win32') return path.join(env.LOCALAPPDATA, 'MatoLoop')
  if (platform === 'darwin') return path.join(home, 'Library/Application Support/MatoLoop')
  return path.join(env.XDG_DATA_HOME || path.join(home, '.local/share'), 'matoloop')
}

function agentRoot(platform = process.platform, home = os.homedir(), env = process.env) {
  if (platform !== 'win32' && env.MATOLOOP_AGENT_INSTALL_ROOT) return env.MATOLOOP_AGENT_INSTALL_ROOT
  const base = installBase(platform, home, env)
  const root = path.join(base, 'agent')
  const legacy = path.join(path.dirname(base), platform === 'darwin' ? 'MatoLoop Agent' : 'matoloop-agent')
  const stat = file => fs.lstatSync(file, { throwIfNoEntry: false })
  if (!stat(legacy)) return root
  // Never create a pending pairing for an ambiguous installation.
  return stat(root) ? null : legacy
}

// Installation metadata selects a known layout, never an executable path.
function desktopSetup(platform = process.platform, home = os.homedir(), env = process.env, exe = process.execPath, installed = require('./package.json').matoloop) {
  if (!['darwin', 'linux', 'win32'].includes(platform)) return null
  const base = installBase(platform, home, env)
  if (!path.isAbsolute(base) || /\p{C}/u.test(base)) return null
  const desktop = path.join(base, 'desktop')
  const windows = platform === 'win32'
  const file = windows ? path.join(base, 'desktop-install.json') : path.join(desktop, 'install.json')
  try {
    const info = fs.lstatSync(file)
    if (!info.isFile() || info.size > 4096 || fs.realpathSync(file) !== file) return null
    const state = JSON.parse(fs.readFileSync(file, 'utf8'))
    const { component, mode, build, instanceUrl, layout = 'managed' } = state
    let directory = desktop
    if (windows && layout !== 'managed') {
      if (!['programs', 'programs-desktop'].includes(layout)) return null
      directory = path.join(env.LOCALAPPDATA, 'Programs', layout === 'programs' ? 'MatoLoop' : 'matoloop-desktop')
    }
    const binary = path.join(directory, windows ? 'MatoLoop.exe' : platform === 'darwin'
      ? 'MatoLoop.app/Contents/MacOS/MatoLoop' : 'MatoLoop.AppImage')
    if ((platform === 'linux' ? env.APPIMAGE : fs.realpathSync(exe)) !== binary || fs.realpathSync(binary) !== binary) return null
    const origin = originOf(instanceUrl)
    if ((windows ? !['auto', 'github'].includes(mode) : component !== 'desktop') || !origin || !['auto', 'github', 'local', 'checkout'].includes(mode) ||
        !/^[a-f0-9]{40}$/.test(state.revision) || !Number.isSafeInteger(build) || build < 1) return null
    if (installed && (installed.revision !== state.revision || installed.build !== build)) return null
    return { base, mode, revision: state.revision, origin, instanceUrl }
  } catch { return null }
}

function useSetupProfile(app, { base }) {
  const current = app.getPath('userData')
  // On macOS the default userData directory is also the installation base.
  if (app.commandLine.hasSwitch('user-data-dir') || ['desktop.json', 'window.json', 'Partitions', 'Preferences', 'Local State']
    .some(name => fs.existsSync(path.join(current, name)))) return
  const profile = path.join(base, 'data/desktop')
  if (!fs.existsSync(profile) || fs.realpathSync(profile) !== profile ||
      !fs.lstatSync(path.join(profile, '.matoloop-profile'), { throwIfNoEntry: false })?.isFile()) return
  app.setPath('userData', profile)
  app.setPath('sessionData', profile)
}

// Only run the bundled installer. Keep the two confirmations on a private
// pipe: closing it without "activate" discards the staged update.
async function prepareUpdate(setup, revision) {
  const dir = path.join(process.resourcesPath, 'installers')
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) =>
    !/^(MATOLOOP_|ELECTRON_|APPIMAGE$|APPDIR$|LD_LIBRARY_PATH$|NODE_OPTIONS$)/i.test(key)))
  const windows = process.platform === 'win32'
  Object.assign(env, { MATOLOOP_DESKTOP_REVISION: revision, MATOLOOP_DESKTOP_ORIGIN: setup.instanceUrl,
    MATOLOOP_DESKTOP_CURRENT: setup.revision, MATOLOOP_DESKTOP_MODE: setup.mode, MATOLOOP_DESKTOP_PID: String(process.pid) })
  const exe = windows ? path.join(process.env.SystemRoot, 'System32/WindowsPowerShell/v1.0/powershell.exe') : '/bin/sh'
  const args = windows ? ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File',
    path.join(dir, 'install.ps1'), 'update', '-Desktop', '-Yes'] : [path.join(dir, 'install-matoloop-agent.sh'), '--desktop-update']
  const child = require('node:child_process').spawn(exe, args,
    { cwd: setup.base, detached: true, windowsHide: true, env, stdio: ['pipe', 'pipe', 'ignore'] })
  const lines = require('node:readline').createInterface({ input: child.stdout })[Symbol.asyncIterator]()
  const cancel = () => child.stdin.destroy()
  child.once('error', cancel)
  child.stdin.once('error', cancel)
  const expect = async message => {
    const { value } = await lines.next()
    if (value === message) return
    cancel()
    const phase = /^error:(state|lock|target|download|build|verify)$/.exec(value)?.[1] || 'setup'
    throw Object.assign(new Error(`Desktop setup failed: ${phase}`), { updatePhase: phase })
  }
  await expect('ready')
  return {
    cancel,
    verify() { child.stdin.write('restart\n'); return expect('verified') },
    activate() {
      child.unref()
      return new Promise((resolve, reject) => child.stdin.end('activate\n', err => err ? reject(err) : resolve()))
    }
  }
}

module.exports = { agentRoot, desktopSetup, useSetupProfile, prepareUpdate }
