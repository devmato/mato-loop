'use strict'

const fs = require('node:fs')
const path = require('node:path')

function loginItem(app) {
  if (process.platform !== 'linux') return {
    enabled: app.getLoginItemSettings().openAtLogin,
    set: openAtLogin => app.setLoginItemSettings({ openAtLogin })
  }
  const dir = path.join(app.getPath('appData'), 'autostart')
  const file = path.join(dir, 'matoloop-desktop.desktop')
  const exe = process.env.APPIMAGE || process.execPath
  const entry = `[Desktop Entry]\nType=Application\nName=MatoLoop\nExec="${exe}"\n`
  const owned = () => fs.lstatSync(file).isFile() && fs.readFileSync(file, 'utf8') === entry
  let enabled = false
  try { enabled = owned() } catch { /* Not installed or not owned. */ }
  return {
    enabled,
    set(value) {
      if (!value) {
        if (owned()) fs.unlinkSync(file)
        return
      }
      if (!path.isAbsolute(exe) || /[\r\n"`$%\\]/.test(exe)) throw Error()
      fs.mkdirSync(dir, { recursive: true })
      fs.writeFileSync(file, entry, { flag: 'wx', mode: 0o600 })
    }
  }
}
module.exports = { loginItem }
