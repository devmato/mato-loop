const test = require('node:test')
const assert = require('node:assert/strict')
const { unreadBadge, macMenu, requestMicrophone } = require('./macos.cjs')
const { sessionReference } = require('./server.cjs')
const { restoreWindow, saveWindow } = require('./window-state.cjs')
const fs = require('node:fs')
const path = require('node:path')
const os = require('node:os')

test('only the unread prefix reaches the Dock and reading clears it', () => {
  assert.deepEqual(['(3) Work', '(99+) Work', 'Work', '(private) Work'].map(unreadBadge), ['3', '99+', '', ''])
})

test('Tabs uses actual titles and only assigns shortcuts to the first nine entries', () => {
  const tabs = Array.from({ length: 10 }, (_, i) => ({ label: `Session ${i} · Projekt`, active: i === 9 }))
  const menu = macMenu([], true, () => {}, tabs).find(item => item.label === 'Tabs').submenu
  assert.deepEqual(menu.map(({ label, checked }) => ({ label, active: checked })), tabs)
  assert.deepEqual(menu.slice(-2).map(item => item.accelerator), ['Cmd+9', undefined])
})

test('session copying accepts only the current chat and drops unrelated URL data', () => {
  const origin = 'https://test.invalid:8443'
  const id = '42000000-0000-4000-8000-000000000001'
  const project = '42000000-0000-4000-8000-000000000002'
  const url = `${origin}/chat?session=${id}&project=${project}&message=other#fragment`
  assert.deepEqual(sessionReference(url, origin), { id, link: `${origin}/?project=${project}&session=${id}` })
  assert.equal(sessionReference(url, 'https://else.invalid'), null)
  assert.equal(sessionReference(`${origin}/settings?session=${id}`, origin), null)
  assert.equal(sessionReference(`${origin}/?new=1`, origin), null)
})

test('only an undecided microphone permission triggers a macOS request', async () => {
  const calls = []
  const system = { askForMediaAccess(type) { calls.push(type); return true } }
  for (const status of ['not-determined', 'granted', 'denied', 'restricted', 'unknown']) {
    system.getMediaAccessStatus = () => status
    assert.equal(await requestMicrophone(system), ['not-determined', 'granted'].includes(status))
  }
  assert.deepEqual(calls, ['microphone'])
})

test('the normal window remains reachable when its external display is disconnected', t => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'matoloop-window-'))
  t.after(() => fs.rmSync(dir, { recursive: true }))
  const file = path.join(dir, 'window.json')
  saveWindow(file, {
    isDestroyed: () => false, isMaximized: () => true,
    getNormalBounds: () => ({ x: -1800, y: -300, width: 1400, height: 600 })
  })
  const workArea = { x: 0, y: 30, width: 1280, height: 800 }
  assert.deepEqual(restoreWindow(file, { getDisplayMatching: () => ({ workArea }) }), {
    bounds: { x: 0, y: 30, width: 1280, height: 600 }, maximized: true
  })
})
