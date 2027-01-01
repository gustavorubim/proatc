import { contextBridge, ipcRenderer } from 'electron'
import type { Connection, Side, UpdateState, View, WhatsNew } from '../shared/protocol'

// The only things the page can reach outside itself.
const api = {
  connection: (): Promise<Connection | null> => ipcRenderer.invoke('connection'),
  engineLog: (): Promise<{ lines: string[]; failure: string | null }> => ipcRenderer.invoke('engine-log'),
  onEngineLog: (listener: (line: string) => void): void => {
    ipcRenderer.on('engine-log', (_event, line: string) => listener(line))
  },
  onEngineExit: (listener: (message: string) => void): void => {
    ipcRenderer.on('engine-exit', (_event, message: string) => listener(message))
  },
  version: (): Promise<string> => ipcRenderer.invoke('app-version'),
  reveal: (path: string): Promise<boolean> => ipcRenderer.invoke('reveal', path),
  /** The system's folder picker, for the X-Plane folder. */
  chooseFolder: (): Promise<string | null> => ipcRenderer.invoke('choose-folder'),
  /** The system's file picker, for a flight plan. */
  choosePlan: (): Promise<string | null> => ipcRenderer.invoke('choose-plan'),
  updateState: (): Promise<UpdateState> => ipcRenderer.invoke('update-state'),
  checkForUpdates: (): Promise<UpdateState> => ipcRenderer.invoke('update-check'),
  installUpdate: (): Promise<void> => ipcRenderer.invoke('update-install'),
  openReleases: (): Promise<void> => ipcRenderer.invoke('update-open'),
  onUpdateState: (listener: (state: UpdateState) => void): void => {
    ipcRenderer.on('update-state', (_event, state: UpdateState) => listener(state))
  },
  /** What this version brings, the first time it runs after another; null when there is nothing to show. */
  whatsNew: (): Promise<WhatsNew | null> => ipcRenderer.invoke('news'),
  /** The notes of this version and the few before it; null when they cannot be read. */
  recentNotes: (): Promise<WhatsNew | null> => ipcRenderer.invoke('news-recent'),
  /** A picture of the notes, as a `data:` address. */
  notePicture: (address: string): Promise<string | null> => ipcRenderer.invoke('news-picture', address),
  notesSeen: (): Promise<void> => ipcRenderer.invoke('news-seen'),
  /** Close the app, the engine with it. */
  exit: (): Promise<void> => ipcRenderer.invoke('exit'),
  /** Change between the full window and the radio bar. */
  showView: (view: View): Promise<void> => ipcRenderer.invoke('view', view),
  /** The key that does the same from anywhere; null when another program has it. */
  viewKey: (): Promise<string | null> => ipcRenderer.invoke('view-key'),
  /** The height the bar's contents need. */
  barHeight: (height: number): Promise<void> => ipcRenderer.invoke('bar-height', height),
  /** A side of the bar pulled this far since it was taken hold of; null when it is let go. */
  barSide: (side: Side, by: number | null): Promise<void> => ipcRenderer.invoke('bar-side', side, by),
  /** Whether the bar has something to type into: it leaves the keyboard with the sim otherwise. */
  barKeyboard: (wanted: boolean): Promise<void> => ipcRenderer.invoke('bar-keyboard', wanted)
}

contextBridge.exposeInMainWorld('proatc', api)

export type ProAtcApi = typeof api
