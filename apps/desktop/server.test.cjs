const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { originOf, sameOrigin, instancePartition } = require('./server.cjs')
const { frontend, shellPage, instanceSocket } = require('./frontend.cjs')
const { updateOffer, verifyInstaller } = require('./updates.cjs')
const { pageCommand } = require('./browser.cjs')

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

test('only a newer official build matching the exact instance revision can offer a download', async () => {
  const installed = { revision: 'a'.repeat(40), version: '2026-01-01-aaaaaaaa', build: 10 }
  const target = { revision: 'b'.repeat(40), version: '2026-01-01-bbbbbbbb', url: 'https://other.invalid/' }
  const base = `https://github.com/devmato/mato-loop/releases/download/native-${target.revision}/matoloop-desktop-${target.revision}`
  const check = (release, platform = 'linux-x64') => updateOffer(installed, target, platform, url => {
    assert.equal(url, `${base}.json`)
    return Response.json(release)
  })
  const release = { ...target, build: 11 }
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

test('page debugger cannot discover or control the desktop or other browser contexts', () => {
  for (const method of ['Target.attachToTarget', 'Target.getTargets', 'Target.createTarget',
    'Browser.close', 'Browser.grantPermissions', 'Storage.getCookies', 'Network.getAllCookies']) {
    assert(!pageCommand(method, {}))
  }
  assert(!pageCommand('Page.navigate', { url: 'file:///local' }))
  assert(pageCommand('Page.navigate', { url: 'https://example.org' }))
})
