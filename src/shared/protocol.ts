// Messages between the Python engine (src/proatc/server.py) and the app. Keep in step with events.py.

/** The app's windows: the full one, or the radio bar, a small one that stays above the sim. */
export type View = 'full' | 'bar'

/** A side of the radio bar, pulled to change its width. */
export type Side = 'left' | 'right'

export interface Suggestion {
  label: string
  text: string
  intent: Record<string, unknown>
  /** What the app asks for before the call is made, and puts in place of its name in braces in `text`. */
  needs?: 'destination' | 'fix' | 'route'
  primary?: boolean
  /** The key or button that makes this call, as the pilot recorded it. */
  hotkey?: string
}

/** What a hotkey can be mapped to. */
export interface HotkeyAction {
  id: string
  name: string
  group: string
}

export interface Hotkey {
  action: string
  /** What is pressed, as the engine keeps it. */
  on: string
  /** What is pressed, for reading: "Ctrl+1", or a joystick and its button. */
  label: string
  /** What it does, for reading. */
  name: string
  /** Pressing it also writes something in a text field: it is a letter, say, with no Ctrl or Alt. */
  types: boolean
}

/** The radio calls on keys and joystick buttons. */
export interface Hotkeys {
  keys: Hotkey[]
  /** The action the next press is mapped to; null when nothing is being recorded. */
  recording: string | null
  /** The hotkey that press takes the place of. */
  replaces: string | null
  /** What came of the last recording, when there is something to say. */
  note: string
}

/** What a station does (navdata.py), or the en-route centre. */
export type StationKind = 'atis' | 'delivery' | 'ground' | 'tower' | 'departure' | 'approach' | 'unicom' | 'center'

/** Where the language model runs. */
export type Provider = 'openrouter' | 'local' | 'builtin'

export interface Frequency {
  mhz: string
  kind: StationKind
  label: string
  tuned: boolean
}

/** An airport's map: metres east and north of its reference point. Sent once, when asked for. */
export interface Chart {
  ident: string
  name: string
  runways: { name: string; width: number; ends: [RunwayEnd, RunwayEnd] }[]
  /** Polygons of rings of x, y, x, y…; a polygon's first ring is its outline, the rest are holes. */
  pavement: number[][][]
  /** Centrelines, as x1, y1, x2, y2… per taxiway. */
  taxiways: { name: string; lines: number[] }[]
  labels: { name: string; at: [number, number] }[]
  stands: { name: string; at: [number, number] }[]
  bounds: [number, number, number, number]
}

/** Where the aircraft is on that map, and the taxi route it was given. */
export interface TaxiView {
  ident: string
  position: [number, number]
  heading: number
  route?: {
    /** From the aircraft to the place it must stop: the next runway to hold short of, or the end. */
    cleared: [number, number][]
    /** The rest of the route, not yet cleared. */
    beyond: [number, number][]
    goal: { label: string; at: [number, number] }
    hold?: { runway: string; at: [number, number] }
  }
}

/** One aircraft on the traffic map: a real one from the feed, or one of the sim's own. */
export interface TrafficTarget {
  /** A real aircraft: its 24-bit address in hex. One of the sim's own: "sim3". */
  id: string
  lat: number
  lon: number
  /** Feet above sea level; null on the ground. */
  alt: number | null
  /** Degrees true; null when unknown (a parked aircraft). */
  hdg: number | null
  /** Knots. */
  gs: number
  /** Feet per minute, rounded to 100. */
  vs: number
  ground: boolean
  /** Callsign or registration; may be empty. */
  callsign: string
  /** ICAO type, "B738"; may be empty. */
  kind: string
  /** Distance from the user's aircraft. */
  nm: number | null
  /** Empty, or why the controllers leave it out: "position jumps", "already in the sim"… */
  ignored: string
  /** Empty, or what it is to the user right now: "holding you", "ahead of you", "traffic called"… */
  role: string
  /** A real aircraft the controller on the tuned frequency has just spoken to (partyline.py). */
  talking?: boolean
  /** One of X-Plane's own aircraft, not from the feed. */
  sim?: boolean
}

/**
 * How the aircraft is following its flight plan (routemap.py): sent with every position. The points themselves
 * are a `MapRoute`, asked for with `map_route` when `id` is not the one the window has.
 */
