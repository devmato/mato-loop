const { execFileSync } = require('node:child_process')
const { copyFileSync, statSync } = require('node:fs')
const path = require('node:path')

// electron-builder calls this before signing. No compiler is needed on users' Macs.
exports.default = ({ electronPlatformName, appOutDir, packager }) => {
  if (electronPlatformName !== 'darwin') return
  const bundle = path.join(appOutDir, `${packager.appInfo.productFilename}.app`)
  const out = path.join(bundle, 'Contents', 'Resources', 'notifications.node')
  if (process.platform !== 'darwin') {
    const source = path.join(__dirname, 'notifications.node')
    if (!statSync(source).size) throw new Error('Empty macOS notification module')
    return copyFileSync(source, out)
  }
  const headers = path.resolve(process.execPath, '../../include/node')
  execFileSync('xcrun', ['clang', '-arch', 'arm64', '-arch', 'x86_64', '-mmacosx-version-min=12.0',
    '-bundle', '-fobjc-arc', '-undefined', 'dynamic_lookup', '-framework', 'Foundation', '-framework', 'UserNotifications',
    '-I', headers, path.join(__dirname, 'notifications.m'), '-o', out])
  // Sign the complete Apple Silicon bundle before creating either archive.
  // Ad-hoc signing does not use a personal identity or assert a publisher.
  if (process.env.CSC_IDENTITY_AUTO_DISCOVERY === 'false') {
    execFileSync('codesign', ['--force', '--deep', '--sign', '-', bundle])
    execFileSync('codesign', ['--verify', '--deep', '--strict', bundle])
  }
}
