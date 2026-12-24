'use strict'

const fs = require('node:fs')

function restoreWindow(file, screen) {
  try {
    const { x, y, width, height, maximized } = JSON.parse(fs.readFileSync(file, 'utf8'))
    if (![x, y, width, height].every(Number.isSafeInteger) || width < 480 || height < 420 ||
        [x, y, width, height].some(n => Math.abs(n) > 100000)) return null
    // Keep the title bar reachable after unplugging a display or changing resolution.
    const area = screen.getDisplayMatching({ x, y, width, height }).workArea
    return {
      bounds: {
        x: Math.max(area.x, Math.min(x, area.x + area.width - width)),
        y: Math.max(area.y, Math.min(y, area.y + area.height - height)),
        width: Math.min(width, area.width), height: Math.min(height, area.height)
      },
      maximized: maximized === true
    }
  } catch { return null }
}

function saveWindow(file, win) {
  if (!win || win.isDestroyed()) return
  try {
    const state = { ...win.getNormalBounds(), maximized: win.isMaximized() }
    fs.writeFileSync(file, JSON.stringify(state), { mode: 0o600 })
  } catch { /* Window placement is optional. */ }
}

module.exports = { restoreWindow, saveWindow }
