'use strict'

const path = require('node:path')
const execFile = require('node:util').promisify(require('node:child_process').execFile)
const appId = 'com.devmato.matoloop.desktop'
const settingsUrl = {
  darwin: 'x-apple.systempreferences:com.apple.Notifications-Settings.extension',
  win32: 'ms-settings:notifications'
}[process.platform]

// Only fixed commands, never arguments or URLs supplied by a renderer.
async function platformStatus(platform = process.platform, run = execFile) {
  const options = { timeout: 5000, windowsHide: true, maxBuffer: 8192 }
  try {
    if (platform === 'win32') {
      const shell = path.win32.join(process.env.SystemRoot || 'C:\\Windows', 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe')
      const { stdout } = await run(shell, ['-NoProfile', '-NonInteractive', '-Command', `
        $ErrorActionPreference = 'Stop'
        $id = '${appId}'
        if (-not (Get-StartApps | Where-Object AppID -eq $id)) { 'Missing'; exit }
        [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime]::CreateToastNotifier($id).Setting.ToString()
      `], options)
      const status = stdout.trim()
      if (status === 'Missing') return 'unregistered'
      if (status === 'Enabled') return 'granted'
      if (status.startsWith('Disabled')) return 'denied'
    } else if (platform === 'linux') {
      await run('/usr/bin/gdbus', ['call', '--session', '--dest', 'org.freedesktop.Notifications',
        '--object-path', '/org/freedesktop/Notifications', '--method', 'org.freedesktop.Notifications.GetServerInformation'], options)
      // The service being reachable is not evidence that banners are enabled.
      return 'service'
    }
  } catch (error) {
    if (platform === 'linux' && /ServiceUnknown|NameHasNoOwner/.test(error.stderr || '')) return 'unavailable'
  }
  return 'unknown'
}

let pending
async function permission(request = false) {
  if (process.platform !== 'darwin') {
    pending ??= platformStatus().finally(() => { pending = null })
    return pending
  }
  try {
    const query = require(path.join(process.resourcesPath, 'notifications.node'))
    const read = ask => new Promise(resolve => query(ask, resolve))
    if (pending) return await pending
    const status = await read(false)
    if (request && status === 'prompt') {
      pending ??= read(true).finally(() => { pending = null })
      return await pending
    }
    return status
  } catch { return 'unknown' }
}

const labels = {
  allow_once: 'Für diesen Lauf erlauben', allow_session: 'Für diese Session erlauben',
  option1: 'Option 1', option2: 'Option 2', option3: 'Option 3',
  approve: 'Genehmigen', deny: 'Ablehnen', yes: 'Ja', no: 'Nein', read: 'Als gelesen markieren'
}

function shortcuts(category, platform = process.platform) {
  // The banner click already opens the chat. Reserve button slots for decisions.
  let buttons = [], reply
  switch (category) {
    case 'ML_APPROVAL_SESSION': buttons = ['deny', 'allow_once', 'allow_session']; break
    case 'ML_APPROVAL': buttons = ['deny', 'allow_once']; break
    case 'ML_APPROVAL_SESSION_ONLY': buttons = ['deny', 'allow_session']; break
    case 'ML_APPROVAL_MEMORY': buttons = ['deny', 'approve']; break
    case 'ML_YESNO': buttons = ['yes', 'no']; break
    case 'ML_CHOICE_2': buttons = ['option1', 'option2']; break
    case 'ML_CHOICE_3': buttons = ['option1', 'option2', 'option3']; break
    case 'ML_QUESTION': reply = 'answer'; break
    case 'ML_MESSAGE': reply = 'reply'; buttons = ['read']; break
    case 'ML_READ': buttons = ['read']; break
  }
  if (platform !== 'darwin' && platform !== 'win32') reply = undefined
  const actions = buttons.map(key => ({ type: 'button', text: labels[key] }))
  return { buttons, reply, options: { actions, ...(reply ? { hasReply: true, replyPlaceholder: 'Antwort' } : {}) } }
}

function monitorPresence(power, changed, platform = process.platform) {
  let locked = power.getSystemIdleState(1) === 'locked'
  let sleeping = false
  function lock(value) {
    if (locked === value) return
    locked = value
    if (!sleeping) changed(locked)
  }
  power.on('lock-screen', () => lock(true))
  power.on('unlock-screen', () => lock(false))
  power.on('suspend', () => {
    sleeping = true
    if (!locked) changed(true)
  })
  power.on('resume', () => {
    sleeping = false
    if (power.getSystemIdleState(1) === 'locked') locked = true
    if (!locked) changed(false)
  })
  // Electron emits lock events only on Windows and macOS.
  if (platform === 'linux') setInterval(() => lock(power.getSystemIdleState(1) === 'locked'), 5000).unref()
  return () => locked || sleeping
}

module.exports = { appId, permission, platformStatus, settingsUrl, shortcuts, monitorPresence }
