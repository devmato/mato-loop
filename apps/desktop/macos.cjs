'use strict'

// Match applyBranding's bounded unread prefix, never arbitrary page text.
function unreadBadge(title) {
  return /^\(([1-9]\d?|99\+)\) /.exec(title)?.[1] || ''
}

async function requestMicrophone(system) {
  const status = system.getMediaAccessStatus('microphone')
  if (status === 'not-determined') return system.askForMediaAccess('microphone')
  return status === 'granted'
}

function macMenu(options, connected, send, tabs = [], hasSession = false) {
  const action = (label, accelerator, command) => ({
    label, accelerator, enabled: connected, click: () => send(command)
  })
  const separator = { type: 'separator' }
  return [
    { label: 'MatoLoop', submenu: [
      { role: 'about', label: 'Über MatoLoop' }, separator,
      action('Einstellungen …', 'Cmd+,', 'settings'), ...options, separator,
      { role: 'services', label: 'Dienste' }, separator,
      { role: 'hide', label: 'MatoLoop ausblenden' }, { role: 'hideOthers', label: 'Andere ausblenden' },
      { role: 'unhide', label: 'Alle einblenden' }, separator, { role: 'quit', label: 'MatoLoop beenden' }
    ] },
    { label: 'Ablage', submenu: [
      action('Neuer Chat', 'Cmd+N', 'new'), action('Tab schließen', 'Cmd+W', 'close'),
      { role: 'close', label: 'Fenster schließen', accelerator: 'Cmd+Shift+W' }
    ] },
    { role: 'editMenu', label: 'Bearbeiten' },
    { label: 'Ansicht', submenu: [
      action('Seitenleiste ein-/ausblenden', 'Cmd+B', 'sidebar'), separator,
      { role: 'reload', label: 'MatoLoop neu laden', accelerator: 'Cmd+Shift+R' },
      { role: 'togglefullscreen', label: 'Vollbildmodus' }
    ] },
    { label: 'Tabs', submenu: [
      ...tabs.map(({ label, active }, i) => ({
        ...action(label, i < 9 ? `Cmd+${i + 1}` : undefined, i + 1), type: 'checkbox', checked: active,
        click(item) { item.checked = active; send(i + 1) }
      })),
      ...(tabs.length && hasSession ? [separator] : []),
      ...(hasSession ? [action('Session-Link kopieren', undefined, 'copy-link'),
        action('Session-ID kopieren', undefined, 'copy-id')] : []),
      ...(!tabs.length && !hasSession ? [{ label: 'Keine offenen Tabs', enabled: false }] : [])
    ] },
    { role: 'windowMenu', label: 'Fenster' }
  ]
}

module.exports = { macMenu, unreadBadge, requestMicrophone }
