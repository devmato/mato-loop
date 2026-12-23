const test = require('node:test')
const assert = require('node:assert/strict')
const { originOf, sameOrigin } = require('./server.cjs')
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

test('page debugger cannot discover or control the desktop or other browser contexts', () => {
  for (const method of ['Target.attachToTarget', 'Target.getTargets', 'Target.createTarget',
    'Browser.close', 'Browser.grantPermissions', 'Storage.getCookies', 'Network.getAllCookies']) {
    assert(!pageCommand(method, {}))
  }
  assert(!pageCommand('Page.navigate', { url: 'file:///local' }))
  assert(pageCommand('Page.navigate', { url: 'https://example.org' }))
})
