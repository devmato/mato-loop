const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { originOf, sameOrigin, instancePartition, linkTarget } = require('./server.cjs')
const { frontend, shellPage, instanceSocket } = require('./frontend.cjs')
const { checkUpdates, scheduleUpdate, updateOffer, verifyInstaller } = require('./updates.cjs')
const { desktopSetup, useSetupProfile } = require('./setup.cjs')
const { pageCommand, captureHiddenPage } = require('./browser.cjs')

test('only explicit HTTPS instances can use the native bridge', () => {
  const origin = originOf('https://Example.org:8443/')
  assert.equal(origin, 'https://example.org:8443')
  assert(sameOrigin(`${origin}/chat?session=1`, origin))
  for (const value of ['file:///tmp/site', 'http://example.org', 'https://' + 'user' + '@example.org',
    'https://example.org/path', 'https://example.org/?token=test']) assert.equal(originOf(value), null)
  for (const value of ['https://example.org', 'https://example.org.invalid:8443', `blob:${origin}/id`]) {
    assert(!sameOrigin(value, origin))
  }
})

test('only instance previews stay local and external links use approved protocols', () => {
  const origin = 'https://test.invalid'
  const id = 'a15d5245-e837-465e-9346-5f362cb03e24'
  assert.equal(linkTarget(`${origin}/api/workspace/files/content?path=image.png`, origin), 'image')
  assert.equal(linkTarget(`${origin}/api/workspace/files/provided/${id}/${id}/0/content`, origin), 'image')
  assert.equal(linkTarget(`${origin}/print/markdown?path=file.md`, origin), 'print')
  assert.equal(linkTarget(`blob:${origin}/${id}`, origin), 'pdf')
  assert.equal(linkTarget('https://idp.invalid/authorize', origin), 'browser')
  assert.equal(linkTarget('mailto:demo@example.test', origin), 'mail')
  for (const link of [`blob:https://other.invalid/${id}`, `blob:${origin}/${id}"`,
    'mailto:demo@example.test?attach=file', 'javascript:alert(1)', 'file:///tmp/file']) {
    assert.equal(linkTarget(link, origin), null)
  }
})

