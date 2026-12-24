const test = require('node:test')
const assert = require('node:assert/strict')
const { appId, platformStatus, shortcuts } = require('./notifications.cjs')

test('only eligible previews offer the corresponding scope and supported reply field', () => {
  assert.deepEqual(shortcuts('ML_APPROVAL_SESSION').buttons, ['open', 'allow_once', 'allow_session', 'deny'])
  assert.deepEqual(shortcuts('ML_APPROVAL').buttons, ['open', 'allow_once', 'deny'])
  assert.deepEqual(shortcuts('ML_APPROVAL_REVIEW').buttons, [])
  assert.deepEqual(shortcuts('ML_YESNO').buttons, ['open', 'yes', 'no'])
  assert.equal(shortcuts('ML_QUESTION', 'linux').reply, undefined)
  assert.equal(shortcuts('ML_QUESTION', 'win32').reply, 'answer')
  assert.equal(shortcuts('ML_MESSAGE', 'darwin').reply, 'reply')
})

test('Windows checks the packaged desktop identity and distinguishes a missing shortcut from a block', async () => {
  assert.equal(appId, require('./package.json').build.appId)
  for (const [result, status] of [['Enabled', 'granted'], ['DisabledByGroupPolicy', 'denied'], ['Missing', 'unregistered']]) {
    assert.equal(await platformStatus('win32', async () => ({ stdout: `${result}\r\n` })), status)
  }
})

test('Linux distinguishes an absent service from an unavailable probe without promising delivery', async () => {
  assert.equal(await platformStatus('linux', async () => ({})), 'service')
  assert.equal(await platformStatus('linux', async () => { throw Object.assign(Error(), { stderr: 'org.freedesktop.DBus.Error.ServiceUnknown' }) }), 'unavailable')
  assert.equal(await platformStatus('linux', async () => { throw Error('ENOENT') }), 'unknown')
})
