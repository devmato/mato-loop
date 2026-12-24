'use strict'

const fs = require('node:fs')
const path = require('node:path')
const { validBuild, packageVersion } = require('./updates.cjs')

const { MATOLOOP_VERSION: version, BUILD_REVISION: revision, MATOLOOP_DESKTOP_BUILD: sequence } = process.env
const build = Number(sequence)
const matoloop = { version, revision, build }
if (!validBuild(matoloop) || String(build) !== sequence || build >= 655360000) {
  throw new Error('Invalid desktop release metadata')
}
fs.accessSync(path.join(__dirname, '../frontend/dist/spa/index.html'))

const numericVersion = packageVersion(build)
module.exports = {
  ...require('./package.json').build,
  buildVersion: numericVersion,
  extraMetadata: { version: numericVersion, matoloop }
}