export interface RouteProgress {
  /** Changes when the points do: a new plan, the SID as cleared, an approach. */
  id: string
  /** Which of the points is being flown to; the ones before it are behind. */
  next: number | null
  /** Its name; empty when it has none. */
  to: string
  to_next_nm: number | null
  /** How far to the side of the leg being flown. null: on the ground, or there is no track to be on. */
  off_nm: number | null
  side: 'left' | 'right' | ''
  /** Why the distance off the track is not given: cleared direct, flown on headings, or round weather. */
  note: 'direct' | 'vectors' | 'deviating' | ''
}

/**
 * What a departure or an arrival publishes at a waypoint: at or above, at or below (the same for "at"), in feet, and
 * a speed. As printed on the chart: a controller may have said otherwise since.
 */
export interface RouteLimit {
  above?: number
  below?: number
  kt?: number
}

/**
 * A waypoint of the flight plan: its name, latitude, longitude, the part of the route it belongs to, and what is
 * published there, if anything.
 */
export type RoutePoint = [
  string,
  number,
  number,
  'airport' | 'sid' | 'route' | 'star' | 'approach' | 'runway' | 'start',
  RouteLimit?
]

/**
 * The flight plan from the departure airport to the destination, in the order flown: the SID, the route with
 * its airways, the STAR and the approach. Sent only to the window that asked (`map_route`).
 */
export interface MapRoute {
  type: 'map_route'
  id: string
  points: RoutePoint[]
}

/**
 * The map of what is around the aircraft (server.py, traffic_view): sent while the sim is connected. With
 * real-world traffic off it has the sim's own aircraft only, and `status.off`.
 */
export interface TrafficView {
  status: {
    /** Real-world traffic is switched off: nothing below was asked of anyone. */
    off?: boolean
    /** "adsb.lol", or "recording" for a saved feed. */
    source: string
    /** Who the data is from and its licence: shown on the map. */
    attribution: string
    recorded: boolean
    count: number
    /** Seconds since the last good answer; null before the first. */
    age_s: number | null
    /** Empty, or what went wrong with the last request. */
    error: string
    radius_nm: number
    requests_left: number | null
    /** What is held for real aircraft ("departure KLAX 07L/25R"), and the seconds left before it is given anyway. */
    waiting: Record<string, number>
    /**
     * The runways real aircraft are seen landing on and leaving, by airport, while the controllers read the
     * runway in use from them. `sure`: enough aircraft to stand against the wind.
     */
    runways: Record<string, { landing: string[]; departing: string[]; aircraft: number; sure: boolean }>
  }
  own: { lat: number; lon: number; heading: number; altitude_ft: number; on_ground: boolean }
  /** Nearest first. */
  targets: TrafficTarget[]
  /** Each runway: the name, latitude and longitude of both its ends. */
  airports: {
    ident: string
    name: string
    lat: number
    lon: number
    runways: [RunwayEnd, RunwayEnd][]
  }[]
  /**
   * What the map can draw besides the aircraft, and offers a switch for: from this X-Plane's own files
   * (mapdata.py), and `route` while there is a flight plan.
   */
  layers?: Partial<Record<'terrain' | 'water' | 'borders' | 'airspace' | 'route', boolean>>
  /** null: no flight plan. */
  route?: RouteProgress | null
}

/**
 * One degree by one degree of the traffic map's background, named by its south-west corner: the ground as a
 * picture, the water as polygons. Sent only to the window that asked (`map_tiles`).
 */
export interface MapTile {
  type: 'map_tile'
  lat: number
  lon: number
  /** Pixels along each side of the picture. */
  size: number
  /** Whether the ground was asked for. */
  terrain: boolean
  /** A PNG in a data URL, clear where there is water; null where X-Plane has no heights (open sea, or no scenery). */
  image: string | null
  /**
   * Each polygon a list of rings, each ring latitudes and longitudes in turn; a ring inside another is an island.
   * 'sea': the whole tile is water. null: not asked for.
   */
  water: number[][][] | 'sea' | null
}

/** The borders and the airspace that reach into a box (`map_lines`). null: not asked for. */
export interface MapLines {
  type: 'map_lines'
  /** South, west, north, east. */
  box: [number, number, number, number]
  /** Countries, states and provinces: latitudes and longitudes in turn. */
  borders: { name: string; points: number[] }[] | null
  /** Control zones and class B, C and D airspace, the largest first. `ceiling_ft` null: no upper limit. */
  airspace: { kind: string; name: string; floor_ft: number; ceiling_ft: number | null; points: number[] }[] | null
}

