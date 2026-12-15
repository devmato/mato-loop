import { access, cp, mkdir, rename, rm } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'

const source = fileURLToPath(new URL('../dist/spa/', import.meta.url))
const target = fileURLToPath(new URL('../../ios/MatoLoop/public', import.meta.url))
await access(`${source}index.html`)
await access(new URL('../../ios/MatoLoop/Info.plist', import.meta.url))
const staging = `${target}.stage`
await mkdir(staging)
try {
  await cp(source, staging, { recursive: true })
  await rm(target, { recursive: true, force: true })
  await rename(staging, target)
} finally {
  await rm(staging, { recursive: true, force: true })
}
