// Geometry for the airport map and the traffic map, kept apart from the drawing so it can be tested.
// The engine sends metres east and north; on screen, y runs down, so north is negated here and nowhere else.
// The traffic map gets latitudes and longitudes: project() turns them into the same metres east and north.

import type {
  Chart,
  RouteLimit,
  RoutePoint,
  RouteProgress,
  TaxiView,
  TrafficTarget,
  TrafficView
} from '../../shared/protocol'

export interface Box {
  x: number
  y: number
  w: number
  h: number
}

export type XY = [number, number]

export const MIN_SPAN_M = 150
export const MAX_SPAN_M = 30000

/** A point from the engine, as screen coordinates. */
export function screen(point: XY): XY {
  return [point[0], -point[1]]
}

/** The smallest box of the given shape (width / height) that holds every point, with a margin around them. */
export function fitBox(points: XY[], aspect: number, margin = 0.12, least = 300): Box {
  if (points.length === 0) return { x: -500, y: -500 / aspect, w: 1000, h: 1000 / aspect }
  const xs = points.map((point) => point[0])
  const ys = points.map((point) => point[1])
  const cx = (Math.min(...xs) + Math.max(...xs)) / 2
  const cy = (Math.min(...ys) + Math.max(...ys)) / 2
  let w = Math.max((Math.max(...xs) - Math.min(...xs)) * (1 + 2 * margin), least)
  let h = Math.max((Math.max(...ys) - Math.min(...ys)) * (1 + 2 * margin), least)
  if (w / h < aspect) w = h * aspect
  else h = w / aspect
  return { x: cx - w / 2, y: cy - h / 2, w, h }
}

/** What "Fit" shows: the taxi route with the aircraft when there is one, otherwise the whole airport. */
export function fitPoints(chart: Chart, view: TaxiView): XY[] {
  if (view.route) {
    return [view.position, ...view.route.cleared, ...view.route.beyond, view.route.goal.at].map(screen)
  }
  const [west, south, east, north] = chart.bounds
  return [screen([west, south]), screen([east, north])]
}

export function centred(at: XY, span: number, aspect: number): Box {
  return { x: at[0] - span / 2, y: at[1] - span / aspect / 2, w: span, h: span / aspect }
}

/** A view's width in metres, kept between the closest and the furthest a map may be zoomed. */
export function clampSpan(span: number, least = MIN_SPAN_M, most = MAX_SPAN_M): number {
  return Math.min(Math.max(span, least), most)
}

/** Zoom by `factor` (below 1 is closer), keeping the point `about` where it is on screen. */
export function zoomBox(box: Box, factor: number, about: XY, least = MIN_SPAN_M, most = MAX_SPAN_M): Box {
  const w = clampSpan(box.w * factor, least, most)
  const applied = w / box.w
  return {
    x: about[0] - (about[0] - box.x) * applied,
    y: about[1] - (about[1] - box.y) * applied,
    w,
    h: box.h * applied
  }
}

/** A number of a flat list the caller has measured. */
const at = (flat: number[], index: number): number => flat[index] ?? 0

/** An SVG path through points given as x, y, x, y… in engine coordinates; closed for a pavement ring. */
export function ringPath(flat: number[], close: boolean): string {
  let d = ''
  for (let index = 0; index + 1 < flat.length; index += 2) {
    d += `${index === 0 ? 'M' : 'L'}${at(flat, index)} ${-at(flat, index + 1)}`
  }
  return close && d ? `${d}Z` : d
}

/** An SVG path of separate segments given as x1, y1, x2, y2… */
export function segmentsPath(flat: number[]): string {
  let d = ''
  for (let index = 0; index + 3 < flat.length; index += 4) {
    d += `M${at(flat, index)} ${-at(flat, index + 1)}L${at(flat, index + 2)} ${-at(flat, index + 3)}`
  }
  return d
}

export function polyline(points: XY[]): string {
  return points.map((point) => `${point[0]},${-point[1]}`).join(' ')
}

/** Where a runway's number is written: just beyond its end, on the extended centreline. */
export function beyondEnd(end: XY, other: XY, distance: number): XY {
  const dx = end[0] - other[0]
  const dy = end[1] - other[1]
  const length = Math.hypot(dx, dy) || 1
  return [end[0] + (dx / length) * distance, end[1] + (dy / length) * distance]
}

