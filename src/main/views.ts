// The app's two windows: the full one, and the radio bar, a small one that stays above the sim. One is shown at a
// time. Each has its own connection to the engine, which gives both the same flight, so changing between them loses
// nothing. The bar is opened the first time it is asked for.

import { readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { BrowserWindow, globalShortcut, ipcMain, screen } from 'electron'
import type { View } from '../shared/protocol'
import {
  type Area,
  BAR_MIN_WIDTH,
  barPlace,
  isSide,
  isView,
  type Kept,
  readKept,
  withHeight,
  withSide
} from './placement'

/** Changes between the windows from anywhere, the sim included. Not one of X-Plane's own keys. */
const VIEW_KEY = 'CommandOrControl+Shift+B'
const VIEW_KEY_LABEL = process.platform === 'darwin' ? 'Cmd+Shift+B' : 'Ctrl+Shift+B'
const ANY_HEIGHT = 10000

export interface Views {
  /** The window shown now. */
  shown: () => BrowserWindow
  show: (view: View) => void
  /** The same message to both windows. */
  send: (channel: string, ...args: unknown[]) => void
}

/**
 * `full` is the window the app opened, not yet shown. `makeBar` opens the bar's, given its options.
 * `remember` is false in tests, which always start in the full window and take no key from the computer.
 */
export function createViews(
  full: BrowserWindow,
  makeBar: (options: Electron.BrowserWindowConstructorOptions) => BrowserWindow,
  folder: string,
  remember: boolean
): Views {
  const file = join(folder, 'windows.json')
  let kept: Kept = { view: 'full' }
  if (remember) {
    try {
      kept = readKept(readFileSync(file, 'utf8'))
    } catch {
      // The first run: nothing kept yet.
    }
  }
  let bar: BrowserWindow | null = null
  let view: View = 'full'
  /** Where the bar was when the side being pulled was taken hold of. */
  let pulled: Area | null = null

  const keep = (): void => {
    if (!remember) return
    if (bar && !bar.isDestroyed()) kept = { ...kept, bar: bar.getBounds() }
    try {
      writeFileSync(file, JSON.stringify({ ...kept, view }))
    } catch {
      // Not kept: the app opens in its full window next time.
    }
  }

  const areaNear = (bounds: Area): Area => screen.getDisplayMatching(bounds).workArea

  /** The width is the pilot's to change; the height is what the contents need. */
  const place = (window: BrowserWindow, bounds: Area): void => {
    window.setMinimumSize(BAR_MIN_WIDTH, 1)
    window.setMaximumSize(ANY_HEIGHT, ANY_HEIGHT)
    window.setBounds(bounds)
    window.setMinimumSize(BAR_MIN_WIDTH, bounds.height)
    window.setMaximumSize(ANY_HEIGHT, bounds.height)
  }

  const openBar = (): BrowserWindow => {
    const window = makeBar({
      ...barPlace(kept.bar, areaNear, screen.getPrimaryDisplay().workArea),
      frame: false,
      alwaysOnTop: true,
      maximizable: false,
      fullscreenable: false,
      // On Windows a click on the bar leaves the keyboard with the sim. `bar-keyboard` takes it while there is
      // something to type.
      focusable: process.platform !== 'win32',
      skipTaskbar: false
    })
    window.setAlwaysOnTop(true, 'screen-saver')
    if (process.platform === 'darwin') window.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true })
    window.on('moved', keep)
    window.on('resized', keep)
    window.on('closed', () => {
      bar = null
      // Closed while it is the window shown: the pilot closed the app.
      if (view === 'bar' && !full.isDestroyed()) full.close()
    })
    return window
  }

  const show = (next: View): void => {
    if (full.isDestroyed()) return
    view = next
    if (next === 'bar') {
      bar ??= openBar()
      bar.showInactive()
      full.hide()
    } else {
      full.show()
      full.focus()
      bar?.hide()
    }
    keep()
  }

  full.on('closed', () => {
    view = 'full'
    bar?.destroy()
  })

  ipcMain.handle('view', (_event, next: unknown) => {
    if (isView(next)) show(next)
  })
  ipcMain.handle('view-key', () => (globalShortcut.isRegistered(VIEW_KEY) ? VIEW_KEY_LABEL : null))
  ipcMain.handle('bar-height', (event, height: unknown) => {
    if (!bar || event.sender !== bar.webContents || typeof height !== 'number' || !Number.isFinite(height)) return
    const now = bar.getBounds()
    const next = withHeight(now, Math.ceil(height), areaNear(now))
    if (next.height !== now.height) place(bar, next)
  })
  // The bar's own sides. Windows puts the edge it resizes a window by outside what is drawn of one with no frame, and
  // everything inside it moves the bar.
  ipcMain.handle('bar-side', (event, side: unknown, by: unknown) => {
    if (!bar || event.sender !== bar.webContents || !isSide(side)) return
    if (typeof by !== 'number' || !Number.isFinite(by)) {
      pulled = null
      keep()
      return
    }
    pulled ??= bar.getBounds()
    const { x, width } = withSide(pulled, side, by, areaNear(pulled))
    const now = bar.getBounds()
    // The height is the contents' own, and can change on the way as the words wrap.
    if (x !== now.x || width !== now.width) place(bar, { ...now, x, width })
  })
  ipcMain.handle('bar-keyboard', (event, wanted: unknown) => {
    if (process.platform !== 'win32' || !bar || event.sender !== bar.webContents) return
    bar.setFocusable(Boolean(wanted))
    if (wanted) bar.focus()
    else bar.blur()
  })

  if (remember) globalShortcut.register(VIEW_KEY, () => show(view === 'full' ? 'bar' : 'full'))
  show(kept.view)

  return {
    shown: () => (view === 'bar' && bar ? bar : full),
    show,
    send: (channel, ...args) => {
      for (const window of [full, bar]) {
        if (window && !window.isDestroyed()) window.webContents.send(channel, ...args)
      }
    }
  }
}
