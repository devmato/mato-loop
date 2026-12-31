'use strict'

const fs = require('node:fs')
const path = require('node:path')
const { sameOrigin, linkTarget } = require('./server.cjs')

const api = /^\/api(?:\/|$)/
const assets = /^\/(?:assets|themes|icons)\/|\.[^/]+$/
const policy = "default-src 'none'; script-src 'self'; worker-src 'none'; style-src 'self' 'unsafe-inline'; " +
  "img-src 'self' data: blob:; media-src 'self' blob: data:; font-src 'self' data:; connect-src 'self' blob: wss:; " +
  "frame-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
// Unlike srcdoc, a separate document does not inherit the shell's script policy.
const previewPolicy = "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; " +
  "style-src 'unsafe-inline'; img-src data: blob:; font-src data:; connect-src 'none'; " +
  "base-uri 'none'; frame-ancestors 'self'; form-action 'none'"
const previewPage = `<!doctype html><script>
  addEventListener('message', event => {
    if (parent === window || event.source !== parent || event.origin !== location.origin ||
        event.data?.type !== 'matoloop:html-preview' || typeof event.data.html !== 'string') return
    document.open()
    document.write(event.data.html)
    document.close()
  })
</script>`
const types = {
  '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css',
  '.mjs': 'text/javascript', '.wasm': 'application/wasm', '.bcmap': 'application/octet-stream',
  '.pfb': 'application/octet-stream', '.icc': 'application/octet-stream',
  '.woff': 'font/woff', '.woff2': 'font/woff2', '.ttf': 'font/ttf',
  '.svg': 'image/svg+xml', '.png': 'image/png', '.ico': 'image/x-icon', '.webp': 'image/webp'
}

function shellPage(url, origin) {
  if (!sameOrigin(url, origin)) return false
  const { pathname } = new URL(url)
  return pathname === '/index.html' || (!api.test(pathname) && !assets.test(pathname))
}

function instanceSocket(url, origin) {
  const socket = new URL(url)
  return socket.protocol === 'wss:' && !socket.username && !socket.password &&
    `https://${socket.host}` === origin && socket.pathname.startsWith('/api/')
}

async function forward(request, fetch) {
  // Use Chromium's own cookie jar for login, SSE and WSS. Never return an API
  // response as active content or let it redirect the privileged document.
  const response = await fetch(request, {
    credentials: 'include', redirect: 'error', bypassCustomProtocolHandlers: true
  })
  const headers = new Headers({
    'Content-Security-Policy': "sandbox; default-src 'none'; frame-ancestors 'none'",
    'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'no-store'
  })
  const type = response.headers.get('content-type') || ''
  const safe = /^(?:application\/json|text\/(?:plain|event-stream)|image\/(?:png|jpeg|gif|webp|avif|svg\+xml)|(?:audio|video)\/[\w.+-]+)(?:;|$)/i
  headers.set('Content-Type', safe.test(type) ? type : 'application/octet-stream')
  for (const name of ['content-disposition', 'content-range', 'accept-ranges', 'x-skill-executable']) {
    if (response.headers.has(name)) headers.set(name, response.headers.get(name))
  }
  return new Response(response.body, { status: response.status, headers })
}

function indexFiles(files, root, prefix) {
  // Index real package files once. Never turn URL input into a filesystem path.
  for (const entry of fs.readdirSync(root, { recursive: true, withFileTypes: true })) {
    if (!entry.isFile() || !types[path.extname(entry.name)]) continue
    const file = path.join(entry.parentPath, entry.name)
    files.set(prefix + path.relative(root, file).split(path.sep).join('/'), file)
  }
}

function frontend(origin, root, fetch, pdfRoot) {
  const files = new Map()
  indexFiles(files, root, '/')
  if (!files.has('/index.html')) throw new Error('Missing bundled frontend')
  files.set('/pdf-preview.js', path.join(__dirname, 'pdf-preview.js'))
  const pdfPolicy = `default-src 'none'; script-src ${origin}/pdf-preview.js ${origin}/pdfjs/ 'wasm-unsafe-eval'; ` +
    `worker-src ${origin}/pdfjs/build/pdf.worker.min.mjs; connect-src blob: ${origin}/pdfjs/; ` +
    `style-src ${origin}/pdfjs/ 'unsafe-inline'; img-src ${origin}/pdfjs/ data: blob:; ` +
    `font-src ${origin}/pdfjs/standard_fonts/ data: blob:; ` +
    "frame-ancestors 'self'; base-uri 'none'; form-action 'none'"
  return async request => {
    try {
      if (!sameOrigin(request.url, origin) || (request.initiatorOrigin !== undefined &&
          request.initiatorOrigin !== origin)) return Response.error()
      const { pathname } = new URL(request.url)
      if (pathname.startsWith('/api/')) return await forward(request, fetch)
      if (request.method !== 'GET') return Response.error()
      if (pathname === '/pdf-preview.html') {
        const src = new URL(request.url).searchParams.get('src')
        if (linkTarget(src, origin) !== 'pdf') return Response.error()
        return new Response(await fs.promises.readFile(path.join(__dirname, 'pdf-preview.html')), { headers: {
          'Content-Type': types['.html'], 'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer',
          'Content-Security-Policy': pdfPolicy
        } })
      }
      if (pathname === '/html-preview.html') return new Response(previewPage, { headers: {
        'Content-Type': types['.html'], 'Content-Security-Policy': previewPolicy,
        'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'
      } })
      const pdfAsset = pathname.startsWith('/pdfjs/')
      if (pdfAsset && pdfRoot) {
        indexFiles(files, pdfRoot, '/pdfjs/')
        pdfRoot = null
      }
      const file = files.get(shellPage(request.url, origin) ? '/index.html' : pathname)
      if (!file) return new Response(null, { status: 404 })
      return new Response(await fs.promises.readFile(file), { headers: {
        'Content-Type': types[path.extname(file)], 'Content-Security-Policy': pdfAsset ? pdfPolicy : policy,
        'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'no-store'
      } })
    } catch { return Response.error() }
  }
}

module.exports = { frontend, shellPage, instanceSocket }