// ---- the traffic map ----

export const M_PER_NM = 1852
export const MIN_TRAFFIC_SPAN_M = 2 * M_PER_NM
export const MAX_TRAFFIC_SPAN_M = 300 * M_PER_NM
/** How far out the extended centreline of a runway in use is drawn. */
export const FINAL_M = 10 * M_PER_NM
/** Closer than this, aircraft on the ground get their labels too. */
export const GROUND_LABEL_SPAN_M = 6 * M_PER_NM

export interface LatLon {
  lat: number
  lon: number
}

const M_PER_DEGREE = 60 * M_PER_NM

/** Metres in a degree of longitude at this latitude; never nothing, so the way back divides safely. */
function degreeEast(lat: number): number {
  return M_PER_DEGREE * Math.max(Math.cos((lat * Math.PI) / 180), 0.01)
}

/** A latitude and longitude as metres east and north of `centre`: flat, which is right enough for a few hundred miles. */
export function project(point: LatLon, centre: LatLon): XY {
  const turn = ((((point.lon - centre.lon + 180) % 360) + 360) % 360) - 180 // the short way round, over the date line too
  return [turn * degreeEast(centre.lat), (point.lat - centre.lat) * M_PER_DEGREE]
}

/** The way back: metres east and north of `centre` as a latitude and longitude. */
export function unproject(point: XY, centre: LatLon): LatLon {
  const lat = Math.min(Math.max(centre.lat + point[1] / M_PER_DEGREE, -89), 89)
  const lon = centre.lon + point[0] / degreeEast(centre.lat)
  return { lat, lon: ((((lon + 180) % 360) + 360) % 360) - 180 }
}

export function inBox(box: Box, at: XY): boolean {
  return at[0] >= box.x && at[0] <= box.x + box.w && at[1] >= box.y && at[1] <= box.y + box.h
}

/** How far from `at` the nearest and the furthest points of the box are: nothing and up when `at` is inside it. */
export function reach(box: Box, at: XY): [number, number] {
  const right = box.x + box.w
  const bottom = box.y + box.h
  const near = Math.hypot(Math.max(box.x - at[0], 0, at[0] - right), Math.max(box.y - at[1], 0, at[1] - bottom))
  const far = Math.hypot(
    Math.max(Math.abs(at[0] - box.x), Math.abs(at[0] - right)),
    Math.max(Math.abs(at[1] - box.y), Math.abs(at[1] - bottom))
  )
  return [near, far]
}

const RING_STEPS_NM = [0.5, 1, 2, 5, 10, 20, 50, 100]

/** Nautical miles between range rings for a view this wide: a round number, two or three rings to each side. */
export function ringStep(spanNm: number): number {
  return RING_STEPS_NM.find((step) => step * 6 >= spanNm) ?? 100
}

/** The rings' radii in nautical miles: every `stepNm` beyond `fromNm` up to `toNm`, the part of them the view shows. */
export function rangeRings(stepNm: number, fromNm: number, toNm: number, most = 12): number[] {
  const rings: number[] = []
  let count = Math.max(Math.floor(fromNm / stepNm) + 1, 1)
  for (; count * stepNm <= toNm && rings.length < most; count++) rings.push(count * stepNm)
  return rings
}

function runwayEnd(name: string): string {
  return name
    .trim()
    .toUpperCase()
    .replace(/^(RUNWAY|RWY)\s*/, '')
    .replace(/^0+(?=\d)/, '')
}

/** "07L" and "7L" are one runway end. */
export function sameRunwayEnd(a: string, b: string): boolean {
  return runwayEnd(a) !== '' && runwayEnd(a) === runwayEnd(b)
}

type RunwayEnds = TrafficView['airports'][number]['runways'][number]

/**
 * The extended centrelines of the runway ends in use, in metres east and north of `centre`: each from its
 * threshold out along the approach, away from the runway's other end. Landing 27 comes in from the east.
 */
export function finalLines(
  runways: RunwayEnds[],
  inUse: string[],
  centre: LatLon,
  length = FINAL_M
): { end: string; from: XY; to: XY }[] {
  const lines: { end: string; from: XY; to: XY }[] = []
  for (const runway of runways) {
    runway.forEach((end, index) => {
      if (!inUse.some((name) => sameRunwayEnd(name, end[0]))) return
      const other = runway[index === 0 ? 1 : 0]
      const from = project({ lat: end[1], lon: end[2] }, centre)
      lines.push({ end: end[0], from, to: beyondEnd(from, project({ lat: other[1], lon: other[2] }, centre), length) })
    })
  }
  return lines
}