/**
 * The AIRAC cycle of the navigation data the sim loads (airac.py), against the calendar and the flight plan.
 * Nothing is downloaded: the cycle in force follows from the date.
 */
export interface NavData {
  /** "2612"; empty when the sim's files do not say. */
  cycle: string
  /** The first and the last day it is in force, "2026-11-26"; empty with an empty cycle. */
  from: string
  to: string
  /** The cycle in force today. */
  current: string
  /** How many cycles the sim's data is behind that one: 0 when it is the one in force, negative for one to come. */
  behind: number | null
  /** 'custom': an update in X-Plane's Custom Data folder. 'default': what came with X-Plane. */
  source: 'custom' | 'default'
  /** The cycle the flight plan was made on, when its planner says; empty otherwise. */
  plan: string
  /** Empty, or what to know about a plan made on another cycle than the sim's data. */
  warning: string
}

/** One thing checked about this computer without the person (system_check.py). ok null: could not be told. */
export interface ComputerCheck {
  id: string
  label: string
  ok: boolean | null
  text: string
  /** What to do about it, when it failed. */
  fix: string
}

export type SoundCheckAnswer = boolean | 'record' | null

/** One step of a finished sound check, as the window lists it. */
export interface SoundCheckStep {
  title: string
  text: string
  answer: boolean | null
  problems: string[]
}

/** The sound check as it goes (soundcheck.py): "question" waits for a yes or a no, "record" for the person to be
 * ready to speak. */
export interface SoundCheckEvent {
  type: 'sound_check'
  state: 'running' | 'question' | 'record' | 'done' | 'refused'
  step?: number
  total?: number
  title?: string
  /** What is happening, or what was measured. */
  text?: string
  question?: string
  /** The question can be answered with 'record' too: the microphone is recorded once more. */
  again?: boolean
  /** While running: the microphone is recording, for this many seconds from now. 0: it is not. */
  seconds?: number
  verdict?: string
  steps?: SoundCheckStep[]
}

/** The aircraft's datalink (CPDLC), answered on this computer. */
export interface Datalink {
  on: boolean
  /** An aircraft asked over a secure connection and was not answered: it does not trust the certificate, or there is none. */
  secure: boolean
  zibo: 'on' | 'off' | 'old' | 'clash' | 'no_xppython3' | 'no_xplane'
  /** 'old': led here by an older Pro ATC, without the certificate the ToLiss needs. */
  toliss: 'on' | 'off' | 'old' | 'unavailable'
  /** The codes an aircraft can log on to from where it is, the centre's first. */
  codes: string[]
  /** The code it is logged on to; empty when it is not. */
  unit: string
  /** An aircraft has asked for its messages in the last minutes. */
  heard: boolean
}

/** Why X-Plane cannot be read, by kind; `text` is what to tell the person. */
export interface XPlaneProblem {
  kind: 'refused' | 'version' | 'no_flight' | 'timeout' | 'lost' | 'other'
  text: string
}

/** The link to X-Plane: data coming in, how old the last of it is, and why there is none. */
export interface XPlaneLink {
  connected: boolean
  /** Seconds since the sim last sent a value; null when it never has. */
  age_s: number | null
  /** Connected, but nothing has come for a few seconds. */
  stale: boolean
  /** The sim says it is paused. */
  paused?: boolean
  problem: XPlaneProblem | null
}

export interface BuiltinModel {
  key: string
  name: string
  size_gb: number
  memory_gb: number
  /** Of `measured_with` calls in unusual wording: understood, and asked again. */
  right: number
  asked: number
  seconds: number
  licence: string
  page: string
  installed: boolean
}

/** The small language models the app downloads and runs itself (builtin.py). */
export interface BuiltinModels {
  /** False where there is none for this kind of computer. */
  available: boolean
  state: 'off' | 'starting' | 'ready' | 'failed'
  model: string | null
  fetching: string | null
  /** 0 to 1. */
  progress: number
  note: string
  measured_with: number
  models: BuiltinModel[]
}

