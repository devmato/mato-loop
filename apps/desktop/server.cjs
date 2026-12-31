'use strict'

const { createHash } = require('node:crypto')

function instancePartition(origin, bundled) {
  // Never reuse a remote PWA's cache, service workers or origin storage.
  const key = createHash('sha256').update(origin).digest('hex')
  return `persist:${bundled ? 'bundled' : 'instance'}-${key}`
}

function originOf(value) {
  if (typeof value !== 'string' || value.length > 2048) return null
  try {
    const url = new URL(value)
    if (url.protocol !== 'https:' || url.username || url.password || url.port === '0' ||
        url.pathname !== '/' || url.search || url.hash) return null
    return url.origin
  } catch { return null }
}

function sameOrigin(value, origin) {
  try {
    const url = new URL(value)
    return url.protocol === 'https:' && url.origin === origin && !url.username && !url.password
  } catch { return false }
}

const uuid = /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/i

// Rebuild the link instead of copying search, fragment or transient tool state.
function sessionReference(url, server) {
  if (!sameOrigin(url, server)) return null
  const { pathname, searchParams } = new URL(url)
  const id = searchParams.get('session')
  if (!['/', '/chat'].includes(pathname) || !uuid.test(id) || searchParams.getAll('session').length !== 1) return null
  const link = new URL(server)
  const project = searchParams.get('project')
  if (uuid.test(project)) link.searchParams.set('project', project)
  link.searchParams.set('session', id)
  return { id, link: link.href }
}

function linkTarget(value, origin) {
  let url
  try { url = new URL(value) } catch { return null }
  if (url.username || url.password) return null
  if (url.protocol === 'mailto:') {
    // Never pass arbitrary mail client options or headers to the OS.
    if (!/^[\w.+][\w.+-]*@[\w.-]+$/.test(url.pathname) || url.host || url.hash ||
        [...url.searchParams.keys()].some(key => !['subject', 'body'].includes(key.toLowerCase())) ||
        /%00|%0[ad]/i.test(url.search)) return null
    return 'mail'
  }
  const blobPrefix = `blob:${origin}/`
  if (value.startsWith(blobPrefix) && uuid.test(value.slice(blobPrefix.length))) return 'pdf'
  if (!['https:', 'http:'].includes(url.protocol)) return null
  if (sameOrigin(value, origin)) {
    if (url.pathname === '/print/markdown') return 'print'
    if (/^\/api\/workspace\/files\/(?:revisions\/[\w-]+\/|provided\/[\da-f-]+\/[\da-f-]+\/\d+\/)?content$/i.test(url.pathname) ||
        /^\/api\/sessions\/[\da-f-]+\/(?:messages|queue)\/[\da-f-]+\/attachments\/[\da-f-]+$/i.test(url.pathname)) return 'image'
  }
  return 'browser'
}

module.exports = { originOf, sameOrigin, sessionReference, instancePartition, linkTarget }