/** The longest runway of an airport, in metres. */
export function longestRunway(runways: RunwayEnds[]): number {
  return Math.max(
    0,
    ...runways.map(([a, b]) => {
      const [east, north] = project({ lat: b[1], lon: b[2] }, { lat: a[1], lon: a[2] })
      return Math.hypot(east, north)
    })
  )
}

/** Whether an airport's code is written: always for the one the flight is at, for the small ones only close in. */
export function showsIdent(longestRunwayM: number, spanM: number, current: boolean): boolean {
  if (current || spanM <= 60 * M_PER_NM) return true
  return longestRunwayM >= (spanM <= 150 * M_PER_NM ? 2400 : 3000)
}

/** What an aircraft is called on the map: its callsign, else its type, else its address. */
export function targetName(target: Pick<TrafficTarget, 'callsign' | 'kind' | 'id'>): string {
  return target.callsign.trim() || target.kind.trim() || target.id
}

/** Altitude in hundreds of feet, as on a radar label, with an arrow when climbing or descending. */
export function levelText(target: Pick<TrafficTarget, 'alt' | 'vs' | 'ground'>): string {
  if (target.ground) return 'GND'
  if (target.alt === null) return '---'
  const hundreds = String(Math.max(Math.round(target.alt / 100), 0)).padStart(3, '0')
  return hundreds + (target.vs >= 300 ? '↑' : target.vs <= -300 ? '↓' : '')
}

/** The two lines beside an aircraft: who it is (and what it is to the user), then its level and type. */
export function targetLabel(target: TrafficTarget): [string, string] {
  const name = targetName(target)
  const kind = target.kind.trim()
  return [
    target.role ? `${name} · ${target.role}` : name,
    kind && kind !== name ? `${levelText(target)} ${kind}` : levelText(target)
  ]
}

/** The tooltip: everything known about the aircraft, and why the controllers leave it out when they do. */
export function targetTitle(target: TrafficTarget): string {
  const name = targetName(target)
  const kind = target.kind.trim()
  const facts = [name]
  if (kind && kind !== name) facts.push(kind)
  if (target.ground) facts.push('on the ground')
  else facts.push(target.alt === null ? 'altitude unknown' : `${target.alt.toLocaleString('en-US')} ft`)
  if (target.gs > 0) facts.push(`${Math.round(target.gs)} kt`)
  if (target.nm !== null) facts.push(`${target.nm} nm away`)
  const sentences = [facts.join(' · ')]
  if (target.sim) sentences.push("One of X-Plane's own aircraft")
  if (target.role) sentences.push(`To the controller: ${target.role}`)
  if (target.talking) sentences.push('Just heard on your frequency')
  if (target.ignored) sentences.push(`Left out by the controllers: ${target.ignored}`)
  return sentences.join('. ')
}

/**
 * Which aircraft get a label: every one the controller is fitting the user in with; of the rest in view, the
 * `most` nearest the middle of it, those the controllers leave out last; those on the ground only close in.
 */
export function labelled(
  targets: { id: string; ground: boolean; role: string; ignored: string; talking?: boolean; at: XY }[],
  box: Box,
  most = 40
): Set<string> {
  const middle: XY = [box.x + box.w / 2, box.y + box.h / 2]
  const shown = new Set<string>()
  const rest: { id: string; rank: number }[] = []
  for (const target of targets) {
    if (!inBox(box, target.at)) continue
    if (target.role || target.talking) shown.add(target.id)
    else if (!target.ground || box.w < GROUND_LABEL_SPAN_M) {
      const away = Math.hypot(target.at[0] - middle[0], target.at[1] - middle[1])
      rest.push({ id: target.id, rank: away + (target.ignored ? 1e12 : 0) })
    }
  }
  rest.sort((a, b) => a.rank - b.rank)
  for (const { id } of rest.slice(0, most)) shown.add(id)
  return shown
}

export interface CaptionLine {
  text: string
  tone: 'plain' | 'bad' | 'hold'
}

