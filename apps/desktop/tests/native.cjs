// Run only with an isolated home and the Agent's locked Python environment.
const { app, BrowserWindow } = require('electron')
const { spawn } = require('node:child_process')
const { once } = require('node:events')
const { createInterface } = require('node:readline')
const { randomUUID } = require('node:crypto')
const assert = require('node:assert/strict')
const { desktopBrowser } = require('../browser.cjs')

app.enableSandbox()
app.whenReady().then(async () => {
  const win = new BrowserWindow({ width: 900, height: 700 })
  const browser = desktopBrowser(win, 'https://test.invalid')
  const sessionId = randomUUID(), agentId = randomUUID()
  assert(await browser.prepare({ sessionId, agentId }))
  const child = spawn(process.argv[2], [require.resolve('./native.py'), sessionId, agentId], {
    stdio: ['pipe', 'pipe', 'inherit']
  })
  const finished = once(child, 'exit')
  let state
  for await (const line of createInterface({ input: child.stdout })) {
    const data = JSON.parse(line)
    if (state) assert(!browser.show(state))
    state = { ...data, x: 10, y: 80, width: 640, height: 480 }
    assert(!browser.show({ ...state, nativeView: randomUUID() }))
    assert(browser.show(state))
    const visible = win.contentView.children.filter(view => view.getBounds().x >= 0)
    assert.equal(visible.length, data.manual ? 1 : 2)
    assert.notEqual(visible[0].webContents.session, win.webContents.session)
    assert.equal(await visible[0].webContents.executeJavaScript('typeof window.require'), 'undefined')
    child.stdin.write('ok\n')
  }
  const [code] = await finished
  assert.equal(code, 0)
  assert(state)
  browser.close()
  console.log('Native tab, input lock, isolation and Playwright passed')
  app.exit(0)
}).catch(error => { console.error(error); app.exit(1) })
setTimeout(() => app.exit(2), 45000)
