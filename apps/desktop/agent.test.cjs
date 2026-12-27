'use strict'

const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const os = require('node:os')
const path = require('node:path')
const { EventEmitter } = require('node:events')
const { randomUUID } = require('node:crypto')
const test = require('node:test')
const { configureAgent, detectAgent, installationTarget, runInstaller } = require('./agent.cjs')
const { agentRoot } = require('./setup.cjs')
const { instancePartition } = require('./server.cjs')

const origin = 'https://mato.example:8443'
const target = { version: '2026-10-08-a1b2c3d4', revision: 'a1b2c3d4'.repeat(5) }

test('setup pins the full uncached target from the selected origin without cookies or redirects', async () => {
  const result = await installationTarget(origin, (url, options) => {
    assert.equal(url, `${origin}/api/execution-agents/installation-target?component=agent`)
    assert.equal(options.credentials, 'omit')
    assert.equal(options.redirect, 'error')
    assert.equal(options.cache, 'no-store')
    return Response.json(target)
  })
  assert.deepEqual(result, target)
  for (const invalid of [{ ...target, revision: 'main' }, { ...target, version: `${target.version}-dirty` },
    { ...target, revision: 'b'.repeat(40) }]) {
    await assert.rejects(installationTarget(origin, () => Response.json(invalid)), /Invalid installation target/)
  }
  await assert.rejects(installationTarget(origin, () => Response.redirect('https://other.example')))
})

test('rejects unsafe origins before requesting any installation target', async () => {
  for (const value of ['http://mato.example', 'https://user@mato.example', 'https://mato.example;test',
    `${origin}/path`, `${origin}?query`, `${origin}#fragment`]) {
    await assert.rejects(installationTarget(value, () => Response.json(target)), /Invalid instance origin/)
  }
})

async function newRoot(t) {
  const tmp = await fs.mkdtemp(path.join(await fs.realpath(os.tmpdir()), 'desktop-agent-'))
  t.after(() => fs.rm(tmp, { recursive: true, force: true }))
  const root = path.join(tmp, 'Agent installation')
  assert.equal(await detectAgent(root, origin), 'install')
  return root
}

async function installation(t, root) {
  root ??= await newRoot(t)
  await fs.mkdir(root, { mode: 0o700 })
  assert.equal(await detectAgent(root, origin), 'blocked')
  await fs.mkdir(path.join(root, 'data/agent-state'), { recursive: true })
  await fs.writeFile(path.join(root, '.managed-by-matoloop-agent'), '')
  await fs.writeFile(path.join(root, 'install.json'), JSON.stringify({ instanceUrl: origin }))
  await fs.writeFile(path.join(root, 'data/config.json'), '{}')
  return root
}

test('onboarding follows the native installer roots without abandoning a legacy Agent', async t => {
  const home = await newRoot(t)
  const env = { LOCALAPPDATA: home, XDG_DATA_HOME: path.join(home, 'share') }
  for (const [platform, parent, folder, legacy] of [
    ['linux', env.XDG_DATA_HOME, 'matoloop', 'matoloop-agent'],
    ['darwin', path.join(home, 'Library/Application Support'), 'MatoLoop', 'MatoLoop Agent'],
    ['win32', home, 'MatoLoop', 'matoloop-agent'],
  ]) {
    const root = path.join(parent, folder, 'agent')
    assert.equal(agentRoot(platform, home, env), root)
    await fs.mkdir(path.join(parent, legacy), { recursive: true })
    assert.equal(agentRoot(platform, home, env), path.join(parent, legacy))
    await fs.mkdir(root, { recursive: true })
    await fs.writeFile(path.join(root, '.managed-by-matoloop-agent'), '')
    assert.equal(agentRoot(platform, home, env), null)
  }
  assert.equal(agentRoot('linux', home, { ...env, MATOLOOP_AGENT_INSTALL_ROOT: home }), home)
})

test('Windows setup never re-installs or pairs another instance or an existing DPAPI identity', async t => {
  const root = await installation(t)
  await fs.writeFile(path.join(root, 'installer.ps1'), '')
  assert.equal(await detectAgent(root, 'https://mato.example', true), 'different')
  assert.equal(await detectAgent(root, origin, true), 'pair')
  await fs.writeFile(path.join(root, 'data/agent-state/credential.dat'), '')
  assert.equal(await detectAgent(root, origin, true), 'preserve')
})

