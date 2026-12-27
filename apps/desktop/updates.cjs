'use strict'

const { installationTarget, readJson } = require('./agent.cjs')
const assets = {
  'linux-x64': 'linux-x64.AppImage',
  'linux-deb': 'linux-x64.deb',
  'win32-x64': 'windows-x64.exe',
  'darwin-arm64': 'macos-arm64.dmg'
}

function validBuild(value) {
  return Number.isSafeInteger(value?.build) && value.build > 0 &&
    typeof value.revision === 'string' && /^[0-9a-f]{40}$/.test(value.revision) &&
    typeof value.version === 'string' && /^\d{4}-\d{2}-\d{2}-[0-9a-f]{8}$/.test(value.version) &&
    value.version.endsWith(value.revision.slice(0, 8))
}

// Monotonic numeric package versions with 16-bit components on Windows.
function packageVersion(build) {
  return `1.${Math.floor(build / 10000)}.${build % 10000}`
}

function releaseRedirect(response) {
  const url = new URL(response.headers.get('location'))
  return url.origin === 'https://release-assets.githubusercontent.com' && !url.username && !url.password ? url : null
}

async function updateOffer(installed, target, platform, request = fetch, mode) {
  const asset = assets[platform]
  if (mode === 'checkout' || !asset || !validBuild(installed) || installed.revision === target.revision ||
      typeof target.revision !== 'string' || !/^[0-9a-f]{40}$/.test(target.revision)) return null
  const base = `https://github.com/devmato/mato-loop/releases/download/native-${target.revision}/matoloop-desktop-${target.revision}`
  // Only the official release can establish ordering. Do not send instance
  // cookies to GitHub or follow arbitrary redirects from a release asset.
  const options = { credentials: 'omit', signal: AbortSignal.timeout(15000), redirect: 'manual' }
  let response = await request(`${base}.json`, options)
  if (response.status === 302) {
    await response.body?.cancel()
    const url = releaseRedirect(response)
    if (!url) return null
    response = await request(url, { ...options, redirect: 'error' })
  }
  const release = await readJson(response, 200, 4096).catch(() => null)
  if (!validBuild(release) || release.revision !== target.revision || release.version !== target.version ||
      release.build <= installed.build) return null
  if (mode) {
    // Local builds need the official sequence, not a published macOS package.
    if (mode === 'github' && platform === 'darwin-arm64') {
      const zip = await request(`${base}-macos-arm64.zip`, { ...options, method: 'HEAD' })
      if (zip.status !== 200 && !(zip.status === 302 && releaseRedirect(zip))) return null
    }
    return { target: { revision: target.revision, version: target.version, action: 'setup' } }
  }
  const url = `${base}-${asset}`
  const sha512 = release.sha512?.[url.split('/').pop()]
  const supported = platform === 'win32-x64' || platform === 'linux-x64'
  const action = supported && typeof sha512 === 'string' && /^[A-Za-z0-9+/]{86}==$/.test(sha512) ? 'download' : 'manual'
  return { target: { revision: target.revision, version: target.version, action }, url, sha512, version: packageVersion(release.build) }
}

async function checkUpdates(profile, origin, setup) {
  // Setup is bound to the installation's instance, not a server selected later.
  if (setup && (setup.mode === 'checkout' || setup.origin !== origin)) return {}
  const target = await installationTarget(origin, (url, options) => profile.fetch(url, {
    ...options, bypassCustomProtocolHandlers: true
  }), 'desktop')
  const deb = process.platform === 'linux' && process.arch === 'x64' && !process.env.APPIMAGE
  const installed = require('./package.json').matoloop
  const offer = await updateOffer(installed, target, deb ? 'linux-deb' : `${process.platform}-${process.arch}`, fetch, setup?.mode)
  return { revision: target.revision, offer, retry: !offer && installed?.revision !== target.revision }
}

// Resume, online and stream hints share one timer per login. Hints affect timing only.
function scheduleUpdate(state, check, revision) {
  if (revision !== undefined) {
    if (typeof revision !== 'string' || !/^[0-9a-f]{40}$/.test(revision) || revision === state.hint) return
    state.hint = revision
    if (revision === state.verified) return
  }
  if (state.running || (state.timer && !revision)) return
  clearTimeout(state.timer)
  const delay = Math.max(0, (state.last ?? -Infinity) + (revision ? 3000 : 30000) - Date.now())
  state.timer = setTimeout(run, delay).unref()

  async function run(retry = false) {
    state.timer = null
    state.running = true
    state.last = Date.now()
    const hint = state.hint
    const result = await check().catch(() => null)
    state.running = false
    if (!result) return // Installation started or the login changed.
    const unavailable = result.retry && (!result.revision || result.revision !== state.verified)
    state.verified = result.revision
    if (state.hint !== hint && state.hint !== result.revision) {
      state.timer = setTimeout(run, 3000).unref()
    } else if (!retry && (unavailable || (revision && hint !== result.revision))) {
      state.timer = setTimeout(() => run(true), 30000).unref()
    }
  }
}

async function download(offer, runtime = require('electron-updater')) {
  // Use the existing GitHub manifest as the only feed. Neither the instance nor
  // the renderer supplies a URL, installer arguments or a checksum.
  const file = { url: offer.url, sha512: offer.sha512 }
  class PinnedRelease extends runtime.Provider {
    constructor(_options, _updater, options) { super(options) }
    async getLatestVersion() { return { version: offer.version, files: [file] } }
    resolveFiles() { return [{ url: new URL(file.url), info: file }] }
  }
  const Updater = process.platform === 'win32' ? runtime.NsisUpdater : runtime.AppImageUpdater
  const updater = new Updater({ provider: 'custom', updateProvider: PinnedRelease })
  updater.autoDownload = false
  updater.autoInstallOnAppQuit = false
  updater.disableWebInstaller = true
  updater.disableDifferentialDownload = true
  updater.logger = null
  const check = await updater.checkForUpdates()
  if (!check?.isUpdateAvailable || check.updateInfo.version !== offer.version) throw new Error('Update unavailable')
  await updater.downloadUpdate(check.cancellationToken)
  return updater
}

// The user may leave the app open for hours after download. Recheck the cached
// file before handing it to the installer, especially before replacing an AppImage.
async function verifyInstaller({ updater, sha512 }) {
  const hash = require('node:crypto').createHash('sha512')
  for await (const chunk of require('node:fs').createReadStream(updater.installerPath)) hash.update(chunk)
  if (hash.digest('base64') !== sha512) throw new Error('Installer checksum mismatch')
}

module.exports = { checkUpdates, scheduleUpdate, updateOffer, download, verifyInstaller, validBuild, packageVersion }