export interface EngineState {
  datalink?: Datalink | null
  type: 'state'
  ready: boolean
  status: {
    sim: boolean
    has_key: boolean
    model: string
    /** What to hold to talk, empty where nothing is set; not sent to a phone or tablet. */
    ptt_key?: string
    stt_device: string | null
    can_tune?: boolean
    provider?: Provider
    /** What the copilot does on the radio. */
    copilot?: 'off' | 'readbacks' | 'full'
    /** What it does once it is switched on: what it did last. */
    copilot_help?: 'readbacks' | 'full'
    /** The link to X-Plane (xpbridge.status): null before the engine is ready. */
    xplane?: XPlaneLink | null
  }
  /** What the sim says of the aircraft (xpbridge.describe): each is left out when the sim does not say it. */
  aircraft: {
    callsign?: string
    /** The callsign as it is said on the radio. */
    callsign_spoken?: string
    aircraft_type?: string
    on_ground?: boolean
    lat?: number
    lon?: number
    altitude_ft?: number
    height_agl_ft?: number
    airspeed_kt?: number
    groundspeed_kt?: number
    vertical_speed_fpm?: number
    heading_mag?: number
    com1_mhz?: string
    com2_mhz?: string
    squawk?: string
  } | null
  radio: {
    mhz: string | null
    station: { callsign: string; kind: StationKind; airport: string | null; distance_nm: number } | null
    /** The radio selected for transmitting (1 or 2) while it is off or has no power. */
    off?: number | null
    /** The COM radio that is not transmitted on: heard when the aircraft's audio panel has it on. */
    second?: { radio: number; mhz: string; listening: boolean; station: string | null; kind: StationKind | null }
  } | null
  airport: {
    ident: string
    name: string
    frequencies: Frequency[]
    atis_letter?: string
    atis_name?: string
    runways_in_use?: string[]
    wind?: string
    pressure?: string
    temperature?: string
    /** The current ATIS, written down: what the recording says, row by row. */
    atis?: { label: string; value: string; alert?: boolean }[]
    /** The airport's real digital ATIS, where it has one and the setting is on. */
    real_atis?: RealAtis
  } | null
  flight: {
    phase?: string
    flight_rules?: string
    /** Not cleared either way yet: what the controllers take the flight for. */
    rules_taken?: FlightRules
    /** With `rules_taken`: as the pilot has said or chosen. Without it, a flight with a plan is taken for IFR and one
     * without for VFR. */
    rules_said?: FlightRules
    destination?: string
    assigned_squawk?: string
    assigned_runway?: string
    sid?: string
    star?: string
    cleared_altitude_ft?: number
    approach?: string
    /** The approach above is cleared, not only to be expected. */
    approach_cleared?: boolean
    /** Held short or in position for traffic: the takeoff clearance follows unasked. */
    holding_for_traffic?: boolean
    heading?: number
    speed_kt?: number
    direct_to?: string
    holding?: string
    next_frequency?: string
    emergency?: string
    /** What is wrong, or why the flight diverted: "engine failure". */
    trouble?: string
    minimum_fuel?: boolean
    /** The transponder says 7600: the controllers send instructions and wait for no readback. */
    radio_failure?: boolean
    stand?: string
    hold_short?: string
    service?: string
    cleared_level?: string
    /** Why the departure cleared is not the one filed: it does not leave from the runway in use. */
    sid_note?: string
  } | null
  plan: {
    origin?: string
    destination?: string
    route?: string
    cruise_ft?: number
    sid?: string
    star?: string
    /** As filed: "BAW123". */
    callsign?: string
    source?: string
    /** The navigation data cycle it was made on, "2612", when the planner says (SimBrief does). */
    airac?: string
    /** It came with a briefing to read, asked for with `briefing`: the briefing's id, another one when it changes. */
    briefing?: string
    /** An airport of it is in the United States: the FAA's charts can be asked for with `charts`. Another one when the
     * charts the flight needs change. */
    charts?: string
    /** The file it was loaded from was saved again since: it can be loaded again, with `plan_file`. */
    saved_again?: { file: string; name: string; saved: number }
    /** Words of a route typed in or read from a file that are in none of the sim's data: left out of the route. */
    not_found?: string[]
  } | null
  /** null: no navigation data was found in the X-Plane folder. */
  navdata?: NavData | null
  /** Controlled or restricted airspace the aircraft is inside, smallest first. */
  airspace?: { kind: string; name: string; floor_ft: number; ceiling_ft: number | null }[]
  /** In the air: the en-route centre for where the aircraft is. */
  centre?: { mhz: string; callsign: string; tuned: boolean } | null
  /** On the ground at an airport: the aircraft on its map. */
  map?: TaxiView | null
  /** With real-world traffic on: the aircraft around, for the traffic map. */
  traffic?: TrafficView | null
  /** Not sent to a paired phone or tablet, like `settings`, `hotkeys` and the rest of what is the computer's own. */
  simbrief_user?: string
  /** The callsign given in the app, when it is the one in use; empty otherwise. */
  callsign_set?: string
  settings?: {
    values: {
      audio: {
        input_name: string | null
        output_name: string | null
        input_device: number | null
        output_device: number | null
      }
      ptt: { key: string; joystick: string | null; joystick_button: number | null }
      tts: {
        engine: 'kokoro' | 'phonon'
        voice: string
        atis_voice: string
        pilot_voice: string
        speed: number
        speak_pilot_text: boolean
        vary_voices: boolean
        local_accents: boolean
        /** Processor cores making speech may use at once; 0: all of them. */
        threads: number
      }
      llm: {
        model: string
        provider: Provider
        local_url: string
        local_model: string
        builtin_model: string
        builtin_graphics: boolean
      }
      radio: { enabled: boolean }
      atc: {
        holding: 'never' | 'sometimes' | 'always'
        copilot: 'off' | 'readbacks' | 'full'
        /** What the copilot does once it is switched on: what it did last. */
        copilot_help: 'readbacks' | 'full'
        traffic: boolean
        chatter: 'off' | 'some' | 'busy'
        second_radio: boolean
        radio_power: boolean
        real_atis: boolean
        real_traffic: boolean
        datalink: boolean
      }
      sim: { allow_tuning: boolean; auto_tune: boolean; quiet_atis: boolean; xplane_path: string | null }
      remote: { enabled: boolean }
      /** As they are kept; `hotkeys` of the state is what is shown. */
      hotkeys: unknown
    }
    options: {
      inputs: { id: number; name: string }[]
      outputs: { id: number; name: string }[]
      voices: string[]
      joysticks: string[]
    }
    capturing: boolean
  }
  cost: { calls: number; prompt_tokens: number; completion_tokens: number; cost: number }
  /** "This computer" in the settings. */
  computer?: ComputerCheck[]
  hotkeys?: Hotkeys | null
  sound_check?: { running: boolean; last: string }
  builtin?: BuiltinModels | null
  /** How the user's own local model did with a few calls; null until it has been tried. */
  model_test?: { right: number; of: number; enough: boolean; error: string } | null
  /** The app's screen in a browser on another device. */
  remote?: {
    available: boolean
    enabled: boolean
    running: boolean
    url: string
    /** Shown while a pairing window is open, for one device; empty otherwise. */
    code: string
    /** Seconds left in the pairing window. */
    pairing_s: number
    /** Devices paired and remembered. */
    devices: number
  }
  suggestions: Suggestion[]
}