const HELD: Record<string, string> = {
  departure: 'your departure',
  crossing: 'your runway crossing',
  extend: 'your base turn'
}

/** One thing a controller is holding back for real aircraft ("departure KLAX 07L/25R"), and for how much longer. */
export function waitingText(what: string, seconds: number): string {
  const [purpose = '', ...where] = what.trim().split(/\s+/)
  const held = HELD[purpose]
  const place = (held ? where : [purpose, ...where]).join(' ')
  const left = Math.max(Math.round(seconds), 0)
  return `Holding ${held ? `${held} ` : ''}for real traffic${place ? `, ${place}` : ''}: given anyway in ${left} s`
}

/** "KSLC real traffic: landing 34L 34R, departing 34R (6 aircraft)": what the runway in use is read from. */
export function seenRunwaysText(airport: string, seen: TrafficView['status']['runways'][string]): string {
  const parts = []
  if (seen.landing.length) parts.push(`landing ${seen.landing.join(' ')}`)
  if (seen.departing.length) parts.push(`departing ${seen.departing.join(' ')}`)
  const count = `${seen.aircraft} aircraft${seen.sure ? '' : ', used if the wind allows'}`
  return `${airport} real traffic: ${parts.join(', ')} (${count})`
}

/** What the map says in place of the feed's state while real-world traffic is switched off. */
export const TRAFFIC_OFF =
  'Real-world traffic is off: no real aircraft are shown. To switch it on: Settings, Controllers'

/**
 * The traffic map's caption: where the aircraft come from and how fresh they are, then anything worth a line. With
 * `info` off only what the pilot has to know is left: what is wrong with the feed, and what the controller is
 * holding the flight for.
 */
export function trafficCaption(status: TrafficView['status'], info = true): CaptionLine[] {
  if (!info) return trafficCaption(status).filter((line) => line.tone !== 'plain')
  if (status.off) return [{ text: TRAFFIC_OFF, tone: 'plain' }]
  const first = [status.recorded ? 'Saved feed' : 'Real traffic']
  if (status.age_s === null) {
    if (!status.error) first.push('waiting for the first answer')
  } else {
    // "not in the sim": or the pilot looks for them out of the window.
    first.push(`${status.count} aircraft`, `${Math.max(Math.round(status.age_s), 0)}s ago`, 'not in the sim')
  }
  const lines: CaptionLine[] = [{ text: first.join(' · '), tone: 'plain' }]
  if (status.error) lines.push({ text: `${status.source}: ${status.error}`, tone: 'bad' })
  if (status.requests_left !== null && status.requests_left < 100) {
    lines.push({ text: `${Math.max(status.requests_left, 0)} requests left today`, tone: 'plain' })
  }
  for (const [what, seconds] of Object.entries(status.waiting)) {
    lines.push({ text: waitingText(what, seconds), tone: 'hold' })
  }
  for (const [airport, seen] of Object.entries(status.runways).slice(0, 3)) {
    lines.push({ text: seenRunwaysText(airport, seen), tone: 'plain' })
  }
  return lines
}

// ---- what the traffic map draws under the aircraft ----

export type LayerName = 'route' | 'terrain' | 'water' | 'borders' | 'airspace' | 'cities'
export type Layers = Record<LayerName, boolean>

/** In the order of the switches. Airspace starts off: around a large city its outlines are many. */
export const LAYERS: { name: LayerName; label: string; title: string; on: boolean }[] = [
  {
    name: 'route',
    label: 'Route',
    title: 'Your flight plan, waypoint by waypoint, and how you are following it',
    on: true
  },
  { name: 'terrain', label: 'Terrain', title: 'The ground, from the scenery of your X-Plane', on: true },
  { name: 'water', label: 'Water', title: 'The sea, lakes and wide rivers', on: true },
  { name: 'borders', label: 'Borders', title: 'Countries, states and provinces', on: true },
  { name: 'airspace', label: 'Airspace', title: 'Control zones and class B, C and D airspace', on: false },
  { name: 'cities', label: 'Cities', title: 'The names of cities and towns (Natural Earth)', on: true }
]

/**
 * The switches the map shows: a layer this X-Plane has no files for is not offered, nor the route while there is
 * no flight plan. The cities come with the app.
 */
