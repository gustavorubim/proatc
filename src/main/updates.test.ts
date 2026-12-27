// A new version is put in only when the person says so, whatever this copy of the app can do by itself.

import { describe, expect, it, vi } from 'vitest'

type Handler = (given: { version: string; percent: number }) => void

const updater = vi.hoisted(() => ({
  events: new Map<string, Handler>(),
  installs: 0,
  // As electron-updater has them when nobody says anything.
  autoDownload: true,
  autoInstallOnAppQuit: true,
  on: (name: string, handler: Handler): void => void updater.events.set(name, handler),
  checkForUpdates: () => Promise.resolve(),
  quitAndInstall: () => {
    updater.installs += 1
  }
}))
vi.mock('electron-updater', () => ({ autoUpdater: updater }))
vi.mock('electron', () => ({ app: { isPackaged: true }, shell: {} }))

describe('a new version', () => {
  it.each(['win32', 'linux', 'darwin'])('is never installed as the app closes, on %s', async (platform) => {
    vi.resetModules()
    vi.useFakeTimers()
    vi.spyOn(process, 'platform', 'get').mockReturnValue(platform as NodeJS.Platform)
    Object.assign(updater, { autoInstallOnAppQuit: true, autoDownload: true, installs: 0 })
    const updates = await import('./updates')
    updates.startUpdates(() => undefined)
    const version = { version: '9.9.9', percent: 100 }
    expect(updater.autoInstallOnAppQuit).toBe(false)
    expect(updater.autoDownload).toBe(platform === 'win32') // Linux: only from an AppImage, which a test is not

    updater.events.get('update-available')?.(version)
    await updates.installUpdate(() => Promise.resolve())
    expect(updater.installs).toBe(0) // not there yet
    updater.events.get('update-downloaded')?.(version)
    expect(updater.installs).toBe(0)
    const order: string[] = []
    await updates.installUpdate(() => Promise.resolve(void order.push(`engine ended, ${updater.installs} installed`)))
    expect(order).toEqual(['engine ended, 0 installed'])
    expect(updater.installs).toBe(1)
    vi.useRealTimers()
    vi.restoreAllMocks()
  })
})
