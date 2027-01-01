// What the window shows, as a pure function of the messages received from the engine.

import type {
  Briefing,
  ChartPage,
  Charts,
  Chart,
  Debrief,
  PlanFiles,
  EngineMessage,
  EngineState,
  FlightReview,
  KeyChecked,
  MapLines,
  MapRoute,
  MapTile,
  SoundCheckEvent,
  Suggestion,
  HotkeyAction
} from '../../shared/protocol'
import { withContact, type Contact } from './layout'
import { initialLoading, withEngine, withLine, type Loading } from './loading'

export type LineKind = 'pilot' | 'atc' | 'atis' | 'note' | 'error' | 'coach' | 'chatter'

/** Whether a line is what somebody says, and not a message of the app's own. */
export const isSpoken = (kind: LineKind): boolean => kind !== 'note' && kind !== 'error'

export interface Line {
  id: number
  kind: LineKind
  who: string
  text: string
  meta?: string
  /** Other aircraft on the frequency: who answered, and what. Kept with the call, so that the two take one line. */
  reply?: { who: string; text: string }
}

export interface Store {
  link: 'connecting' | 'open' | 'closed'
  engine: EngineState | null
  log: Line[]
  transmitting: boolean
  /** The calls clicked and not yet answered, by label: their buttons wait, so that a call is not made twice. */
  calling: string[]
  /** Where the last call is on its way to an answer, for the indicator by the talk button. */
  activity: Activity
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
  /** The flight plan's briefing, as the engine sent it last. */
  briefing: Briefing | null
  /** The FAA's charts of the flight's airports, and the page of one, as the engine sent them last. */
  charts: Charts | null
  /** What a hotkey can be mapped to: asked for when the settings are opened. */
  hotkeyActions: HotkeyAction[]
  chartPage: ChartPage | null
  /** The plan files there are to choose from, as the engine sent them last. */
  planFiles: PlanFiles | null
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
  /** What became of the OpenRouter key last entered in this window. */
  keyChecked: KeyChecked | null
  /** The start waits for the X-Plane folder, and why the one last given was not taken. */
  folderWanted: boolean
  folderProblem: string | null
  nextId: number
}

export const MAX_LINES = 300
/** Of the other aircraft's lines fewer are kept, and besides those: a busy frequency must not push the pilot's own
 * conversation out of the log. */
export const MAX_CHATTER = 60

/** A call on its way to an answer: the key held, the words being written down, their meaning being worked out
 * (the language model), and the controller's answer being decided and voiced. */
export type Activity = 'idle' | 'listening' | 'transcribing' | 'understanding' | 'replying'

/** The stage a call reaches with this message from the engine. Anything that ends a call (an answer, a silence, an
 * error, a note such as "too short") ends the indicator too. */
export function activityAfter(activity: Activity, message: EngineMessage): Activity {
  // eslint-disable-next-line @typescript-eslint/switch-exhaustiveness-check -- a message about anything else leaves the call as it is
  switch (message.type) {
    case 'tx':
      return message.on ? 'listening' : 'transcribing'
    case 'pilot':
      return message.source === 'datalink' ? activity : 'understanding'
    case 'understood':
      return activity === 'understanding' ? 'replying' : activity
    case 'atc':
      return message.unprompted ? activity : 'idle'
    case 'silent':
    case 'error':
    case 'coach':
      return 'idle'
    case 'info':
      // "too short", "nothing heard": a call that ends before it is written down. A note at any other time (a radio
      // tuned, a datalink logon) is not about the call under way.
      return activity === 'transcribing' ? 'idle' : activity
    default:
      return activity
  }
}