test('only the bundle supplies the document and code; API and socket stay on the instance', async t => {
  const origin = 'https://test.invalid:8443'
  assert.notEqual(instancePartition(origin, true), instancePartition(origin, false))
  const root = fs.mkdtempSync(path.join(require('node:os').tmpdir(), 'matoloop-'))
  t.after(() => fs.rmSync(root, { recursive: true }))
  fs.writeFileSync(path.join(root, 'index.html'), 'local')
  const calls = []
  const serve = frontend(origin, root, (request, options) => {
    calls.push([request.url, options])
    return new Response('remote', { headers: { 'Content-Type': 'text/javascript', Refresh: '0' } })
  })
  const page = await serve(new Request(`${origin}/chat?session=1`))
  assert.equal(await page.text(), 'local')
  assert.match(page.headers.get('content-security-policy'), /worker-src 'none'/)
  assert.match(page.headers.get('content-security-policy'), /script-src 'self';/)
  const pdfUrl = `${origin}/pdf-preview.html?src=blob:${origin}/a15d5245-e837-465e-9346-5f362cb03e24`
  const pdf = await serve(new Request(pdfUrl))
  assert.match(await pdf.text(), /src="\/pdf-preview.js"/)
  assert.match(pdf.headers.get('content-security-policy'), /frame-ancestors 'self'/)
  assert.equal((await serve(new Request(pdfUrl.replace('blob:', '')))).type, 'error')
  const previewUrl = `${origin}/html-preview.html`
  assert(!shellPage(previewUrl, origin))
  const preview = await serve(new Request(previewUrl))
  const policy = preview.headers.get('content-security-policy')
  assert.match(policy, /sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline';/)
  assert.match(policy, /connect-src 'none'; base-uri 'none'; frame-ancestors 'self';/)
  assert.equal((await serve(new Request(`${origin}/sw.js`))).status, 404)
  assert.equal((await serve(new Request('https://other.invalid/api/'))).type, 'error')
  const url = `${origin}/api/auth/login`
  assert(!shellPage(url, origin))
  const api = await serve(new Request(url, { method: 'POST' }))
  assert.deepEqual(calls, [[url, { credentials: 'include', redirect: 'error', bypassCustomProtocolHandlers: true }]])
  assert.equal(api.headers.get('content-type'), 'application/octet-stream')
  assert(!api.headers.has('refresh'))
  assert(instanceSocket('wss://test.invalid:8443/api/terminals/1', origin))
  assert(!instanceSocket('wss://test.invalid/api/terminals/1', origin))
})

test('only the installed app uses the setup profile, and never abandons existing macOS sessions',
  { skip: process.platform === 'win32' }, t => {
    const home = fs.mkdtempSync(path.join(fs.realpathSync(require('node:os').tmpdir()), "user's home-"))
    t.after(() => fs.rmSync(home, { recursive: true }))
    const base = path.join(home, 'Library/Application Support/MatoLoop')
    const exe = path.join(base, 'desktop/MatoLoop.app/Contents/MacOS/MatoLoop')
    const profile = path.join(base, 'data/desktop')
    for (const dir of [path.dirname(exe), profile]) fs.mkdirSync(dir, { recursive: true })
    fs.writeFileSync(exe, '')
    fs.writeFileSync(path.join(profile, '.matoloop-profile'), '')
    const marker = path.join(base, 'desktop/install.json')
    fs.writeFileSync(marker, JSON.stringify({ component: 'desktop', mode: 'auto', revision: 'a'.repeat(40), build: 1, instanceUrl: 'https://test.invalid' }))
    const setup = desktopSetup('darwin', home, {}, exe)
    assert.equal(setup.origin, 'https://test.invalid')
    assert.equal(setup.base, base)
    const paths = {}
    const app = { getPath: () => base, setPath: (key, value) => { paths[key] = value }, commandLine: { hasSwitch: () => false } }
    useSetupProfile(app, setup)
    assert.deepEqual(paths, { userData: profile, sessionData: profile })
    fs.mkdirSync(path.join(base, 'Partitions'))
    useSetupProfile({ ...app, setPath: assert.fail }, setup)
    assert.equal(desktopSetup('darwin', home, {}, __filename), null)
    fs.writeFileSync(marker, 'auto\nlocal\n')
    assert.equal(desktopSetup('darwin', home, {}, exe), null)
  })

test('adopted Windows Desktop follows offline source changes only at a known program location', t => {
  const home = fs.mkdtempSync(path.join(fs.realpathSync(require('node:os').tmpdir()), 'matoloop-'))
  t.after(() => fs.rmSync(home, { recursive: true }))
  const file = path.join(home, 'MatoLoop/desktop-install.json')
  const exe = path.join(home, 'Programs/MatoLoop/MatoLoop.exe')
  for (const dir of [file, exe]) fs.mkdirSync(path.dirname(dir), { recursive: true })
  fs.writeFileSync(exe, '')
  const installed = { revision: 'a'.repeat(40), build: 1 }
  const read = () => desktopSetup('win32', home, { LOCALAPPDATA: home }, exe, installed)
  for (const mode of ['github', 'auto', 'local']) {
    fs.writeFileSync(file, JSON.stringify({ ...installed, layout: 'programs', instanceUrl: 'https://test.invalid', mode }))
    assert.equal(read()?.mode, mode === 'local' ? undefined : mode)
  }
  fs.writeFileSync(file, JSON.stringify({ ...installed, layout: '../Programs/MatoLoop', instanceUrl: 'https://test.invalid', mode: 'auto' }))
  assert.equal(read(), null)
})

test('Desktop resolves its own component target through the instance session', async () => {
  const origin = 'https://test.invalid'
  await assert.rejects(checkUpdates({ fetch(url, options) {
    assert.equal(url, `${origin}/api/execution-agents/installation-target?component=desktop`)
    assert.equal(options.bypassCustomProtocolHandlers, true)
    throw new Error('Instance offline')
  } }, origin), /Instance offline/)
})

test('a changed hint expedites one check and one retry without repeating on reconnect', async t => {
  t.mock.timers.enable({ apis: ['Date', 'setTimeout'] })
  const checks = []
  let revision = 'a'.repeat(40)
  const timing = {}
  const check = async () => {
    checks.push(Date.now())
    // The target endpoint can lag behind the stream during a rollout.
    return { revision: checks.length === 2 ? 'a'.repeat(40) : revision, retry: checks.length > 2 }
  }
  const advance = async ms => {
    t.mock.timers.tick(ms)
    await new Promise(resolve => setImmediate(resolve))
  }
  scheduleUpdate(timing, check)
  await advance(0)
  scheduleUpdate(timing, check, revision)
  revision = 'b'.repeat(40)
  scheduleUpdate(timing, check, revision)
  await advance(3000)
  scheduleUpdate(timing, check, revision)
  await advance(30000)
  await advance(60000)
  assert.deepEqual(checks, [0, 3000, 33000])
})

test('only a newer official build matching the exact instance revision can offer a download', async () => {
  const installed = { revision: 'a'.repeat(40), version: '2026-01-01-aaaaaaaa', build: 10 }
  const target = { revision: 'b'.repeat(40), version: '2026-01-01-bbbbbbbb', url: 'https://other.invalid/' }
  const base = `https://github.com/devmato/mato-loop/releases/download/native-${target.revision}/matoloop-desktop-${target.revision}`
  const check = (release, platform = 'linux-x64', mode, zipStatus = 404) => updateOffer(installed, target, platform, (url, options) => {
    if (options.method === 'HEAD') {
      assert.equal(url, `${base}-macos-arm64.zip`)
      return new Response(null, { status: zipStatus })
    }
    assert.equal(url, `${base}.json`)
    return Response.json(release)
  }, mode)
  const release = { ...target, build: 11 }
  for (const [platform, mode] of [['darwin-arm64', 'auto'], ['darwin-arm64', 'local'],
    ['linux-x64', 'local'], ['linux-x64', 'github'], ['win32-x64', 'github']]) {
    assert.deepEqual((await check(release, platform, mode)).target,
      { revision: target.revision, version: target.version, action: 'setup' })
  }
  assert.equal(await check(release, 'darwin-arm64', 'github'), null)
  assert.equal((await check(release, 'darwin-arm64', 'github', 200)).target.action, 'setup')
  assert.equal(await check({ ...release, build: 9 }, 'darwin-arm64', 'auto'), null)
  assert.equal(await check(release, 'linux-x64', 'checkout'), null)
  const legacy = await check(release)
  assert.equal(legacy.url, `${base}-linux-x64.AppImage`)
  assert.equal(legacy.target.action, 'manual')
  const sha512 = Buffer.alloc(64).toString('base64')
  release.sha512 = Object.fromEntries(['linux-x64.AppImage', 'windows-x64.exe', 'linux-x64.deb', 'macos-arm64.dmg']
    .map(asset => [`matoloop-desktop-${target.revision}-${asset}`, sha512]))
  for (const platform of ['linux-x64', 'win32-x64', 'linux-deb', 'darwin-arm64']) {
    const offer = await check(release, platform)
    assert.equal(offer.target.action, ['linux-x64', 'win32-x64'].includes(platform) ? 'download' : 'manual')
    assert.equal(offer.version, '1.0.11')
    assert.equal(offer.target.url, undefined)
    if (platform === 'linux-deb') assert.equal(offer.url, `${base}-linux-x64.deb`)
  }
  for (const release of [{ ...target, build: 9 }, { ...target, build: 10 },
    { ...target, build: 11, revision: 'bbbbbbbb' + 'c'.repeat(32) }]) assert.equal(await check(release), null)
})

test('rejects an installer changed between download and restart', async () => {
  const updater = { installerPath: __filename }
  await assert.rejects(verifyInstaller({ updater, sha512: Buffer.alloc(64).toString('base64') }), /checksum/)
})

test('a hidden tab retries a missing surface and an empty frame without showing the tab', async () => {
  const frame = { isEmpty: () => false }
  const frames = [{ isEmpty: () => true }, frame]
  const contents = {
    async capturePage(_, options) {
      if (this.backgroundThrottling !== false) throw new Error('Current display surface not available for capture')
      return options.stayHidden && frames.shift()
    }
  }
  assert.equal(await captureHiddenPage(contents), frame)
})

test('page debugger cannot discover or control the desktop or other browser contexts', () => {
  for (const method of ['Target.attachToTarget', 'Target.getTargets', 'Target.createTarget',
    'Browser.close', 'Browser.grantPermissions', 'Storage.getCookies', 'Network.getAllCookies']) {
    assert(!pageCommand(method, {}))
  }
  assert(!pageCommand('Page.navigate', { url: 'file:///local' }))
  assert(pageCommand('Page.navigate', { url: 'https://example.org' }))
})
