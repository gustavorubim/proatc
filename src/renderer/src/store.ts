// What the window shows, as a pure function of the messages received from the engine.

import type {
  Chart,
  Debrief,
  EngineMessage,
  EngineState,
  FlightReview,
  MapLines,
  MapRoute,
  MapTile,
  SoundCheckEvent,
  Suggestion
} from '../../shared/protocol'
import { withContact, type Contact } from './layout'
import { initialLoading, withEngine, withLine, type Loading } from './loading'

export type LineKind = 'pilot' | 'atc' | 'atis' | 'note' | 'error' | 'coach' | 'chatter'

export interface Line {
  id: number
  kind: LineKind
  who: string
  text: string
  meta?: string
}

export interface Store {
  link: 'connecting' | 'open' | 'closed'
  engine: EngineState | null
  log: Line[]
  transmitting: boolean
  /** How far start-up has got: the loading bar, until the engine is ready. */
  loading: Loading
  lastInstruction: { station: string; text: string } | null
  /** The controllers who have spoken to this flight, in order. */
  contacts: Contact[]
  fatal: string | null
  savedLog: string | null
  debrief: Debrief | null
  /** The last answer to "Phraseology": the proper call for what was typed, or none and why. */
  phrase: { id: number; text: string; intent: Record<string, unknown> | null } | null
  /** The map of the airport the aircraft is at, once the engine has sent it. */
  chart: Chart | null
  /** What the traffic map draws under the aircraft, as the engine has sent it: tiles by 'lat,lon', and the lines. */
  mapTiles: Record<string, KeptTile>
  mapLines: MapLines | null
  /** The points of the flight plan, as the engine sent them last. */
  mapRoute: MapRoute | null
  /** A browser on another device: 'ask' for the pairing code, 'wrong' when the engine refused it. */
  pairing: 'no' | 'ask' | 'wrong'
  /** The sound check while it runs, and its outcome until it is closed. */
  soundCheck: SoundCheckEvent | null
  /** The problem report just written: where it is, and where to open an issue. */
  report: { path: string; issue: string } | null
  /** "Review my flight": the last review, until it is closed. */
  review: FlightReview | null
  /** The anonymous copy of the reviewed flight, once written. */
  shared: { path: string; issue: string } | null
  nextId: number
}

export const MAX_LINES = 300

export const initialStore: Store = {
  link: 'connecting',
  engine: null,
  log: [],
  transmitting: false,
  loading: initialLoading,
  lastInstruction: null,
  contacts: [],
  fatal: null,
  savedLog: null,
  debrief: null,
  chart: null,
  mapTiles: {},
  mapLines: null,
  mapRoute: null,
  phrase: null,
  pairing: 'no',
  soundCheck: null,
  report: null,
  review: null,
  shared: null,
  nextId: 1
}

/** Tiles of the traffic map's background kept at once: the ones sent longest ago go first. */
export const MAX_MAP_TILES = 160

/** One degree by one degree of the traffic map's background, as kept: each part with the size it was made for. */
export interface KeptTile {
  lat: number
  lon: number
  /** The picture of the ground; `image` is null where X-Plane has no scenery (open sea). Null: not asked for yet. */
  ground: { size: number; image: string | null } | null
  /** The water: polygons, each a list of rings of latitudes and longitudes in turn, or all of the tile. */
  water: { size: number; shapes: number[][][] | 'sea' } | null
}

/**
 * The tiles with one more from the engine. An answer holds only what was asked for: the ground, the water or
 * both, so what the tile already had of the other is kept.
 */
export function withTile(tiles: Record<string, KeptTile>, tile: MapTile): Record<string, KeptTile> {
  const key = `${tile.lat},${tile.lon}`
  const before = tiles[key]
  const merged: KeptTile = {
    lat: tile.lat,
    lon: tile.lon,
    ground: tile.terrain ? { size: tile.size, image: tile.image } : (before?.ground ?? null),
    water: tile.water !== null ? { size: tile.size, shapes: tile.water } : (before?.water ?? null)
  }
  const rest = Object.entries(tiles).filter(([name]) => name !== key)
  return Object.fromEntries([...rest.slice(Math.max(rest.length - (MAX_MAP_TILES - 1), 0)), [key, merged]])
}

export type Action =
  | { type: 'link'; link: Store['link'] }
  | { type: 'fatal'; text: string }
  /** A line of the engine's output, from the app's main process: measured for the loading bar, never shown. */
  | { type: 'engine_log'; line: string }
  | { type: 'message'; message: EngineMessage }
  | { type: 'pair'; pairing: Store['pairing'] }
  | { type: 'close_debrief' }
  | { type: 'sound_check_answered' }
  | { type: 'close_sound_check' }
  | { type: 'close_report' }
  | { type: 'close_review' }

function push(store: Store, kind: LineKind, who: string, text: string, meta?: string): Store {
  const line: Line = { id: store.nextId, kind, who, text, meta }
  return { ...store, log: [...store.log, line].slice(-MAX_LINES), nextId: store.nextId + 1 }
}

/** Attach a small annotation to the most recent line of a kind. */
function annotate(store: Store, kind: LineKind, meta: string): Store {
  for (let index = store.log.length - 1; index >= 0; index--) {
    if (store.log[index].kind === kind) {
      const log = store.log.slice()
      log[index] = { ...log[index], meta }
      return { ...store, log }
    }
  }
  return store
}

const SOURCE_LABEL = {
  voice: 'voice',
  typed: 'typed',
  clicked: 'clicked',
  copilot: 'copilot',
  datalink: 'datalink'
} as const

/** How the engine says that the flight was started again (server.py, new_flight): the controllers so far go. */
const NEW_FLIGHT = 'New flight:'