export const initialStore: Store = {
  link: 'connecting',
  engine: null,
  log: [],
  transmitting: false,
  calling: [],
  activity: 'idle',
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
  briefing: null,
  charts: null,
  planFiles: null,
  hotkeyActions: [],
  chartPage: null,
  phrase: null,
  pairing: 'no',
  soundCheck: null,
  report: null,
  review: null,
  shared: null,
  keyChecked: null,
  folderWanted: false,
  folderProblem: null,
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
  /** A call was clicked in this window: its button waits from now, not from when the engine has heard of it. */
  | { type: 'clicked'; label: string }
  | { type: 'click_forgotten'; label: string }
  | { type: 'pair'; pairing: Store['pairing'] }
  | { type: 'close_debrief' }
  | { type: 'sound_check_answered' }
  | { type: 'close_sound_check' }
  | { type: 'close_report' }
  | { type: 'close_review' }
  | { type: 'forget_key_check' }

function push(store: Store, kind: LineKind, who: string, text: string, meta?: string, reply?: Line['reply']): Store {
  const line: Line = { id: store.nextId, kind, who, text, meta, reply }
  const others = kind === 'chatter'
  const most = others ? MAX_CHATTER : MAX_LINES
  const alike = store.log.filter((before) => (before.kind === 'chatter') === others)
  const oldest = alike.length >= most ? alike[alike.length - most]?.id : undefined // makes room for this one
  return { ...store, log: [...store.log.filter((before) => before.id !== oldest), line], nextId: store.nextId + 1 }
}

/** Attach a small annotation to the most recent line of a kind. */
function annotate(store: Store, kind: LineKind, meta: string): Store {
  const found = store.log.findLastIndex((line) => line.kind === kind)
  return { ...store, log: store.log.map((line, index) => (index === found ? { ...line, meta } : line)) }
}

const SOURCE_LABEL = {
  voice: 'voice',
  typed: 'typed',
  clicked: 'clicked',
  copilot: 'copilot',
  datalink: 'datalink'
} as const

/** How the engine says that the flight was started again (server.py, new_flight): the controllers so far go. */
export const NEW_FLIGHT = 'New flight:'

/** How the lines of a failed start begin, in the engine's output. */
const START_FAILED = ['error: ', 'Pro ATC could not start: ', 'cause: ', 'Caused by: ', 'hint: ', '× ', '├─▶ ', '╰─▶ ']

export function reduce(store: Store, action: Action): Store {
  if (action.type === 'link') {
    // Connected again: the engine sends what was said from the start, so what is already here would be there twice.
    const again = action.link === 'open' && store.engine !== null
    // What was on its way is not known any more: no button waits for an answer that was missed.
    return {
      ...store,
      link: action.link,
      calling: [],
      ...(again ? { log: [], contacts: [], lastInstruction: null } : {})
    }
  }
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
  if (action.type === 'clicked') {
    return store.calling.includes(action.label) ? store : { ...store, calling: [...store.calling, action.label] }
  }
  if (action.type === 'click_forgotten') {
    return { ...store, calling: store.calling.filter((label) => label !== action.label) }
  }
  if (action.type === 'pair') return { ...store, pairing: action.pairing }
  if (action.type === 'close_debrief') return { ...store, debrief: null }
  if (action.type === 'forget_key_check') return { ...store, keyChecked: null }
  if (action.type === 'close_report') return { ...store, report: null }
  if (action.type === 'close_review') return { ...store, review: null, shared: null }
  if (action.type === 'close_sound_check') {
    return store.soundCheck?.state === 'done' || store.soundCheck?.state === 'refused'
      ? { ...store, soundCheck: null }
      : store
  }
  if (action.type === 'sound_check_answered') {
    // One answer per question: the buttons go until the engine asks the next one.
    return store.soundCheck?.state === 'question' || store.soundCheck?.state === 'record'
      ? { ...store, soundCheck: { ...store.soundCheck, state: 'running', question: undefined } }
      : store
  }

  const message = action.message
  const next = reduceMessage(store, message)
  const activity = activityAfter(store.activity, message)
  return activity === next.activity ? next : { ...next, activity }
}

function reduceMessage(store: Store, message: EngineMessage): Store {
  switch (message.type) {
    case 'state':
      return { ...store, engine: message }
    case 'status':
      return store // for the engine's log and the journal: the window shows the loading bar instead
    case 'loading':
      return { ...store, loading: withEngine(store.loading, message.percent, message.download_mb) }
    case 'key_checked':
      return { ...store, keyChecked: message }
    case 'xplane_folder':
      return { ...store, folderWanted: message.wanted, folderProblem: null }
    case 'calling':
      return { ...store, calling: message.labels }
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
      return push(store, 'note', '', message.text ?? 'The controller stays silent.')
    case 'timings':
      return annotate(store, 'atc', `${message.total.toFixed(1)} s`)
    case 'atis':
      return push(store, 'atis', `${message.airport} ATIS ${message.mhz}`, message.text)
    case 'info': {
      const next = push(store, 'note', '', message.text)
      // A new flight: the last one's controllers and its last instruction are not this one's.
      return message.text.startsWith(NEW_FLIGHT) ? { ...next, contacts: [], lastInstruction: null } : next
    }
    case 'error': {
      const next = push(store, 'error', '', message.text)
      return store.folderWanted ? { ...next, folderProblem: message.text } : next
    }
    case 'coach':
      return push(store, 'coach', 'Instructor', message.text)
    case 'phrase': {
      const next = push(store, 'coach', 'Instructor', message.text ? `Say: “${message.text}”` : message.note)
      return { ...next, phrase: { id: store.nextId, text: message.text, intent: message.intent } }
    }
    case 'log_saved':
      return { ...push(store, 'note', '', `Flight log saved: ${message.path}`), savedLog: message.path }
    case 'chatter':
      // Other aircraft on the frequency: shown faintly, and never as the last instruction. A call that nobody answers
      // is the aircraft's own (an airfield without a controller), and the station says nothing.
      return message.answered
        ? push(store, 'chatter', message.station, message.said, undefined, {
            who: message.callsign,
            text: message.answered
          })
        : push(store, 'chatter', message.callsign, message.said)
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
    case 'briefing':
      return { ...store, briefing: message }
    case 'charts':
      return { ...store, charts: message }
    case 'plan_files':
      return { ...store, planFiles: message }
    case 'chart_page':
      return { ...store, chartPage: message }
    case 'capture':
      return store
    case 'hotkeys': {
      const { keys, recording, replaces, note } = message
      const hotkeys = { keys, recording, replaces, note }
      return store.engine ? { ...store, engine: { ...store.engine, hotkeys } } : store
    }
    case 'hotkey_actions':
      return { ...store, hotkeyActions: message.actions }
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

/** The call with the value it asked for, as it is said and as it is sent. Waypoints are written in capitals. */
export function filled(asked: Suggestion, value: string): { text: string; intent: Suggestion['intent'] } {
  const needs = asked.needs ?? 'destination'
  const said = needs === 'destination' ? value.trim() : value.trim().toUpperCase()
  return { text: asked.text.replace(`{${needs}}`, said), intent: { ...asked.intent, [needs]: said } }
}

/** What the window asks for before such a call is made. */
export function askFor(asked: Suggestion): { label: string; placeholder: string } {
  if (asked.needs === 'fix') return { label: 'Waypoint to go direct to', placeholder: 'e.g. BIBAX' }
  if (asked.needs === 'route') {
    return { label: 'New route, waypoints and airways in order', placeholder: 'e.g. BIBAX J45 ROMOK' }
  }
  if (asked.intent.intent === 'request_diversion') {
    return { label: 'Airport to divert to', placeholder: 'e.g. KRNO' }
  }
  return { label: 'Destination for the clearance request', placeholder: 'e.g. Paris Charles de Gaulle' }
}

/** Whether the call the pilot is filling in is still offered. A clearance request that asks for the destination
 * stops being offered once the flight plan gives it or the clearance is given, and the box asking for it closes. */
export function stillOffered(asked: Suggestion, offered: Suggestion[] | undefined): boolean {
  if (!offered) return true // no state yet: nothing has changed
  return offered.some((call) => call.needs === asked.needs && call.intent.intent === asked.intent.intent)
}