test('Unix pairing respects managed runtime links, rejects escapes and preserves pending state',
  { skip: process.platform === 'win32' }, async t => {
    const root = await installation(t)
    for (const name of ['bin/matoloop-agent', 'installer.py', 'tools/python', 'venvs/current/bin/matoloop-agent']) {
      await fs.mkdir(path.dirname(path.join(root, name)), { recursive: true })
      await fs.writeFile(path.join(root, name), '')
    }
    await fs.symlink('../tools/python', path.join(root, 'bin/python'))
    await fs.symlink('venvs/current', path.join(root, 'venv'))
    assert.equal(await detectAgent(root, origin), 'pair')
    await fs.unlink(path.join(root, 'bin/python'))
    await fs.symlink(process.execPath, path.join(root, 'bin/python'))
    assert.equal(await detectAgent(root, origin), 'blocked')
    await fs.writeFile(path.join(root, 'data/agent-state/credential.json'), '', { mode: 0 })
    assert.equal(await detectAgent(root, origin), 'preserve')
  })

async function packaged(t, root) {
  await installation(t, root)
  if (process.platform === 'win32') return fs.writeFile(path.join(root, 'installer.ps1'), '')
  const runtime = process.platform === 'darwin' ? 'MatoLoop Agent.app/Contents/MacOS/matoloop-agent' : 'bin/matoloop-agent'
  for (const name of ['bin/matoloop-agent', 'installer.py', `venvs/current/${runtime}`]) {
    await fs.mkdir(path.dirname(path.join(root, name)), { recursive: true })
    await fs.writeFile(path.join(root, name), '')
  }
  await fs.writeFile(path.join(root, 'venvs/current/revision.txt'), target.revision)
  await fs.symlink('venvs/current', path.join(root, 'venv'))
}

const supported = { skip: process.platform === 'darwin' && process.arch !== 'arm64' }
function desktop() {
  const events = []
  const account = { username: 'test', userId: randomUUID() }
  const agent = { id: randomUUID(), pairingState: 'pending' }
  const pairingToken = 'a'.repeat(64)
  const cookies = new EventEmitter()
  const profile = { cookies, fetch(url, options) {
    if (options.redirect !== 'error' || !options.bypassCustomProtocolHandlers) throw new Error('unsafe request')
    if (url === `${origin}/api/execution-agents/installation-target?component=agent`) return Response.json(target)
    if (options.credentials !== 'include') throw new Error('missing login')
    if (url === `${origin}/api/auth/me`) return Response.json(account)
    if (url === `${origin}/api/execution-agents` && options.method === 'POST') {
      events.push('create')
      return Response.json({ agent, pairingToken, websocketUrl: 'wss://untrusted.example' }, { status: 201 })
    }
    throw new Error('unexpected request')
  } }
  const win = { isDestroyed: () => false, setProgressBar() {},
    webContents: { isDestroyed: () => false, session: profile, getURL: () => `${origin}/chat` } }
  const electron = {
    app: { isPackaged: false },
    session: { fromPartition: key => key === instancePartition(origin, false) ? profile : null },
    dialog: { showMessageBox(_win, options) {
      if (options.type === 'warning') events.push('consent')
      if (options.type === 'error') events.push('error')
      return { response: 1 }
    } },
  }
  return { win, electron, events, cookies, account, agent, pairingToken }
}

test('only create after confirmed installation and pair via stdin without renderer, environment or argv secrets', supported, async t => {
  const root = await newRoot(t)
  const { win, electron, events, agent, pairingToken } = desktop()
  let line
  await configureAgent(win, origin, true, electron, root, async (dir, folder, server, revision, pairing) => {
    if (!pairing) {
      events.push(['install', server, revision])
      return packaged(t, folder)
    }
    return runInstaller(dir, folder, server, revision, pairing, (_exe, args, options) => {
      events.push(['pair', server, revision])
      assert.equal(options.env.MATOLOOP_DESKTOP_NONINTERACTIVE, '1')
      assert.equal(JSON.stringify([args, options]).includes(pairingToken), false)
      const child = new EventEmitter()
      child.stdin = new EventEmitter()
      child.stdin.end = value => { line = value; child.emit('close', 0) }
      return child
    })
  })
  assert.deepEqual(events, ['consent', ['install', origin, target.revision], 'create', ['pair', origin, target.revision]])
  assert.equal(line, JSON.stringify({ agentId: agent.id, pairingToken }) + '\n')
})

test('cancelled consent, changed account, closed window or concurrent pairing never create a new agent', supported, async t => {
  const root = await newRoot(t)
  await packaged(t, root)
  for (const change of ['cancel', 'account', 'session', 'close', 'credential']) {
    const { win, electron, events, cookies, account } = desktop()
    electron.dialog.showMessageBox = async (_win, options) => {
      if (options.type !== 'warning') return
      events.push('consent')
      if (change === 'account') account.userId = randomUUID()
      if (change === 'session') cookies.emit('changed', {}, { httpOnly: true })
      if (change === 'close') win.isDestroyed = () => true
      if (change === 'credential') await fs.writeFile(path.join(root, 'data/agent-state/credential.json'), '')
      return { response: change === 'cancel' ? 0 : 1 }
    }
    await configureAgent(win, origin, false, electron, root, () => events.push('pair'))
    assert.deepEqual(events, ['consent'], change)
  }
})