export function offeredLayers(has: TrafficView['layers']): typeof LAYERS {
  return LAYERS.filter(({ name }) => name === 'cities' || has?.[name] === true)
}

/** The switches as they were left, from what was saved; anything missing or not a switch is as the map starts. */
export function savedLayers(saved: string | null): Layers {
  let kept: Record<string, unknown> = {}
  try {
    const read: unknown = JSON.parse(saved ?? '{}')
    if (read && typeof read === 'object') kept = read as Record<string, unknown>
  } catch {
    // not ours, or cut short: as the map starts
  }
  const layers = {} as Layers
  for (const { name, on } of LAYERS) layers[name] = typeof kept[name] === 'boolean' ? kept[name] : on
  return layers
}

/** South, west, north, east. West is greater than east when the box lies over the date line. */
export type Bounds = [number, number, number, number]

/** The corners of what is in view, as latitudes and longitudes. */
export function viewBounds(box: Box, centre: LatLon): Bounds {
  const northWest = unproject(screen([box.x, box.y]), centre)
  const southEast = unproject(screen([box.x + box.w, box.y + box.h]), centre)
  return [southEast.lat, northWest.lon, northWest.lat, southEast.lon]
}

/** More tiles than this are not asked for: the map is too far out for the ground to say anything. */
export const MOST_MAP_TILES = 80

/** The short way round from one longitude to another, in degrees east. */
function turnEast(from: number, to: number): number {
  return ((((to - from + 180) % 360) + 360) % 360) - 180
}

/**
 * The one-degree tiles a view touches, each by its south-west corner as [latitude, longitude], those nearest
 * the middle first. None when there are more than `most`.
 */
export function tilesIn(bounds: Bounds, most = MOST_MAP_TILES): [number, number][] {
  const [south, west, north] = bounds
  const east = bounds[3] < west ? bounds[3] + 360 : bounds[3]
  const rows = Math.floor(north) - Math.floor(south) + 1
  const columns = Math.floor(east) - Math.floor(west) + 1
  if (rows < 1 || columns < 1 || rows * columns > most) return []
  const found: { tile: [number, number]; away: number }[] = []
  for (let lat = Math.floor(south); lat <= Math.floor(north); lat += 1) {
    if (lat < -90 || lat > 89) continue
    for (let lon = Math.floor(west); lon <= Math.floor(east); lon += 1) {
      const away = Math.hypot(lon + 0.5 - (west + east) / 2, lat + 0.5 - (south + north) / 2)
      found.push({ tile: [lat, ((((lon + 180) % 360) + 360) % 360) - 180], away })
    }
  }
  return found.sort((a, b) => a.away - b.away).map((one) => one.tile)
}

export const TILE_SIZES = [64, 128, 256, 512]

/** Pixels along a side of a tile's picture for a map with `unit` metres to the pixel: what the screen shows, or a little under. */
export function tileSize(unit: number): number {
  const shown = M_PER_DEGREE / unit
  return TILE_SIZES.find((size) => size >= shown * 0.75) ?? 512
}

/** Where a tile's picture goes: its north-west corner on the map, and its width and height in metres. */
export function tilePlace(lat: number, lon: number, centre: LatLon): Box {
  const [x, y] = screen(project({ lat: lat + 1, lon }, centre))
  return { x, y, w: degreeEast(centre.lat), h: M_PER_DEGREE }
}

/**
 * Lines given as latitudes and longitudes are drawn as paths written in degrees east and south of a corner,
 * inside a group this puts on the map: the path is made once, and only the group moves as the map does.
 */
export function degreesTransform(lat: number, lon: number, centre: LatLon): string {
  const [x, y] = screen(project({ lat, lon }, centre))
  return `translate(${x} ${y}) scale(${degreeEast(centre.lat)} ${M_PER_DEGREE})`
}

/** A path through latitudes and longitudes in turn, in degrees east and south of (lat, lon). */
export function degreesPath(points: number[], lat: number, lon: number, close: boolean): string {
  let d = ''
  for (let index = 0; index + 1 < points.length; index += 2) {
    const east = Math.round(turnEast(lon, at(points, index + 1)) * 1e5) / 1e5
    const south = Math.round((lat - at(points, index)) * 1e5) / 1e5
    d += `${index === 0 ? 'M' : 'L'}${east} ${south}`
  }
  return close && d ? `${d}Z` : d
}