/** How the lines of a failed start begin, in the engine's output. */
const START_FAILED = ['error: ', 'Pro ATC could not start: ']

export function reduce(store: Store, action: Action): Store {
  if (action.type === 'link') return { ...store, link: action.link }
  if (action.type === 'fatal') return { ...store, fatal: action.text }
  if (action.type === 'engine_log') {
    const loading = withLine(store.loading, action.line)
    // A failure to start is said as it is: the bar does not say what went wrong. uv's own ("error: Failed to
    // download …"), and the engine's (server.py), which may come before the window is connected to hear it.
    const text = action.line.trim()
    const next = loading === store.loading ? store : { ...store, loading }
    const failed = START_FAILED.some((start) => text.startsWith(start)) && !store.engine?.ready
    // The lines are passed on as they come and again when the window opens: each failure is said once.
    return failed && !store.log.some((line) => line.kind === 'error' && line.text === text)
      ? push(next, 'error', '', text)
      : next
  }
  if (action.type === 'pair') return { ...store, pairing: action.pairing }
  if (action.type === 'close_debrief') return { ...store, debrief: null }
  if (action.type === 'close_report') return { ...store, report: null }
  if (action.type === 'close_review') return { ...store, review: null, shared: null }
  if (action.type === 'close_sound_check') {
    return store.soundCheck?.state === 'done' || store.soundCheck?.state === 'refused'
      ? { ...store, soundCheck: null }
      : store
  }
  if (action.type === 'sound_check_answered') {
    // One answer per question: the buttons go until the engine asks the next one.
    return store.soundCheck?.state === 'question'
      ? { ...store, soundCheck: { ...store.soundCheck, state: 'running', question: undefined } }
      : store
  }

  const message = action.message
  switch (message.type) {
    case 'state':
      return { ...store, engine: message }
    case 'status':
      return store // for the engine's log and the journal: the window shows the loading bar instead
    case 'loading':
      return { ...store, loading: withEngine(store.loading, message.percent) }
    case 'tx':
      return { ...store, transmitting: message.on }
    case 'pilot':
      return push(
        store,
        'pilot',
        message.source === 'copilot' ? 'Copilot' : 'You',
        message.text,
        SOURCE_LABEL[message.source]
      )
    case 'understood':
      return annotate(store, 'pilot', message.intent.replaceAll('_', ' '))
    case 'atc': {
      const next = push(
        store,
        'atc',
        message.station,
        message.shown ?? message.text,
        message.shown ? 'datalink' : undefined
      )
      // The frequency is the tuned one when that is this controller's: a message can come from another.
      const radio = store.engine?.radio
      const mhz = radio?.station?.callsign === message.station ? radio.mhz : null
      return {
        ...next,
        lastInstruction: { station: message.station, text: message.text },
        contacts: withContact(store.contacts, message.station, mhz)
      }
    }
    case 'silent':
      return push(store, 'note', '', message.text ?? 'Readback correct. The controller stays silent.')
    case 'timings':
      return annotate(store, 'atc', `${message.total.toFixed(1)} s`)
    case 'atis':
      return push(store, 'atis', `${message.airport} ATIS ${message.mhz}`, message.text)
    case 'info': {
      const next = push(store, 'note', '', message.text)
      return message.text.startsWith(NEW_FLIGHT) ? { ...next, contacts: [] } : next
    }
    case 'error':
      return push(store, 'error', '', message.text)
    case 'coach':
      return push(store, 'coach', 'Instructor', message.text)
    case 'phrase': {
      const next = push(store, 'coach', 'Instructor', message.text ? `Say: “${message.text}”` : message.note)
      return { ...next, phrase: { id: store.nextId, text: message.text, intent: message.intent } }
    }
    case 'log_saved':
      return { ...push(store, 'note', '', `Flight log saved: ${message.path}`), savedLog: message.path }
    case 'chatter':
      // Other aircraft on the frequency: shown faintly, and never as the last instruction.
      return push(push(store, 'chatter', message.station, message.said), 'chatter', message.callsign, message.answered)
    case 'debrief':
      return { ...store, debrief: message }
    case 'chart':
      return { ...store, chart: message }
    case 'map_tile':
      return { ...store, mapTiles: withTile(store.mapTiles, message) }
    case 'map_lines':
      return { ...store, mapLines: message }
    case 'map_route':
      return { ...store, mapRoute: message }
    case 'capture':
      return store
    case 'sound_check':
      if (message.state === 'done' && message.verdict) {
        return { ...push(store, 'note', '', message.verdict), soundCheck: message }
      }
      return { ...store, soundCheck: message }
    case 'flight_review':
      // Another flight was picked: the copy written of the one before is not this one's.
      return { ...store, review: message, shared: message.journal === store.review?.journal ? store.shared : null }
    case 'flight_shared':
      return {
        ...push(store, 'note', '', `Anonymous copy of the flight saved: ${message.path}`),
        shared: { path: message.path, issue: message.issue }
      }
    case 'report_saved':
      return {
        ...push(store, 'note', '', `Problem report saved: ${message.path}`),
        report: { path: message.path, issue: message.issue }
      }
    default:
      return store
  }
}

/** Fill in the value a suggested call asked for. */
export function fillDestination(text: string, destination: string): string {
  return text.replace('{destination}', destination.trim())
}

/** Whether the call the pilot is filling in is still offered. A clearance request that asks for the destination
 * stops being offered once the flight plan gives it or the clearance is given, and the box asking for it closes. */
export function stillOffered(asked: Suggestion, offered: Suggestion[] | undefined): boolean {
  if (!offered) return true // no state yet: nothing has changed
  return offered.some((call) => call.needs === asked.needs && call.intent.intent === asked.intent.intent)
}
