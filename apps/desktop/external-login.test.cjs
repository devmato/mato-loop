'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const { externalLoginTarget, loginNavigation } = require('./external-login.cjs')

const origin = 'https://mato.example:8443'
const provider = '0f8fad5b-d9cb-469f-a165-70867728950e'

test('only external login starts on the instance open the login window', () => {
  assert.deepEqual(externalLoginTarget(`${origin}/api/auth/external/${provider}/login?redirect=%2Fchat#x`, origin),
    { url: `${origin}/api/auth/external/${provider}/login?redirect=%2Fchat`, operation: 'login' })
  assert.equal(externalLoginTarget(`${origin}/api/auth/external/${provider}/link`, origin).operation, 'link')
  for (const url of [`https://other.example/api/auth/external/${provider}/login`,
    `${origin}/api/auth/external/${provider}/callback`, `${origin}/api/auth/external/x/login`,
    `${origin}/api/auth/external/${provider}/login/extra`, `${origin}/api/auth/entra/callback`, `${origin}/login`]) {
    assert.equal(externalLoginTarget(url, origin), null, url)
  }
})

test('the login window reaches the instance only through the callback and stops at the app route', () => {
  assert.equal(loginNavigation('https://login.microsoftonline.com/tenant/oauth2/v2.0/authorize', origin, false), 'allow')
  assert.equal(loginNavigation(`${origin}/api/auth/entra/callback?state=s&code=c`, origin, false), 'callback')
  for (const url of [`${origin}/`, 'http://login.microsoftonline.com/', 'https://user:pw@login.example/',
    'file:///etc/passwd', 'javascript:alert(1)']) assert.equal(loginNavigation(url, origin, false), 'block', url)
  assert.deepEqual(loginNavigation(`${origin}/chat?authLinked=1`, origin, true), { route: '/chat?authLinked=1' })
  assert.equal(loginNavigation(`${origin}/api/auth/me`, origin, true), 'block')
})