/** The water of one tile as one path, in degrees east and south of the tile's south-west corner. */
export function waterPath(shapes: number[][][] | 'sea', lat: number, lon: number): string {
  if (shapes === 'sea') return 'M0 0H1V-1H0Z'
  let d = ''
  for (const rings of shapes) for (const ring of rings) d += degreesPath(ring, lat, lon, true)
  return d
}

/** Lines are not asked for a box wider than this many degrees: so near a pole there is nothing to outline. */
export const WIDEST_LINES = 60

/**
 * The box asked for when lines are wanted for a view: the view and at least a quarter of it more on every
 * side, with its edges on a grid, so that the same box is asked for until the map has moved a good way.
 * Null at the date line and for a box too wide.
 */
export function linesBox(bounds: Bounds): Bounds | null {
  const [south, west, north, east] = bounds
  if (east <= west || north <= south) return null
  const step = (size: number): number => 2 ** Math.ceil(Math.log2(size / 4))
  const tall = step(north - south)
  const wide = step(east - west)
  const box: Bounds = [
    Math.max((Math.floor(south / tall) - 1) * tall, -90),
    (Math.floor(west / wide) - 1) * wide,
    Math.min((Math.floor(north / tall) + 2) * tall, 90),
    (Math.floor(east / wide) + 2) * wide
  ]
  return box[1] < -180 || box[3] > 180 || box[3] - box[1] > WIDEST_LINES ? null : box
}

/**
 * Whether lines sent for `have` still serve a view: it lies inside, and is not so small a part of it that the
 * lines, thinned for the larger box, would show their corners.
 */
export function linesServe(have: number[] | undefined, bounds: Bounds): boolean {
  if (!have || have.length !== 4) return false
  const [south = 0, west = 0, north = 0, east = 0] = have
  const inside = south <= bounds[0] && west <= bounds[1] && north >= bounds[2] && east >= bounds[3]
  return inside && north - south <= 5 * (bounds[2] - bounds[0])
}

export interface Place {
  name: string
  lat: number
  lon: number
  /** People, in thousands. */
  people: number
}

/** The list of places as it is shipped: name, latitude, longitude and people in thousands, with tabs between. */
export function parsePlaces(text: string): Place[] {
  const places: Place[] = []
  for (const line of text.split('\n')) {
    const [name, lat, lon, people] = line.split('\t')
    if (name && lat && lon && Number.isFinite(Number(lat)) && Number.isFinite(Number(lon))) {
      places.push({ name, lat: Number(lat), lon: Number(lon), people: Number(people) || 0 })
    }
  }
  return places
}

/**
 * The places named on the map: of those in view, the largest, as many as `most`, leaving out one whose name
 * would be written over one already chosen. `places` has the largest first. `unit`: metres in a pixel. A name
 * is written to the right of its dot.
 */
export function placesShown(
  places: Place[],
  bounds: Bounds,
  centre: LatLon,
  unit: number,
  most = 14
): (Place & { at: XY })[] {
  const [south, west, north, east] = bounds
  const wide = (name: string): number => (name.length * 6.5 + 14) * unit
  const shown: (Place & { at: XY })[] = []
  for (const place of places) {
    if (shown.length >= most) break
    if (place.lat < south || place.lat > north) continue
    if (west <= east ? place.lon < west || place.lon > east : place.lon < west && place.lon > east) continue
    const at = screen(project(place, centre))
    const crowded = shown.some(
      (other) =>
        Math.abs(other.at[1] - at[1]) < 14 * unit &&
        other.at[0] - 6 * unit < at[0] + wide(place.name) &&
        at[0] - 6 * unit < other.at[0] + wide(other.name)
    )
    if (!crowded) shown.push({ ...place, at })
  }
  return shown
}

// ---- the flight plan on the traffic map ----

/**
 * The points to ask the engine for: the id of the route the engine says is flown, when the points here are not
 * that route's; nothing when they are, or when there is no route. The engine sends the points only when asked.
 */
export function routeWanted(following: RouteProgress | null | undefined, have: { id: string } | null): string {
  return following && following.id && have?.id !== following.id ? following.id : ''
}

/** A leg longer than this is drawn bent, as it is flown: the shortest way, which is no straight line on this map. */
const STRAIGHT_NM = 60

