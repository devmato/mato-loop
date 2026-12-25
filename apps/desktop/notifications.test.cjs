const test = require('node:test')
const assert = require('node:assert/strict')
const { appId, platformStatus, shortcuts } = require('./notifications.cjs')

test('only eligible previews offer the corresponding scope and supported reply field', () => {
  assert.deepEqual(shortcuts('ML_APPROVAL_SESSION', 'Lesen: /work', 'darwin').buttons, ['deny', 'allow_once', 'allow_session'])
  assert.deepEqual(shortcuts('ML_APPROVAL', 'Lesen: /work').buttons, ['deny', 'allow_once'])
  assert.deepEqual(shortcuts('ML_APPROVAL', 'a'.repeat(181)).buttons, [])
  assert.deepEqual(shortcuts('ML_APPROVAL_SESSION', 'Lesen\n\nZiel: /work').buttons, [])
  assert.deepEqual(shortcuts('ML_APPROVAL_REVIEW', 'Prüfen').buttons, [])
  assert.deepEqual(shortcuts('ML_YESNO').buttons, ['yes', 'no'])
  assert.deepEqual(shortcuts('ML_CHOICE_3').buttons, ['option1', 'option2', 'option3'])
  assert.equal(shortcuts('ML_QUESTION', 'Wann?', 'linux').reply, undefined)
  assert.equal(shortcuts('ML_QUESTION', 'Wann?', 'win32').reply, 'answer')
  assert.equal(shortcuts('ML_MESSAGE', 'Hallo', 'darwin').reply, 'reply')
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
