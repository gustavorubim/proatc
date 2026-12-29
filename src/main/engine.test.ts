import { spawn, type ChildProcess } from 'node:child_process'
import { createServer as createHttpServer } from 'node:http'
import { createServer } from 'node:net'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'
import { askToLeave, engineEnv, enginePaths, engineSteps, freePort, kill, startEngine, webDir } from './engine'
import { canSelfUpdate } from './updates'

describe('engine launcher', () => {
  it('from a source checkout, runs the engine through the developer’s uv', () => {
    const paths = enginePaths('C:\\proatc', 'C:\\res', 'C:\\data', false)
    expect(engineSteps(paths, 8765)).toEqual([
      { command: 'uv', args: ['run', '--project', 'C:\\proatc', 'proatc', 'serve', '--port', '8765'] }
    ])
    const env = engineEnv(paths, 'secret', { PATH: 'x' })
    expect(env).toMatchObject({ PATH: 'x', PROATC_TOKEN: 'secret', PYTHONUNBUFFERED: '1' })
    expect(env.PROATC_HOME).toBeUndefined()
    expect(env.UV_PROJECT_ENVIRONMENT).toBeUndefined()
  })

  it('tells the engine where the page is, outside the archive in the installed app', () => {
    const paths = enginePaths('C:\\proatc', 'C:\\res', 'C:\\data', false)
    expect(engineEnv(paths, 't', {}, 'C:\\proatc\\out\\renderer').PROATC_WEB_DIR).toBe('C:\\proatc\\out\\renderer')
    expect(webDir('C:\\Apps\\Pro ATC\\resources\\app.asar\\out\\renderer')).toBe(
      'C:\\Apps\\Pro ATC\\resources\\app.asar.unpacked\\out\\renderer'
    )
    expect(webDir('/opt/proatc/resources/app.asar/out/renderer')).toBe(
      '/opt/proatc/resources/app.asar.unpacked/out/renderer'
    )
    expect(engineEnv(paths, 't', {}).PROATC_WEB_DIR).toBeUndefined()
  })

  it('replaces itself only where the system allows it', () => {
    expect(canSelfUpdate('win32', {})).toBe(true)
    expect(canSelfUpdate('darwin', {})).toBe(false) // needs an Apple developer certificate
    expect(canSelfUpdate('linux', {})).toBe(false)
    expect(canSelfUpdate('linux', { APPIMAGE: '/home/me/ProATC.AppImage' })).toBe(true)
  })

  it('installed, builds its own environment from the lock file and keeps data in the user folder', () => {
    const paths = enginePaths('ignored', 'C:\\res', 'C:\\data', true)
    const engineDir = join('C:\\res', 'engine')
    expect(paths.uv).toBe(join('C:\\res', 'bin', process.platform === 'win32' ? 'uv.exe' : 'uv'))
    const [sync, install, serve] = engineSteps(paths, 9000)
    expect(sync!.args).toEqual(['sync', '--frozen', '--no-dev', '--no-install-project', '--project', engineDir])
    expect(install!.args).toEqual([
      'pip',
      'install',
      '--python',
      join('C:\\data', 'engine-venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python'),
      '--offline',
      '--no-index',
      '--no-build',
      '--no-deps',
      '--find-links',
      join(engineDir, 'wheels'),
      '--reinstall-package',
      'proatc',
      'proatc'
    ])
    expect(sync!.note).toMatch(/first run/)
    expect(serve!.args).toEqual(['run', '--no-sync', '--project', engineDir, 'proatc', 'serve', '--port', '9000'])
    expect(engineEnv(paths, 't', {})).toMatchObject({
      PROATC_HOME: join('C:\\data', 'engine'),
      UV_PROJECT_ENVIRONMENT: join('C:\\data', 'engine-venv')
    })
  })

  it('can leave out the GPU libraries', () => {
    const [sync] = engineSteps(enginePaths('', 'C:\\res', 'C:\\data', true), 9000, true)
    expect(sync!.args.slice(-4)).toEqual([
      '--no-install-package',
      'nvidia-cublas-cu12',
      '--no-install-package',
      'nvidia-cudnn-cu12'
    ])
  })

  it('delivers the whole build error, including its final cause, before reporting failure', async () => {
    const lines: string[] = []
    const failure = await new Promise<string>((resolve) => {
      startEngine(
        [
          {
            command: process.execPath,
            args: [
              '-e',
              "process.stdout.write('half'); process.stderr.write('error: Failed to build proatc\\ncause: no backend'); process.stdout.write(' line\\n'); process.exitCode = 2"
            ]
          }
        ],
        process.env,
        process.cwd(),
        (line) => lines.push(line),
        resolve
      )
    })
    expect(lines).toEqual(expect.arrayContaining(['half line', 'error: Failed to build proatc', 'cause: no backend']))
    expect(failure).toBe('The engine stopped (exit code 2).')
  })

  it('finds a port that can be listened on', async () => {
    const port = await freePort()
    expect(port).toBeGreaterThan(1023)
    await new Promise<void>((resolve, reject) => {
      const server = createServer()
      server.once('error', reject)
      server.listen(port, '127.0.0.1', () => server.close(() => resolve()))
    })
  })
})

