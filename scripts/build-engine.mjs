// Build the pure-Python engine once, using the same checksum-verified uv that ships with the app.
// On the user's machine only the locked dependencies and this wheel are installed.
import { execFileSync } from 'node:child_process'
import { mkdirSync, readdirSync, rmSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = join(dirname(fileURLToPath(import.meta.url)), '..')
const target = join(root, 'vendor', 'engine')
const uv = join(root, 'vendor', 'uv', process.platform === 'win32' ? 'uv.exe' : 'uv')
mkdirSync(target, { recursive: true })
// Never let a previous version's wheel into a new installer.
for (const name of readdirSync(target)) {
  if (name.endsWith('.whl')) rmSync(join(target, name))
}
execFileSync(uv, ['build', '--wheel', '--python', '3.12', '--out-dir', target], { cwd: root, stdio: 'inherit' })
const wheels = readdirSync(target).filter((name) => name.endsWith('.whl'))
if (wheels.length !== 1 || !/^proatc-.+-py3-none-any\.whl$/.test(wheels[0])) {
  throw new Error('Expected exactly one pure-Python Pro ATC wheel.')
}
console.log(`Bundling ${wheels[0]}`)
