// Starts the packaged app in self-test mode and reports the result.
//
// The app builds the engine's Python environment from the lock file with the uv it carries,
// starts the engine, and checks that every dependency loads, the window opens and the engine
// accepts the app's connection. Nothing is read from or written to the real user data folder.
// Speech models are not downloaded and no microphone is needed.
//
// Usage: node scripts/smoke-test.mjs [path to the app's executable]   (default: the unpacked build in dist/)

import { spawn, spawnSync } from 'node:child_process'
import { existsSync, mkdtempSync, readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { basename, dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = join(dirname(fileURLToPath(import.meta.url)), '..')
const UNPACKED = {
  win32: join('win-unpacked', 'Pro ATC.exe'),
  darwin: join(`mac-${process.arch}`, 'Pro ATC.app', 'Contents', 'MacOS', 'Pro ATC'),
  linux: join('linux-unpacked', 'proatc')
}
const exe = process.argv[2] ?? join(root, 'dist', UNPACKED[process.platform] ?? UNPACKED.win32)
if (!existsSync(exe)) {
  console.error(`Packaged app not found at ${exe}. Run "npm run pack:dir" first.`)
  process.exit(1)
}

const work = mkdtempSync(join(tmpdir(), 'proatc-smoke-'))
const result = join(work, 'result.txt')
console.log(`Self-testing ${exe}\nData folder: ${work}`)
// A Linux test machine has no user namespaces for Chromium's sandbox, and no display unless one is provided.
const args = process.platform === 'linux' ? ['--no-sandbox'] : []
// PROATC_SMOKE_BARE: as on a computer where nobody writes programs. A version once built a part of itself with what was
// on the developer's computer, and failed on everybody else's.
const bare =
  process.env.PROATC_SMOKE_BARE && process.platform === 'win32'
    ? { PATH: `${process.env.SystemRoot}\\System32;${process.env.SystemRoot}`, Path: undefined }
    : process.env.PROATC_SMOKE_BARE
      ? { PATH: '/usr/bin:/bin:/usr/sbin:/sbin' }
      : {}
const app = spawn(exe, args, {
  env: {
    ...process.env,
    ...bare,
    PROATC_SELFTEST: result,
    PROATC_USER_DATA: join(work, 'user-data'),
    // The GPU libraries are about a gigabyte and a test machine has no GPU to use them.
    PROATC_NO_GPU_LIBS: process.env.PROATC_NO_GPU_LIBS ?? '1'
  },
  stdio: 'inherit'
})
let status
const ended = new Promise((resolve) => {
  app.once('exit', (code) => resolve((status = code ?? -1)))
  app.once('error', () => resolve((status = -1)))
})
const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
const limit = Date.now() + 30 * 60 * 1000
while (status === undefined && !existsSync(result) && Date.now() < limit) await pause(500)
// It closes as it does for a person, and that takes seconds: one that stays open is a fault of its own.
const closed = (await Promise.race([ended.then(() => true), pause(30000)])) === true
if (!closed) app.kill()

const report = existsSync(result) ? readFileSync(result, 'utf8') : '(the app wrote no result)'
console.log(report)
if (!closed) {
  console.error('Self-test failed: the app did not close.')
  process.exit(1)
}
if (status !== 0 || !report.startsWith('ok')) {
  console.error(`Self-test failed (exit ${status}).`)
  process.exit(1)
}

// Nothing the app started may outlive it: an engine left running takes the joystick and the processor from the next one.
// Every process of this run has the data folder in its command line or its executable's path.
function left() {
  const list =
    process.platform === 'win32'
      ? spawnSync(
          'powershell',
          [
            '-NoProfile',
            '-Command',
            'Get-CimInstance Win32_Process | ForEach-Object { "$($_.ProcessId) $($_.ExecutablePath) $($_.CommandLine)" }'
          ],
          { encoding: 'utf8', maxBuffer: 1 << 26 }
        )
      : spawnSync('ps', ['-eo', 'pid,args'], { encoding: 'utf8', maxBuffer: 1 << 26 })
  if (list.status !== 0 || !list.stdout) throw new Error('The processes could not be listed.')
  return list.stdout.split(/\r?\n/).filter((line) => line.includes(basename(work)))
}
let still = left()
for (let tries = 0; still.length > 0 && tries < 10; tries++) {
  await pause(1000)
  still = left()
}
if (still.length > 0) {
  console.error(`Self-test failed: still running after the app closed:\n${still.join('\n')}`)
  process.exit(1)
}
console.log('Self-test passed, and nothing is left running.')
