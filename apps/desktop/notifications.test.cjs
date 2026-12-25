const test = require('node:test')
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { appId, monitorPresence, platformStatus, shortcuts } = require('./notifications.cjs')

test('waking a locked desktop does not renew presence before unlock', () => {
  const power = new EventEmitter()
  power.getSystemIdleState = () => 'active'
  const states = []
  const suspended = monitorPresence(power, () => {}, 'darwin')
  for (const event of ['suspend', 'lock-screen', 'resume', 'unlock-screen']) {
    power.emit(event)
    states.push(suspended())
  }
  assert.deepEqual(states, [true, true, true, false])
})

test('native actions depend on the offered decisions, not the preview text', () => {
  assert.deepEqual(shortcuts('ML_APPROVAL_SESSION', 'darwin').buttons, ['deny', 'allow_once', 'allow_session'])
  assert.deepEqual(shortcuts('ML_APPROVAL').buttons, ['deny', 'allow_once'])
  assert.deepEqual(shortcuts('ML_APPROVAL_SESSION_ONLY').buttons, ['deny', 'allow_session'])
  assert.deepEqual(shortcuts('ML_APPROVAL_MEMORY').buttons, ['deny', 'approve'])
  assert.deepEqual(shortcuts('ML_APPROVAL_REVIEW').buttons, [])
  assert.deepEqual(shortcuts('ML_YESNO').buttons, ['yes', 'no'])
  assert.deepEqual(shortcuts('ML_CHOICE_3').buttons, ['option1', 'option2', 'option3'])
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