/** The places along the shortest way between two others, about every `STRAIGHT_NM`: not the two themselves. */
export function between(from: LatLon, to: LatLon): LatLon[] {
  const vector = ({ lat, lon }: LatLon): [number, number, number] => {
    const [a, b] = [(lat * Math.PI) / 180, (lon * Math.PI) / 180]
    return [Math.cos(a) * Math.cos(b), Math.cos(a) * Math.sin(b), Math.sin(a)]
  }
  const [a, b] = [vector(from), vector(to)]
  const angle = Math.acos(Math.min(Math.max(a[0] * b[0] + a[1] * b[1] + a[2] * b[2], -1), 1))
  const parts = Math.ceil((angle * 180 * 60) / Math.PI / STRAIGHT_NM)
  const found: LatLon[] = []
  for (let part = 1; part < parts; part += 1) {
    const [p, q] = [Math.sin((1 - part / parts) * angle), Math.sin((part / parts) * angle)]
    const [x, y, z] = [p * a[0] + q * b[0], p * a[1] + q * b[1], p * a[2] + q * b[2]]
    found.push({ lat: (Math.atan2(z, Math.hypot(x, y)) * 180) / Math.PI, lon: (Math.atan2(y, x) * 180) / Math.PI })
  }
  return found
}

/**
 * The route as two lines on the map, in screen coordinates: the legs behind the aircraft, and the ones ahead,
 * from the start of the leg being flown. `next`: which point is being flown to; null draws all of it as ahead.
 */
export function routeLines(points: RoutePoint[], next: number | null, centre: LatLon): { flown: XY[]; ahead: XY[] } {
  const places = points.map(([, lat, lon]) => ({ lat, lon }))
  const line = (part: LatLon[]): XY[] =>
    part
      .flatMap((place, index) => {
        const before = part[index - 1]
        return before ? [...between(before, place), place] : [place]
      })
      .map((place) => screen(project(place, centre)))
  const from = Math.min(Math.max((next ?? 0) - 1, 0), Math.max(points.length - 1, 0))
  return { flown: from > 0 ? line(places.slice(0, from + 1)) : [], ahead: line(places.slice(from)) }
}

/** An SVG polyline through points already in screen coordinates. */
export function screenLine(points: XY[]): string {
  return points.map(([x, y]) => `${Math.round(x)},${Math.round(y)}`).join(' ')
}

export interface RouteMark {
  /** Its place among the route's points. */
  index: number
  name: string
  kind: RoutePoint[3]
  at: XY
  /** Behind the aircraft, the one being flown to, or further on. */
  when: 'flown' | 'next' | 'ahead'
  /** Whether its name is written. */
  named: boolean
  /** What is published there, as it is written; empty for nothing. */
  limit: string
  /** Whether that is written under the name. */
  limited: boolean
}

/** An altitude as a chart prints it: in feet, or a flight level from 18,000 ft, where they begin in the United States. */
const level = (feet: number): string => (feet >= 18000 ? `FL${Math.round(feet / 100)}` : feet.toLocaleString('en-US'))

/** What is published at a waypoint, in words short enough for the map: "6,700 or above", "FL240 to FL200 · 280 kt". */
export function limitText(limit: RouteLimit | undefined): string {
  if (!limit) return ''
  const { above, below, kt } = limit
  const altitude =
    above && below
      ? above === below
        ? `at ${level(above)}`
        : `${level(above)} to ${level(below)}`
      : above
        ? `${level(above)} or above`
        : below
          ? `${level(below)} or below`
          : ''
  return [altitude, kt ? `${kt} kt` : ''].filter(Boolean).join(' · ')
}

/**
 * The waypoints in view, each with whether its name is written. Zoomed out, names would lie on top of each
 * other: the waypoint being flown to is named first, then the ones ahead in the order they come, then the ones
 * behind, the latest first; a name that would be written over one already chosen is left out, and no more than
 * `most` are written. `written`: names the map already writes there (an airport's code). `unit`: metres in a pixel.
 */
