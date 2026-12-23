'use strict'

const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const os = require('node:os')
const path = require('node:path')
const test = require('node:test')
const { detectAgent, installationTarget } = require('./agent.cjs')

const origin = 'https://mato.example:8443'
const target = { version: '2026-10-08-a1b2c3d4', revision: 'a1b2c3d4'.repeat(5) }

test('setup pins the full uncached target from the selected origin without cookies or redirects', async () => {
  const result = await installationTarget(origin, (url, options) => {
    assert.equal(url, `${origin}/api/execution-agents/installation-target`)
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

async function installation(t) {
  const tmp = await fs.mkdtemp(path.join(await fs.realpath(os.tmpdir()), 'desktop-agent-'))
  t.after(() => fs.rm(tmp, { recursive: true, force: true }))
  const root = path.join(tmp, 'Agent installation')
  assert.equal(await detectAgent(root, origin), 'install')
  await fs.mkdir(root, { mode: 0o700 })
  assert.equal(await detectAgent(root, origin), 'blocked')
  await fs.mkdir(path.join(root, 'data/agent-state'), { recursive: true })
  await fs.writeFile(path.join(root, '.managed-by-matoloop-agent'), '')
  await fs.writeFile(path.join(root, 'install.json'), JSON.stringify({ instanceUrl: origin }))
  await fs.writeFile(path.join(root, 'data/config.json'), '{}')
  return root
}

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
