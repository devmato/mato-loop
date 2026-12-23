'use strict'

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

module.exports = { originOf, sameOrigin }