/** Something that went wrong on the radio's side of the flight, found in its journal (health.py). */
export interface HealthFinding {
  time: string
  kind: string
  title: string
  text: string
  detail: string
}

export interface Debrief {
  type: 'debrief'
  minutes: number
  transmissions: number
  /** How many of them were spoken, clicked, typed, or the copilot's. */
  by_source?: Record<string, number>
  controller_calls: number
  stations: string[]
  readbacks: { given: number; corrected: number; missed: number }
  say_again: number
  findings: { time: string; kind: string; text: string; said: string }[]
  score: number | null
  verdict: string
  notes?: string
  health: HealthFinding[]
}

/** An airport of the flight plan's briefing. */
export interface BriefingAirport {
  ident?: string
  name?: string
  runway?: string
  elevation_ft?: number
  transition_altitude_ft?: number
  transition_level_ft?: number
  metar?: string
  taf?: string
}

export interface BriefingAlternate extends BriefingAirport {
  distance_nm?: number
  level_ft?: number
  time_s?: number
  fuel?: number
  route?: string
}

/** One waypoint of the navigation log. `time_s` is from takeoff, `fuel` what is left there. */
export interface BriefingPoint {
  ident: string
  name?: string
  via?: string
  stage?: 'CLB' | 'CRZ' | 'DSC'
  altitude_ft?: number
  distance_nm?: number
  track?: number
  wind_dir?: number
  wind_kt?: number
  time_s?: number
  fuel?: number
}

