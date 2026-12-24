'use strict'

const { installationTarget } = require('./agent.cjs')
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

async function updateOffer(installed, target, platform, request = fetch) {
  const asset = assets[platform]
  if (!asset || !validBuild(installed) || installed.revision === target.revision ||
      typeof target.revision !== 'string' || !/^[0-9a-f]{40}$/.test(target.revision)) return null
  const base = `https://github.com/devmato/mato-loop/releases/download/native-${target.revision}/matoloop-desktop-${target.revision}`
  // Only the official release can establish ordering. Do not send instance
  // cookies to GitHub or follow arbitrary redirects from a release asset.
  const options = { credentials: 'omit', signal: AbortSignal.timeout(15000), redirect: 'manual' }
  let response = await request(`${base}.json`, options)
  if (response.status === 302) {
    await response.body?.cancel()
    const url = new URL(response.headers.get('location'))
    if (url.origin !== 'https://release-assets.githubusercontent.com' || url.username || url.password) return null
    response = await request(url, { ...options, redirect: 'error' })
  }
  if (response.status !== 200) return null
  let text = ''
  for await (const chunk of response.body) {
    if (text.length + chunk.byteLength > 4096) return null
    text += Buffer.from(chunk).toString('latin1')
  }
  const release = JSON.parse(text)
  if (!validBuild(release) || release.revision !== target.revision || release.version !== target.version ||
      release.build <= installed.build) return null
  const url = `${base}-${asset}`
  const sha512 = release.sha512?.[url.split('/').pop()]
  const supported = platform === 'win32-x64' || platform === 'linux-x64'
  const action = supported && typeof sha512 === 'string' && /^[A-Za-z0-9+/]{86}==$/.test(sha512) ? 'download' : 'manual'
  return { target: { revision: target.revision, version: target.version, action }, url, sha512, version: packageVersion(release.build) }
}

async function checkUpdates(profile, origin) {
  const target = await installationTarget(origin, (url, options) => profile.fetch(url, {
    ...options, bypassCustomProtocolHandlers: true
  }))
  const deb = process.platform === 'linux' && process.arch === 'x64' && !process.env.APPIMAGE
  return updateOffer(require('./package.json').matoloop, target, deb ? 'linux-deb' : `${process.platform}-${process.arch}`)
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

module.exports = { checkUpdates, updateOffer, download, verifyInstaller, validBuild, packageVersion }
