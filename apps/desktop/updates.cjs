const { app } = require('electron')

function initUpdates() {
  if (!app.isPackaged) return

  // CI artifacts have no trusted signing identity or release feed. Do not
  // check for updates or let a cached download install on exit.
  const { autoUpdater } = require('electron-updater')
  autoUpdater.autoDownload = false
  autoUpdater.autoInstallOnAppQuit = false
}

module.exports = { initUpdates }