/**
 * The flight plan's briefing (briefing.py): what SimBrief worked out, for the pilot to read. Anything it did not say is
 * left out. Times are Unix times, durations seconds, fuel and weights in `units`. Sent only to the window that asked.
 */
export interface Briefing {
  type: 'briefing'
  id: string
  units: '' | 'kg' | 'lb'
  callsign: string
  route: string
  origin: BriefingAirport
  destination: BriefingAirport
  alternates?: BriefingAlternate[]
  points?: BriefingPoint[]
  times?: { out?: number; off?: number; on?: number; in?: number; airborne_s?: number; block_s?: number }
  fuel?: Partial<
    Record<
      'taxi' | 'trip' | 'contingency' | 'alternate' | 'reserve' | 'etops' | 'extra' | 'ramp' | 'takeoff' | 'landing',
      number
    >
  >
  weights?: Partial<
    Record<'passengers' | 'cargo' | 'payload' | 'zfw' | 'tow' | 'ldw' | 'max_zfw' | 'max_tow' | 'max_ldw', number>
  >
  cruise?: {
    steps?: { from: string; level_ft: number }[]
    level_ft?: number
    mach?: number
    tas_kt?: number
    cost_index?: number
    /** A headwind is a minus. */
    wind_component_kt?: number
    isa_dev_c?: number
    distance_nm?: number
  }
  aircraft?: { type?: string; name?: string; registration?: string }
  remarks?: string
  /** When it was made. */
  made?: number
  airac?: string
}

export type ChartKind = 'airport' | 'departure' | 'arrival' | 'approach'

export interface FaaChart {
  kind: ChartKind
  /** Its title: "ILS OR LOC RWY 16R". */
  name: string
  /** A chart of several pages is a file for each. */
  files: string[]
}

export interface ChartAirport {
  ident: string
  role: string
  name: string
  us: boolean
  charts: FaaChart[]
  /** The charts this flight needs, in the order they are used: `chart` is the place in `charts`. A note alone says
   * that there is none. */
  needed: { chart?: number; note?: string }[]
}

/** One plan file (planfile.py), with the plan in it or why it cannot be used. */
export interface PlanFile {
  /** Its name in the list, to load it by. */
  file: string
  /** What the file is called. Not where it is. */
  name: string
  /** When it was saved, as a Unix time. */
  saved: number
  error?: string
  origin?: string
  destination?: string
  route?: string
  /** Where the file has it, or the pilot gave it for this file before. */
  cruise_ft?: number
  sid?: string
  star?: string
  departure_runway?: string
  arrival_runway?: string
  airac?: string
  /** It leaves from where the aircraft is. */
  here?: boolean
}

/** The plans in the sim's `Output/FMS plans`, the newest first. */
export interface PlanFiles {
  type: 'plan_files'
  /** False: the sim has no such folder yet. */
  folder: boolean
  files: PlanFile[]
  /** How many older ones are not listed. */
  more: number
  /** The airport the aircraft is at, when it is at one. */
  at?: string
  /** The file just added from another folder. */
  chosen?: string
}

/** The FAA's charts of the flight's airports (faacharts.py), or why they cannot be shown. */
export interface Charts {
  type: 'charts'
  id?: string
  cycle?: string
  /** False: the cycle in force could not be downloaded, and these are of the one before. */
  current?: boolean
  /** The cycle of the sim's navigation data, when known. */
  sim_cycle?: string
  airports?: ChartAirport[]
  error?: string
}

/** One file of a chart, or why it cannot be shown. */
export interface ChartPage {
  type: 'chart_page'
  file: string
  cycle?: string
  /** The PDF file, in base64. */
  pdf?: string
  error?: string
}

/** "Review my flight" (flightreview.py): what a reader of a flight's journal would stop at. */
export interface FlightReview {
  type: 'flight_review'
  /** The journal that was read; empty when there is no flight to review yet. */
  journal: string
  /** "2026-11-17 10:00". */
  started: string
  origin: string
  destination: string
  minutes: number
  airborne_minutes: number
  /** Calls made by the pilot. */
  calls: number
  /** Seconds from letting go of the key to the controller's first word; null when nothing was answered. */
  response?: { typical: number; slowest: number; calls: number; spoken: boolean } | null
  findings: HealthFinding[]
  /** The flights that can be reviewed, newest first. */
  flights: { journal: string; started: string; origin: string; destination: string }[]
}

