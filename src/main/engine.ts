// Starts and stops the Python engine (`proatc serve`) that does all the ATC work.
//
// From a source checkout the engine runs through the developer's own uv. The installed app
// carries its own uv, the engine's prebuilt wheel and lock file; on first run it builds a Python
// environment in the user's data folder from that lock file, then starts the engine from it.

import { type ChildProcess, spawn, spawnSync } from 'node:child_process'
import { createServer } from 'node:net'
import { join } from 'node:path'

export interface EnginePaths {
  packaged: boolean
  uv: string
  projectDir: string
  /** Installed app only: where the key, settings, models and airport index are kept. */
  home?: string
  /** Installed app only: the Python environment built on first run. */
  venv?: string
}

export interface Step {
  command: string
  args: string[]
  /** Shown while the step runs. */
  note?: string
}

// About a gigabyte, and only useful with an NVIDIA card. PROATC_NO_GPU_LIBS skips them (used by CI).
const GPU_PACKAGES = ['nvidia-cublas-cu12', 'nvidia-cudnn-cu12']

export function enginePaths(appPath: string, resourcesPath: string, userData: string, packaged: boolean): EnginePaths {
  if (!packaged) return { packaged, uv: 'uv', projectDir: appPath }
  return {
    packaged,
    uv: join(resourcesPath, 'bin', process.platform === 'win32' ? 'uv.exe' : 'uv'),
    projectDir: join(resourcesPath, 'engine'),
    home: join(userData, 'engine'),
    venv: join(userData, 'engine-venv')
  }
}

/** The commands that bring the engine up, in order. */
export function engineSteps(paths: EnginePaths, port: number, skipGpuLibs = false): Step[] {
  const serve = ['proatc', 'serve', '--port', String(port)]
  if (!paths.packaged) {
    return [{ command: paths.uv, args: ['run', '--project', paths.projectDir, ...serve] }]
  }
  if (!paths.venv) throw new Error('The installed engine needs a Python environment.')
  const python = join(paths.venv, process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
  const skip = skipGpuLibs ? GPU_PACKAGES.flatMap((name) => ['--no-install-package', name]) : []
  // Keep uv's normal dependency build behavior (Linux evdev has only a source distribution).
  // Skip the Pro ATC project itself; the next step installs its prebuilt wheel.
  return [
    {
      command: paths.uv,
      args: ['sync', '--frozen', '--no-dev', '--no-install-project', '--project', paths.projectDir, ...skip],
      note: 'Setting up the engine. The first run downloads Python and the speech libraries (about 2 GB).'
    },
    // Install only the wheel that was built and tested with this version of the app.
    // Do not fetch or run a Python build backend on the user's machine.
    {
      command: paths.uv,
      args: [
        'pip',
        'install',
        '--python',
        python,
        '--offline',
        '--no-index',
        '--no-build',
        '--no-deps',
        '--find-links',
        join(paths.projectDir, 'wheels'),
        '--reinstall-package',
        'proatc',
        'proatc'
      ]
    },
    { command: paths.uv, args: ['run', '--no-sync', '--project', paths.projectDir, ...serve] }
  ]
}

/**
 * Where the engine finds the app's own page, to show it to a phone or tablet. In the installed
 * app the page is kept outside the archive (asarUnpack) so that Python can read it.
 */
export function webDir(rendererDir: string): string {
  return rendererDir.replace(/app\.asar([\\/])/, 'app.asar.unpacked$1')
}

export function engineEnv(
  paths: EnginePaths,
  token: string,
  base: NodeJS.ProcessEnv,
  rendererDir?: string
): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = {
    ...base,
    PROATC_TOKEN: token,
    // The engine ends by itself when this process is gone, however it went (leaving.py).
    PROATC_PARENT: String(process.pid),
    PYTHONUNBUFFERED: '1',
    PYTHONIOENCODING: 'utf-8'
  }
  if (rendererDir) env.PROATC_WEB_DIR = webDir(rendererDir)
  if (paths.home) env.PROATC_HOME = paths.home
  if (paths.venv) env.UV_PROJECT_ENVIRONMENT = paths.venv
  return env
}

/** A TCP port nothing is listening on. */
export function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const server = createServer()
    server.once('error', reject)
    server.listen(0, '127.0.0.1', () => {
      const address = server.address()
      const port = typeof address === 'object' && address ? address.port : 0
      server.close(() => resolve(port))
    })
  })
}

export interface Engine {
  /** Ends the engine. Resolved once none of its processes is left. */
  stop: () => Promise<void>
}