export function routeMarks(
  points: RoutePoint[],
  next: number | null,
  box: Box,
  centre: LatLon,
  unit: number,
  written: ReadonlySet<string> = new Set(),
  most = 40
): RouteMark[] {
  const marks: RouteMark[] = []
  points.forEach(([name, lat, lon, kind, published], index) => {
    const at = screen(project({ lat, lon }, centre))
    if (!inBox(box, at)) return
    const when = next === null || index > next ? 'ahead' : index === next ? 'next' : 'flown'
    marks.push({ index, name, kind, at, when, named: false, limit: limitText(published), limited: false })
  })
  const rank = (mark: RouteMark): number =>
    mark.when === 'next' ? -1 : mark.when === 'ahead' ? mark.index : 2 * points.length - mark.index
  const wide = (name: string): number => (name.length * 6.5 + 12) * unit
  const chosen: RouteMark[] = []
  for (const mark of [...marks].sort((a, b) => rank(a) - rank(b))) {
    if (chosen.length >= most) break
    if (!mark.name || written.has(mark.name)) continue
    const crowded = chosen.some(
      (other) =>
        Math.abs(other.at[1] - mark.at[1]) < 12 * unit &&
        other.at[0] - 4 * unit < mark.at[0] + wide(mark.name) &&
        mark.at[0] - 4 * unit < other.at[0] + wide(other.name)
    )
    if (crowded) continue
    mark.named = true
    chosen.push(mark)
  }
  // What is published at a waypoint goes under its name, where it covers no name and nothing written before it. Behind
  // the aircraft it no longer matters.
  const covers = (one: RouteMark, other: RouteMark, below: number, high: number, long: string): boolean =>
    Math.abs(one.at[1] + 7 * unit - (other.at[1] + below * unit)) < high * unit &&
    other.at[0] - 4 * unit < one.at[0] + wide(one.limit) &&
    one.at[0] - 4 * unit < other.at[0] + wide(long)
  for (const mark of chosen) {
    if (!mark.limit || mark.when === 'flown') continue
    const crowded = chosen.some(
      (other) =>
        other !== mark &&
        (covers(mark, other, -4, 11, other.name) || (other.limited && covers(mark, other, 7, 11, other.limit)))
    )
    mark.limited = !crowded
  }
  return marks
}

/**
 * Whether a name may be written at a place without covering the name of a waypoint. `from` and `to`: the corners of
 * the name, in pixels right of and below the place; `unit`: metres in a pixel. The route is what the pilot is
 * following, so the names of cities and of airports off it give way.
 */
export function clearOfRoute(marks: RouteMark[], at: XY, from: XY, to: XY, unit: number): boolean {
  return !marks.some((mark) => {
    if (!mark.named) return false
    const right = (mark.at[0] - at[0]) / unit
    const below = (mark.at[1] - at[1]) / unit
    // A waypoint's mark and its name: from just left of it to the end of the name, the name above the line.
    const long = Math.max(mark.name.length, mark.limited ? mark.limit.length : 0)
    return (
      from[0] < right + 9 + long * 6.5 &&
      to[0] > right - 5 &&
      from[1] < below + (mark.limited ? 11 : 4) &&
      to[1] > below - 14
    )
  })
}

/** What a waypoint says when it is pointed at: its name, whether it is the next one, and what is published there. */
export function waypointTitle(mark: RouteMark): string {
  const name = mark.when === 'next' ? `${mark.name}: your next waypoint` : mark.name
  return mark.limit ? `${name}, published: ${mark.limit}` : name
}

/** A distance as the readout writes it: "3.8 nm" close in, "136 nm" further out. */
function miles(nm: number): string {
  return `${nm < 20 ? nm.toFixed(1) : Math.round(nm)} nm`
}

/**
 * How the flight is following its plan, in a line or two: the waypoint being flown to and how far it is, then
 * how far to which side of the track the aircraft is, or why that is not said. `limit`: what is published there.
 */
export function routeReadout(route: RouteProgress, limit = ''): string[] {
  const lines: string[] = []
  if (route.next !== null && route.to_next_nm !== null) {
    lines.push(`Next ${route.to || 'waypoint'} · ${miles(route.to_next_nm)}`)
    if (limit) lines.push(limit)
  }
  if (route.note === 'direct') lines.push(`Direct to ${route.to || 'it'}`)
  else if (route.note === 'vectors') lines.push('On a heading from the controller')
  else if (route.note === 'deviating') lines.push('Off the route around weather')
  else if (route.off_nm !== null) {
    lines.push(route.side ? `${route.off_nm.toFixed(1)} nm ${route.side} of track` : 'On track')
  }
  return lines
}