describe('ending the engine', () => {
  const start = async (code: string): Promise<ChildProcess> => {
    const child = spawn(process.execPath, ['-e', `${code}; console.log('up'); setInterval(() => {}, 1000)`], {
      detached: process.platform !== 'win32',
      stdio: ['ignore', 'pipe', 'inherit']
    })
    await new Promise((resolve) => child.stdout.once('data', resolve))
    return child
  }
  const gone = (child: ChildProcess): Promise<unknown> =>
    child.exitCode !== null || child.signalCode !== null
      ? Promise.resolve()
      : new Promise((resolve) => child.once('exit', resolve))

  it('tells the engine whose it is, so that it ends when the app has', () => {
    const paths = enginePaths('/proatc', '/res', '/data', false)
    expect(engineEnv(paths, 't', {}).PROATC_PARENT).toBe(String(process.pid))
  })

  it('waits for it to end, and is done with one that never started', async () => {
    const child = await start("process.on('SIGTERM', () => setTimeout(() => process.exit(0), 300))")
    await kill(child)
    await gone(child)
    await kill(null)
    await kill(child) // ended already
  })

  it.skipIf(process.platform !== 'win32')('asks first on Windows, and lets it end by itself', async () => {
    const child = await start('setTimeout(() => process.exit(7), 400)')
    await kill(child, 5000, () => Promise.resolve(true))
    expect(child.exitCode).toBe(7)
  })

  it.skipIf(process.platform !== 'win32').each([
    ['says yes and stays', true],
    ['does not answer', false]
  ])('ends by force one that %s', async (_, answer) => {
    const child = await start('0')
    await kill(child, 300, () => Promise.resolve(answer))
    await gone(child)
    expect(child.exitCode).toBe(1)
  })

  it('asks with the token, and takes no answer for a no', async () => {
    const asked: string[] = []
    const status = [200, 403]
    const server = createHttpServer((request, response) => {
      asked.push(request.url ?? '')
      if (status.length) response.writeHead(status.shift() as number).end()
    })
    const port = await freePort()
    await new Promise<void>((resolve) => server.listen(port, '127.0.0.1', resolve))
    expect(await askToLeave(port, 'abc')).toBe(true)
    expect(await askToLeave(port, 'abc')).toBe(false) // refused
    expect(await askToLeave(port, 'abc', 100)).toBe(false) // never answered
    server.closeAllConnections()
    await new Promise((resolve) => server.close(resolve))
    expect(await askToLeave(port, 'abc')).toBe(false) // nobody there
    expect(asked).toEqual(Array(3).fill('/leave?token=abc'))
  })

  it.skipIf(process.platform === 'win32')('ends by force one that does not listen', async () => {
    const child = await start("process.on('SIGTERM', () => {})")
    await kill(child, 300)
    await gone(child)
    expect(child.signalCode).toBe('SIGKILL')
  })

  it.skipIf(process.platform === 'win32')('waits for the process under it too', async () => {
    const child = await start(
      "const under = require('child_process').spawn(process.execPath, ['-e', 'process.on(\"SIGTERM\", () => {}); setInterval(() => {}, 1000)']); process.on('SIGTERM', () => process.exit(0))"
    )
    await new Promise((resolve) => setTimeout(resolve, 500))
    await kill(child, 300)
    // Ended by force: the system clears it away a moment later.
    const left = (): boolean => {
      try {
        return process.kill(-(child.pid as number), 0)
      } catch {
        return false
      }
    }
    for (let tries = 0; left() && tries < 40; tries++) await new Promise((resolve) => setTimeout(resolve, 50))
    expect(left()).toBe(false)
  })
})