/** What became of the OpenRouter key just entered. `works` is null when OpenRouter could not be asked. */
export interface KeyChecked {
  type: 'key_checked'
  saved: boolean
  works: boolean | null
  text: string
}

export type EngineEvent =
  /** `status`: what start-up or the engine is doing, for the engine's log and the journal; the window does not show it. */
  | { type: 'info' | 'error' | 'status'; text: string }
  /** How far the engine has got in starting, 0 to 100, from its real steps (startup.py). It never goes back. */
  /** `download_mb`: what the current step downloads, when it does. */
  | { type: 'loading'; percent: number; download_mb?: number }
  | { type: 'tx'; on: boolean }
  /** The calls clicked and not yet answered, by label. */
  | { type: 'calling'; labels: string[] }
  | { type: 'pilot'; text: string; source: 'voice' | 'typed' | 'clicked' | 'copilot' | 'datalink' }
  | { type: 'coach'; text: string }
  | { type: 'phrase'; said: string; text: string; intent: Record<string, unknown> | null; note: string }
  | { type: 'capture'; active: boolean }
  | ({ type: 'hotkeys' } & Hotkeys)
  | { type: 'hotkey_actions'; actions: HotkeyAction[] }
  | { type: 'log_saved'; path: string }
  /** `fields`: what was read of the call; `by`: whether its words were enough or the model read it. */
  | {
      type: 'understood'
      intent: string
      fields?: Record<string, unknown>
      by?: 'words' | 'model'
      resolved?: 'act' | 'confirm'
    }
  /**
   * `shown`: the message as the aircraft's datalink shows it, when it was written and not spoken. `unread`: the call was
   * not made out, and this asks for it again.
   */
  | { type: 'atc'; station: string; text: string; unprompted: boolean; shown?: string; unread?: boolean }
  | { type: 'silent'; text?: string }
  | { type: 'timings'; listen: number; think: number; voice: number; total: number; source?: string }
  | KeyChecked
  /** The start waits for the X-Plane folder (`wanted`), or has it. */
  | { type: 'xplane_folder'; wanted: boolean }
  | { type: 'atis'; airport: string; mhz: string; text: string }
  /** `real`: a real aircraft doing what was said (partyline.py), not an invented flight. */
  | { type: 'chatter'; station: string; callsign: string; said: string; answered: string; real?: boolean }
  | FlightReview
  /** The anonymous copy of a flight was written: where it is, and where to open an issue to attach it to. */
  | { type: 'flight_shared'; path: string; issue: string }
  | Debrief
  | ({ type: 'chart' } & Chart)
  | MapTile
  | MapLines
  | MapRoute
  | Briefing
  | Charts
  | ChartPage
  | PlanFiles
  | SoundCheckEvent
  | { type: 'report_saved'; path: string; issue: string }

/** The name of one end of a runway, and where it is. */
export type RunwayEnd = [name: string, lat: number, lon: number]

export type EngineMessage = EngineState | EngineEvent

/** The state as the app's own window has it. A paired phone or tablet is not sent the settings. */
export type AppState = EngineState & Required<Pick<EngineState, 'settings'>>

export type FlightRules = 'IFR' | 'VFR'

