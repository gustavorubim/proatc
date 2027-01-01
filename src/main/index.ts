import { randomBytes } from 'node:crypto'
import { mkdirSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { app, BrowserWindow, dialog, globalShortcut, ipcMain, net, session, shell } from 'electron'
import type { Connection } from '../shared/protocol'
import { type Engine, askToLeave, engineEnv, enginePaths, engineSteps, freePort, startEngine } from './engine'
import { externalLink } from './links'
import { logsRoot, mayReveal } from './reveal'
import { createNews, type News, readPicture } from './whatsNew'
import { checkForUpdates, getUpdateState, installUpdate, openReleases, startUpdates } from './updates'
import { createViews, type Views } from './views'

// Test hooks (PROATC_USER_DATA here, PROATC_SHOT and PROATC_SELFTEST below): the packaged-app
// smoke test needs them. Tests point the app at a throwaway data folder so they never touch the real one.
if (process.env.PROATC_USER_DATA) app.setPath('userData', process.env.PROATC_USER_DATA)

// The only browser permission the page uses: copying a frequency with navigator.clipboard.
// The microphone and speakers are used by the engine, not the page.
const ALLOWED_PERMISSIONS = new Set(['clipboard-sanitized-write'])

/** The full window. The radio bar beside it is kept by `views`. */
let window: BrowserWindow | null = null
let views: Views | null = null
let engine: Engine | null = null
let news: News | null = null
let connection: Connection | null = null
/** The engine's logs folder: the only place the window may ask to show a file from. */
let engineLogs: string | null = null
let engineFailure: string | null = null
const engineLog: string[] = []
const lineListeners: Array<(line: string) => void> = []

/** Through the system's proxy, as the updates are. */
const fetchWithNet = (url: string, init: RequestInit): Promise<Response> => net.fetch(url, init)

/** A window on the app's page: the full one, or the radio bar (`view`), with what every window here must have. */
function openWindow(options: Electron.BrowserWindowConstructorOptions, view?: 'bar'): BrowserWindow {
  const window = new BrowserWindow({
    ...options,
    show: false,
    backgroundColor: '#1b1e26',
    title: 'Pro ATC',
    // The installed app takes its icon from the executable; this is for running from source.
    icon: app.isPackaged ? undefined : join(app.getAppPath(), 'build', 'icon.png'),
    autoHideMenuBar: true,
    webPreferences: {
      preload: join(__dirname, '../preload/index.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true
    }
  })
  // Links open in the browser, never inside the app window, and only the project's own pages.
  window.webContents.setWindowOpenHandler(({ url }) => {
    const link = externalLink(url)
    if (link) void shell.openExternal(link)
    return { action: 'deny' }
  })
  window.webContents.on('will-navigate', (event) => event.preventDefault())

  // The development server's page, from `electron-vite dev`. The installed app ignores it.
  if (!app.isPackaged && process.env.ELECTRON_RENDERER_URL) {
    void window.loadURL(`${process.env.ELECTRON_RENDERER_URL}${view ? `?view=${view}` : ''}`)
  } else {
    void window.loadFile(join(__dirname, '../renderer/index.html'), view ? { query: { view } } : {})
  }
  return window
}

function createWindow(): void {
  window = openWindow({ width: 1180, height: 780, minWidth: 900, minHeight: 600 })
  window.on('closed', () => {
    window = null
  })
  const testing = Boolean(process.env.PROATC_SELFTEST || process.env.PROATC_SHOT)
  views = createViews(window, (options) => openWindow(options, 'bar'), app.getPath('userData'), !testing)
}

async function launchEngine(): Promise<void> {
  const port = await freePort()
  const token = randomBytes(24).toString('hex')
  connection = { port, token }
  const paths = enginePaths(app.getAppPath(), process.resourcesPath, app.getPath('userData'), app.isPackaged)
  if (paths.home) mkdirSync(paths.home, { recursive: true })
  engineLogs = logsRoot(paths, process.env)
  engine = startEngine(
    engineSteps(paths, port, Boolean(process.env.PROATC_NO_GPU_LIBS)),
    engineEnv(paths, token, process.env, join(__dirname, '../renderer')),
    paths.packaged ? app.getPath('userData') : paths.projectDir,
    (line) => {
      engineLog.push(line)
      if (engineLog.length > 500) engineLog.shift()
      views?.send('engine-log', line)
      for (const listener of lineListeners) listener(line)
    },
    (message) => {
      engineFailure = message
      views?.send('engine-exit', message)
      for (const listener of lineListeners) listener(message)
    },
    () => askToLeave(port, token)
  )
}

/** Test hook: PROATC_SHOT=<file.png> (used by the packaged-app test and screenshots) saves a picture of the window after a delay, then quits. */
function scheduleScreenshot(): void {
  const target = process.env.PROATC_SHOT
  if (!target) return
  const delay = Number(process.env.PROATC_SHOT_DELAY_MS ?? 30000)
  const label = process.env.PROATC_SHOT_CLICK
  if (label) {
    // Optionally press a button first, so the picture shows a conversation or a dialog.
    setTimeout(() => {
      const script = `[...document.querySelectorAll('button')].find((b) => b.textContent.trim() === ${JSON.stringify(label)})?.click()`
      void window?.webContents.executeJavaScript(script)
    }, delay * 0.6)
  }
  const take = async (): Promise<void> => {
    try {
      const image = await window?.webContents.capturePage()
      if (image) writeFileSync(target, image.toPNG())
      writeFileSync(`${target}.log`, engineLog.join('\n'))
    } finally {
      app.quit()
    }
  }
  setTimeout(() => void take(), delay)
}

/**
 * Test hook for the packaged-app smoke test: PROATC_SELFTEST=<result file>. The engine is asked to check that every
 * dependency loads (see server.py); this side checks that the window loaded and that the
 * engine accepts a connection with the token. The result file starts with "ok" or "fail".
 */
function runSelfTest(): void {
  const target = process.env.PROATC_SELFTEST
  if (!target) return
  let pageLoaded = false
  window?.webContents.once('did-finish-load', () => {
    pageLoaded = true
  })
  const finish = (ok: boolean, detail: string): void => {
    writeFileSync(target, `${ok ? 'ok' : 'fail'}: ${detail}\n\n${engineLog.join('\n')}\n`)
    if (ok)
      app.quit() // as a person closes it, so that what it leaves running is seen
    else app.exit(1)
  }
  const timeout = setTimeout(
    () => finish(false, 'timed out'),
    Number(process.env.PROATC_SELFTEST_TIMEOUT_MS ?? 1500000)
  )
  lineListeners.push((line) => {
    if (engineFailure) {
      clearTimeout(timeout)
      finish(false, engineFailure)
    } else if (line.includes('SELFTEST OK')) {
      // The engine is up. Now the real path: the page, through the preload bridge, must have
      // connected to it with the token. The page marks that on its root element.
      let tries = 0
      const look = async (): Promise<void> => {
        tries += 1
        const link: unknown = await window?.webContents
          .executeJavaScript(`document.querySelector('.app')?.dataset.link ?? 'no page'`)
          .catch(() => 'page error')
        if (link === 'open' || tries >= 60) {
          clearInterval(poll)
          clearTimeout(timeout)
          if (link === 'open' && pageLoaded) finish(true, line)
          else finish(false, `the window did not connect to the engine (page: ${pageLoaded}, link: ${String(link)})`)
        }
      }
      const poll = setInterval(() => void look(), 500)
    }
  })
}

if (!app.requestSingleInstanceLock()) {
  app.quit()
} else {
  app.on('second-instance', () => {
    const shown = views?.shown()
    if (shown?.isMinimized()) shown.restore()
    shown?.show()
    shown?.focus()
  })

  ipcMain.handle('connection', () => connection)
  ipcMain.handle('engine-log', () => ({ lines: engineLog, failure: engineFailure }))
  ipcMain.handle('app-version', () => app.getVersion())
  // Only a flight log or a problem report the engine wrote in its logs folder may be shown in
  // the file manager.
  ipcMain.handle('reveal', (_event, path: unknown) => {
    if (!engineLogs || !mayReveal(path, engineLogs)) return false
    shell.showItemInFolder(path)
    return true
  })
  ipcMain.handle('choose-folder', async () => {
    const options: Electron.OpenDialogOptions = { title: 'The X-Plane 12 folder', properties: ['openDirectory'] }
    const chosen = await (window ? dialog.showOpenDialog(window, options) : dialog.showOpenDialog(options))
    return chosen.canceled ? null : (chosen.filePaths[0] ?? null)
  })
  ipcMain.handle('choose-plan', async () => {
    const options: Electron.OpenDialogOptions = {
      title: 'A flight plan for X-Plane',
      properties: ['openFile'],
      filters: [
        { name: 'X-Plane flight plans', extensions: ['fms'] },
        { name: 'All files', extensions: ['*'] }
      ]
    }
    const chosen = await (window ? dialog.showOpenDialog(window, options) : dialog.showOpenDialog(options))
    return chosen.canceled ? null : (chosen.filePaths[0] ?? null)
  })
  ipcMain.handle('update-state', () => getUpdateState())
  ipcMain.handle('update-check', () => checkForUpdates(true))
  ipcMain.handle('update-install', () => installUpdate(async () => engine?.stop()))
  ipcMain.handle('update-open', () => openReleases())
  ipcMain.handle('news', () => news?.afterUpgrade())
  ipcMain.handle('news-recent', () => news?.recent())
  ipcMain.handle('news-picture', (_event, address: unknown) => readPicture(address, fetchWithNet))
  ipcMain.handle('news-seen', () => news?.seen())
  ipcMain.handle('exit', () => app.quit())

  void app.whenReady().then(async () => {
    // Every other permission (camera, microphone, location, notifications…) is refused.
    session.defaultSession.setPermissionRequestHandler((_contents, permission, callback) =>
      callback(ALLOWED_PERMISSIONS.has(permission))
    )
    session.defaultSession.setPermissionCheckHandler((_contents, permission) => ALLOWED_PERMISSIONS.has(permission))
    // Before the engine makes its folder. The tests run offline.
    const installed = app.isPackaged && !process.env.PROATC_SELFTEST && !process.env.PROATC_SHOT
    news = createNews(app.getPath('userData'), app.getVersion(), fetchWithNet, installed)
    createWindow()
    runSelfTest()
    await launchEngine()
    scheduleScreenshot()
    // Tests run offline and must not start a download.
    if (!process.env.PROATC_SELFTEST && !process.env.PROATC_SHOT) {
      startUpdates((state) => views?.send('update-state', state))
    }
  })

  // The app waits for the engine to end, and ends it by force if it does not: a window that has closed leaves nothing
  // running behind it.
  let engineEnded = false
  app.on('will-quit', (event) => {
    globalShortcut.unregisterAll()
    if (engineEnded || !engine) return
    event.preventDefault()
    void engine.stop().finally(() => {
      engineEnded = true
      // Not from inside this event, where a second "quit" is ignored: the app stayed open with no window.
      setImmediate(() => app.quit())
    })
  })
  app.on('quit', () => void engine?.stop())
  app.on('window-all-closed', () => app.quit())
}