/** How long the engine has to close the radio by itself before it is ended by force. */
export const STOP_WITHIN_MS = 3000

/** Sends a signal to a process group. False when none of its processes is left. */
function signalGroup(leader: number, signal: NodeJS.Signals | 0): boolean {
  try {
    process.kill(-leader, signal)
    return true
  } catch (error) {
    // macOS answers EPERM for a group whose last process has ended and is not yet collected.
    return (error as NodeJS.ErrnoException).code !== 'ESRCH' && signal !== 0
  }
}

/** Asks the engine to end by itself (server.py). False when nobody is there to do it. */
export async function askToLeave(port: number, token: string, within = 1000): Promise<boolean> {
  try {
    const answer = await fetch(`http://127.0.0.1:${port}/leave?token=${token}`, { signal: AbortSignal.timeout(within) })
    return answer.ok
  } catch {
    return false
  }
}

/** Whether a process ends within this time. */
function ends(child: ChildProcess, within: number): Promise<boolean> {
  if (child.exitCode !== null) return Promise.resolve(true)
  return new Promise((resolve) => {
    const late = setTimeout(() => resolve(false), within)
    child.once('exit', () => {
      clearTimeout(late)
      resolve(true)
    })
  })
}

/** Ends a step and everything it started. `ask` is how it is asked to on Windows, which has no signal for it. */
export async function kill(
  child: ChildProcess | null,
  within = STOP_WITHIN_MS,
  ask?: () => Promise<boolean>
): Promise<void> {
  if (!child || child.pid === undefined) return
  if (process.platform === 'win32') {
    if (child.exitCode !== null) return
    // Ended without a word, the engine could not switch X-Plane's own ATIS back on.
    if (ask && (await ask()) && (await ends(child, within))) return
    // `uv run` is a parent of the real Python process; kill the whole tree.
    spawnSync('taskkill', ['/pid', String(child.pid), '/T', '/F'], { windowsHide: true })
    return
  }
  // The engine was started as the leader of its own process group: signal the group, so the Python process under
  // `uv run` goes too. That one can outlast `uv`, so it is the group that is waited for, not the child.
  const leader = child.pid
  if (!signalGroup(leader, 'SIGTERM')) return
  const end = Date.now() + within
  while (signalGroup(leader, 0)) {
    if (Date.now() >= end) {
      signalGroup(leader, 'SIGKILL')
      return
    }
    await new Promise((resolve) => setTimeout(resolve, 50))
  }
}

/**
 * Run the steps one after another. `onExit` is called once, when a step fails or the last
 * one (the engine itself) ends, unless the engine was stopped on purpose.
 */
export function startEngine(
  steps: Step[],
  env: NodeJS.ProcessEnv,
  cwd: string,
  onLine: (line: string) => void,
  onExit: (message: string) => void,
  ask?: () => Promise<boolean>
): Engine {
  let current: ChildProcess | null = null
  let stopped = false
  let stopping: Promise<void> | null = null

  const run = (index: number): void => {
    const step = steps[index]
    if (!step) return
    if (step.note) onLine(step.note)
    const child = spawn(step.command, step.args, {
      cwd,
      env,
      windowsHide: true,
      detached: process.platform !== 'win32'
    })
    current = child
    // Output arrives in arbitrary chunks; hand on whole lines only.
    const forward = (stream: NodeJS.ReadableStream): (() => void) => {
      let pending = ''
      stream.on('data', (chunk: string) => {
        const lines = (pending + chunk).split(/\r?\n/)
        pending = lines.pop() ?? ''
        for (const line of lines) {
          if (line.trim()) onLine(line.trim())
        }
      })
      return () => {
        if (pending.trim()) onLine(pending.trim())
      }
    }
    const flushOut = forward(child.stdout.setEncoding('utf8'))
    const flushErr = forward(child.stderr.setEncoding('utf8'))
    let failed = false
    child.on('error', (error) => {
      failed = true
      if (!stopped) onExit(`The engine could not be started: ${error.message}`)
    })
    child.on('close', (code) => {
      flushOut()
      flushErr()
      if (stopped || failed) return
      const last = index === steps.length - 1
      if (code === 0 && !last) run(index + 1)
      else
        onExit(
          last
            ? `The engine stopped (exit code ${code ?? 'unknown'}).`
            : `Engine setup failed (exit code ${code ?? 'unknown'}).`
        )
    })
  }
  run(0)

  return {
    stop: () => {
      stopped = true
      stopping ??= kill(current, STOP_WITHIN_MS, ask)
      return stopping
    }
  }
}