export type Command =
  | { cmd: 'ptt'; down: boolean }
  | { cmd: 'say'; text: string }
  | { cmd: 'phrase'; text: string }
  /** `label`: the button clicked. The same one clicked again before the answer is not sent on the radio. */
  | { cmd: 'click'; text: string; intent: Record<string, unknown>; label?: string }
  | { cmd: 'set_key'; key: string }
  | { cmd: 'xplane_folder'; path: string }
  | { cmd: 'simbrief'; user: string }
  /** `callsign`: what the controllers call the flight; empty for the aircraft's registration. */
  | { cmd: 'plan'; destination: string; cruise: string; route: string; callsign?: string }
  /** The plans in the sim's folder, and one of them loaded. `cruise`: empty for the file's own. */
  | { cmd: 'plan_files' }
  | { cmd: 'plan_file'; file: string; cruise: string }
  /** Add a file from elsewhere on the computer to the list. */
  | { cmd: 'choose_plan_file'; path: string }
  /** What the controllers call the flight from now on, with a plan or without; empty for the plan's or the aircraft's. */
  | { cmd: 'callsign'; callsign: string }
  /** What the flight is flown as, chosen before any controller has cleared it. */
  | { cmd: 'rules'; rules: FlightRules }
  | { cmd: 'clear_plan' }
  | { cmd: 'tune'; mhz: string; radio?: 'other' }
  | { cmd: 'settings'; changes: Record<string, Record<string, unknown>> }
  | { cmd: 'capture_ptt' }
  /** Map the next key, combination or joystick button to an action, in place of the hotkey `replaces`. */
  | { cmd: 'record_hotkey'; action: string; replaces?: string }
  | { cmd: 'cancel_hotkey' }
  | { cmd: 'remove_hotkey'; on: string }
  | { cmd: 'hotkey_actions' }
  /** The keyboard is in a text field of this window, or no longer: letters typed there are not hotkeys. */
  | { cmd: 'typing'; on: boolean }
  | { cmd: 'clear_joystick' }
  | { cmd: 'explain' }
  | { cmd: 'what_next' }
  | { cmd: 'save_log' }
  | { cmd: 'reset_cost' }
  | { cmd: 'debrief' }
  /** Review a flight: the running one, or an earlier one by its journal's name. */
  | { cmd: 'review_flight'; journal?: string }
  /** Write the anonymous copy of a flight. Nothing is sent anywhere. */
  | { cmd: 'share_flight'; journal?: string }
  | { cmd: 'new_flight' }
  | { cmd: 'chart'; ident: string }
  /** The background of the traffic map, by tile: each [latitude, longitude] of a south-west corner, whole degrees. */
  | { cmd: 'map_tiles'; tiles: [number, number][]; size: number; terrain: boolean; water: boolean }
  /** The borders and the airspace in a box: south, west, north, east. */
  | { cmd: 'map_lines'; box: [number, number, number, number]; borders: boolean; airspace: boolean }
  /** The points of the flight plan, for the map. */
  | { cmd: 'map_route' }
  /** The flight plan's briefing, to read. */
  | { cmd: 'briefing' }
  /** The FAA's charts of the flight's airports, and one file of one of them. */
  | { cmd: 'charts' }
  | { cmd: 'chart_page'; ident: string; file: string }
  /** Lead an aircraft's datalink (CPDLC) to Pro ATC, or let it go. */
  | { cmd: 'lead_aircraft'; aircraft: 'zibo' | 'toliss'; on: boolean }
  | { cmd: 'sound_check' }
  /** The built-in language models: download one and use it, stop the download, delete one. */
  | { cmd: 'builtin'; do: 'use' | 'cancel' | 'remove'; model: string }
  /** 'record' has the microphone recorded, null stops the check. */
  | { cmd: 'sound_check_answer'; heard: SoundCheckAnswer }
  | { cmd: 'report'; hide: boolean }
  /** A new pairing code, good for one device for a few minutes. */
  | { cmd: 'pair_device' }
  /** Every paired device must pair again. */
  | { cmd: 'forget_devices' }

export interface UpdateState {
  state: 'none' | 'checking' | 'downloading' | 'ready' | 'error' | 'available'
  version?: string
  percent?: number
  message?: string
}

/** The notes of one release, as written on GitHub. */
export interface ReleaseNote {
  version: string
  /** The day it came out: 2026-12-29. */
  date: string
  body: string
}

/** What is new: the notes of the versions since `since`, the newest first; null when that is not known. */
export interface WhatsNew {
  version: string
  since: string | null
  notes: ReleaseNote[]
}

export interface Connection {
  port: number
  token: string
}

/** One real ATIS broadcast, written out: its weather in words, its other sentences with the shorthand spelled out. */
export interface RealAtisBroadcast {
  kind: string
  letter: string
  time: string
  special: boolean
  weather: string
  notes: string[]
  /** As broadcast. */
  text: string
  /** Issued more than three hours ago. */
  old: boolean
}

/** An airport's real digital ATIS, and what the controllers take from it. */
export interface RealAtis {
  broadcasts: RealAtisBroadcast[]
  /** Whether the controllers use it: on the sim's real weather only. */
  used: boolean
  landing: { runway: string; approach: string }[]
  departing: string[]
  expected: string | null
  closed: string[]
}
