// The app's main process, started in a made-up Electron: what the page may reach, and what a page gone wrong may not.

import { beforeAll, describe, expect, it, vi } from 'vitest'

type Handler = (...given: unknown[]) => unknown

const electron = {
  handlers: new Map<string, Handler>(),
  windows: [] as { options: Record<string, unknown>; opens?: Handler; navigates?: Handler; shows?: string }[],
  outside: [] as string[],
  permission: { request: undefined as Handler | undefined, check: undefined as Handler | undefined },
  events: new Map<string, Handler>(),
  picks: { canceled: true, filePaths: [] as string[] },
  quits: 0,
  stops: 0
}

vi.mock('electron', async () => {
  const { EventEmitter } = await import('node:events')
  const { mkdtempSync } = await import('node:fs')
  const os = await import('node:os')
  const path = await import('node:path')
  class BrowserWindow extends EventEmitter {
    known: (typeof electron.windows)[number]
    webContents: Record<string, unknown>
    constructor(options: Record<string, unknown>) {
      super()
      this.known = { options }
      electron.windows.push(this.known)
      this.webContents = {
        setWindowOpenHandler: (handler: Handler) => (this.known.opens = handler),
        on: (name: string, handler: Handler) => name === 'will-navigate' && (this.known.navigates = handler),
        once: () => undefined,
        send: () => undefined
      }
      return new Proxy(this, {
        get: (target, name) =>
          name in target
            ? (target as unknown as Record<string | symbol, unknown>)[name]
            : name === 'getBounds'
              ? () => ({ x: 0, y: 0, width: 400, height: 100 })
              : name === 'loadURL' || name === 'loadFile'
                ? (page: string) => Promise.resolve((this.known.shows = page))
                : () => false
      })
    }
  }
  const folder = mkdtempSync(path.join(os.tmpdir(), 'proatc-main-'))
  return {
    app: {
      isPackaged: true, // as people have it
      setPath: () => undefined,
      getPath: () => folder,
      getAppPath: () => folder,
      getVersion: () => '1.2.3',
      requestSingleInstanceLock: () => true,
      whenReady: () => Promise.resolve(),
      on: (name: string, handler: Handler) => electron.events.set(name, handler),
      quit: () => (electron.quits += 1),
      exit: () => undefined
    },
    BrowserWindow,
    dialog: { showOpenDialog: () => Promise.resolve(electron.picks) },
    globalShortcut: { register: () => true, isRegistered: () => true, unregisterAll: () => undefined },
    ipcMain: { handle: (name: string, handler: Handler) => electron.handlers.set(name, handler) },
    screen: {
      getDisplayMatching: () => ({ workArea: { x: 0, y: 0, width: 1920, height: 1080 } }),
      getPrimaryDisplay: () => ({ workArea: { x: 0, y: 0, width: 1920, height: 1080 } })
    },
    session: {
      defaultSession: {
        setPermissionRequestHandler: (handler: Handler) => (electron.permission.request = handler),
        setPermissionCheckHandler: (handler: Handler) => (electron.permission.check = handler)
      }
    },
    shell: {
      openExternal: (url: string) => Promise.resolve(electron.outside.push(url)),
      showItemInFolder: (path: string) => electron.outside.push(path)
    }
  }
})
vi.mock('./updates', () => ({
  checkForUpdates: () => ({ state: 'none' }),
  getUpdateState: () => ({ state: 'none' }),
  installUpdate: () => undefined,
  openReleases: () => undefined,
  startUpdates: () => undefined
}))
vi.mock('./engine', async (original) => ({
  ...(await original<typeof import('./engine')>()),
  freePort: () => Promise.resolve(1),
  startEngine: () => ({
    stop: () => {
      electron.stops += 1
      return new Promise((resolve) => setTimeout(resolve, 20))
    }
  })
}))

beforeAll(async () => {
  vi.stubEnv('ELECTRON_RENDERER_URL', 'https://example.com/') // what a developer's copy loads its page from
  Object.assign(process, { resourcesPath: 'resources' })
  await import('./index')
  await vi.waitFor(() => expect(electron.permission.check).toBeDefined())
  await electron.handlers.get('view')?.({}, 'bar') // both windows
})

/** Everything Electron's page can ask leave for. */
const PERMISSIONS = [
  'clipboard-read', 'clipboard-sanitized-write', 'display-capture', 'fullscreen', 'geolocation', 'hid', 'idle-detection',
  'keyboardLock', 'media', 'mediaKeySystem', 'midi', 'midiSysex', 'notifications', 'openExternal', 'pointerLock', 'serial',
  'speaker-selection', 'storage-access', 'top-level-storage-access', 'unknown', 'usb', 'window-management'
] // prettier-ignore

const HOSTILE: unknown[] = [
  undefined, null, 0, NaN, -1, '', {}, [], ['a'], true, 'x'.repeat(100_000), '\0', '..', '../..', '..\\..',
  '\\\\host\\share\\log.txt', '//host/share/log.txt', '\\\\?\\UNC\\host\\share', 'file:///c:/windows', 'C:\\Windows\\System32',
  '/etc/passwd', 'javascript:alert(1)', 'http://localhost:1/', 'https://example.com/', 'smb://host/x', { toString: () => '//x/y' }
] // prettier-ignore

describe('the page', () => {
  it('is given one permission: to copy a frequency', () => {
    for (const permission of PERMISSIONS) {
      let granted: unknown
      electron.permission.request?.(null, permission, (yes: unknown) => (granted = yes))
      const allowed = permission === 'clipboard-sanitized-write'
      expect(granted, permission).toBe(allowed)
      expect(electron.permission.check?.(null, permission), permission).toBe(allowed)
    }
  })

  it('runs apart from the computer in every window, and stays in it', () => {
    expect(electron.windows).toHaveLength(2)
    for (const { options, opens, navigates, shows } of electron.windows) {
      expect(shows).toMatch(/[\\/]renderer[\\/]index\.html$/)
      expect(options.webPreferences).toMatchObject({ contextIsolation: true, nodeIntegration: false, sandbox: true })
      expect(opens?.({ url: 'https://example.com/' })).toEqual({ action: 'deny' })
      const event = { preventDefault: vi.fn() }
      navigates?.(event)
      expect(event.preventDefault).toHaveBeenCalled()
    }
  })

  it('gets the plan file the person picks, and nothing when they pick none', async () => {
    const pick = (): unknown => electron.handlers.get('choose-plan')?.({})
    expect(await pick()).toBeNull()
    electron.picks = { canceled: false, filePaths: ['C:\\Plans\\a.fms'] }
    expect(await pick()).toBe('C:\\Plans\\a.fms')
    electron.picks = { canceled: true, filePaths: [] }
  })

  it('cannot have anything opened outside the app by what it says', async () => {
    for (const [name, handler] of electron.handlers) {
      if (name === 'exit') continue
      for (const given of HOSTILE) await handler({ sender: null }, given, given)
    }
    for (const { opens } of electron.windows) for (const url of HOSTILE) if (typeof url === 'string') opens?.({ url })
    expect(electron.outside).toEqual([])
  })
})

describe('the app, closed', () => {
  it('waits for the engine to end, and then ends', async () => {
    const quit = electron.events.get('will-quit')
    const first = { preventDefault: vi.fn() }
    quit?.(first)
    expect(first.preventDefault).toHaveBeenCalled()
    expect(electron.stops).toBe(1)
    const before = electron.quits
    await vi.waitFor(() => expect(electron.quits).toBe(before + 1))
    const second = { preventDefault: vi.fn() }
    quit?.(second)
    expect(second.preventDefault).not.toHaveBeenCalled()
  })
})
