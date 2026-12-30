import { type PointerEvent, type WheelEvent, useEffect, useRef, useState } from 'react'
import type { Command, MapLines, MapRoute, TrafficTarget, TrafficView } from '../../shared/protocol'
import {
  type LatLon,
  type LayerName,
  type Layers,
  type Place,
  type XY,
  M_PER_NM,
  MAX_TRAFFIC_SPAN_M,
  MIN_TRAFFIC_SPAN_M,
  centred,
  clampSpan,
  clearOfRoute,
  degreesPath,
  degreesTransform,
  finalLines,
  inBox,
  labelled,
  limitText,
  linesBox,
  linesServe,
  longestRunway,
  offeredLayers,
  parsePlaces,
  placesShown,
  project,
  rangeRings,
  reach,
  ringStep,
  routeLines,
  routeMarks,
  routeReadout,
  routeWanted,
  savedLayers,
  screen,
  screenLine,
  showsIdent,
  targetLabel,
  waypointTitle,
  targetTitle,
  tilePlace,
  tileSize,
  tilesIn,
  trafficCaption,
  unproject,
  viewBounds,
  waterPath,
  zoomBox
} from './map'
import { PLACES } from './places'
import type { KeptTile } from './store'

type Mode = 'follow' | 'free'

/** An aircraft's mark, in pixels, pointing up: turned to its heading where it is drawn. */
const CHEVRON = '0,-6.5 4.5,5 0,2 -4.5,5'

/** What an aircraft is drawn as: real or the sim's own, then whether the controller acts on it or leaves it out. */
function tone(target: Pick<TrafficTarget, 'sim' | 'role' | 'ignored'>): string {
  const kind = target.sim ? 'tmap-sim' : 'tmap-real'
  return target.role ? `${kind} tmap-acting` : target.ignored ? `${kind} tmap-ignored` : kind
}

/** Drawn last, so on top: the aircraft the controller acts on; first, underneath: the ones left out. */
function layer(target: TrafficTarget): number {
  return target.role ? 2 : target.ignored ? 0 : 1
}

const LAYERS_KEY = 'proatc-map-layers'
const INFO_KEY = 'proatc-map-info'
/** The map waits this long after it has moved before it asks for what is now in view. */
const ASK_AFTER_MS = 300
/** What was asked for and has not come is asked for again after this long: the engine may have been restarted. */
const ASK_AGAIN_MS = 15000

type TilesCommand = Extract<Command, { cmd: 'map_tiles' }>
type LinesCommand = Extract<Command, { cmd: 'map_lines' }>
type RouteCommand = Extract<Command, { cmd: 'map_route' }>

function layersAsLeft(): Layers {
  try {
    return savedLayers(localStorage.getItem(LAYERS_KEY))
  } catch {
    return savedLayers(null)
  }
}

function infoAsLeft(): boolean {
  try {
    return localStorage.getItem(INFO_KEY) !== 'off'
  } catch {
    return true
  }
}

let places: Place[] | null = null

/** The places that can be named, read from the list the first time a map wants them. */
function allPlaces(): Place[] {
  places ??= parsePlaces(PLACES)
  return places
}

// The water of a tile and a border are thousands of points: each is written out as a path once, and kept for as
// long as the tile or the line is.
const paths = new WeakMap<object, string>()

function pathOf(of: object, make: () => string): string {
  let d = paths.get(of)
  if (d === undefined) {
    d = make()
    paths.set(of, d)
  }
  return d
}

/** "Leeds CTR, class D, surface to 8500 ft": what pointing at an outline says. */
function airspaceTitle(space: NonNullable<MapLines['airspace']>[number]): string {
  const floor = space.floor_ft > 0 ? `${space.floor_ft} ft` : 'surface'
  const ceiling = space.ceiling_ft === null ? 'no upper limit' : `${space.ceiling_ft} ft`
  const kind = space.kind === 'CTR' ? 'control zone' : `class ${space.kind}`
  return `${space.name}, ${kind}, ${floor} to ${ceiling}`
}

const NO_TILES: Record<string, KeptTile> = {}

/** One of the legend's marks: an aircraft as the map draws it. */
function Swatch({ look }: { look: string }) {
  return (
    <svg className={`tmap-swatch ${look}`} viewBox="-9 -9 18 18" aria-hidden="true">
      {look.includes('tmap-acting') && <circle className="tmap-halo" r={8} />}
      <polygon className="tmap-mark" points={CHEVRON} />
    </svg>
  )
}

/**
 * The aircraft around the user's, from above, north up: real ones from the feed and the sim's own, with the
 * airports nearby and the finals of the runways in use. Under them, each with a switch: the flight plan, the
 * ground, the water, borders and airspace from X-Plane's own files, and the names of cities. With real-world
 * traffic off it is the same map without the real aircraft, and says so.
 */
export function TrafficMap({
  view,
  airport = '',
  runways = [],
  onAirport,
  tiles = NO_TILES,
  lines = null,
  route = null,
  onAsk
}: {
  view: TrafficView
  /** The airport the flight is at or talking to: its runways in use get their finals drawn. */
  airport?: string
  /** The runway ends in use there, and the one assigned. */
  runways?: string[]
  /** When the airport map can be shown instead: switches to it. */
  onAirport?: () => void
  /** The ground and the water the engine has sent, by tile ("53,-2"). */
  tiles?: Record<string, KeptTile>
  /** The borders and the airspace the engine sent last. */
  lines?: MapLines | null
  /** The points of the flight plan the engine sent last. */
  route?: MapRoute | null
  /** Asks the engine for tiles, lines and the route's points. Without it the map draws only what it was given. */
  onAsk?: (command: TilesCommand | LinesCommand | RouteCommand) => void
}) {
  const frame = useRef<HTMLDivElement | null>(null)
  const [size, setSize] = useState({ w: 800, h: 320 })
  const [mode, setMode] = useState<Mode>('follow')
  const [span, setSpan] = useState(() =>
    clampSpan(2 * Math.min(view.status.radius_nm, 25) * M_PER_NM, MIN_TRAFFIC_SPAN_M, MAX_TRAFFIC_SPAN_M)
  )
  const [free, setFree] = useState<LatLon | null>(null)
  const drag = useRef<{ x: number; y: number; centre: LatLon } | null>(null)
  const [layers, setLayers] = useState<Layers>(layersAsLeft)
  const [choosing, setChoosing] = useState(false)
  const [info, setInfo] = useState(infoAsLeft)
  const [beat, setBeat] = useState(0)
  const asked = useRef<{ keys: Set<string>; at: number }>({ keys: new Set(), at: 0 })
  const due = useRef<number | null>(null)

  useEffect(() => {
    const element = frame.current
    if (!element) return
    const measure = (): void => setSize({ w: Math.max(element.clientWidth, 50), h: Math.max(element.clientHeight, 50) })
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(element)
    return () => observer.disconnect()
  }, [])

  // Everything is drawn in metres east and north of the middle of the view, so the box never moves: the middle does.
  const centre: LatLon = mode === 'free' && free ? free : view.own
  const box = centred([0, 0], span, size.w / size.h)
  const unit = box.w / size.w // metres in one pixel
  const at = (lat: number, lon: number): XY => screen(project({ lat, lon }, centre))
  /** Text and marks are written in pixels, inside a group put at their place and scaled back to pixels. */
  const pixels = (point: XY): string => `translate(${point[0]} ${point[1]}) scale(${unit})`

  const zoom = (factor: number, about?: XY): void => {
    if (mode === 'follow' || !about) {
      setSpan((current) => clampSpan(current * factor, MIN_TRAFFIC_SPAN_M, MAX_TRAFFIC_SPAN_M))
      return
    }
    const next = zoomBox(box, factor, about, MIN_TRAFFIC_SPAN_M, MAX_TRAFFIC_SPAN_M)
    setSpan(next.w)
    setFree(unproject(screen([next.x + next.w / 2, next.y + next.h / 2]), centre))
  }
  const wheel = (event: WheelEvent<SVGSVGElement>): void => {
    const rect = event.currentTarget.getBoundingClientRect()
    const about: XY = [box.x + (event.clientX - rect.left) * unit, box.y + (event.clientY - rect.top) * unit]
    zoom(event.deltaY > 0 ? 1.25 : 0.8, about) // while following, the aircraft stays in the middle
  }
  const down = (event: PointerEvent<SVGSVGElement>): void => {
    event.currentTarget.setPointerCapture(event.pointerId)
    drag.current = { x: event.clientX, y: event.clientY, centre }
  }
  const move = (event: PointerEvent<SVGSVGElement>): void => {
    const start = drag.current
    if (!start) return
    const dx = event.clientX - start.x
    const dy = event.clientY - start.y
    if (mode !== 'free' && Math.hypot(dx, dy) < 4) return // a click is not a drag
    // Dragging the map right shows what is further west; dragging it down, what is further north.
    setFree(unproject([-dx * unit, dy * unit], start.centre))
    setMode('free')
  }
  const up = (): void => {
    drag.current = null
  }

  const own = at(view.own.lat, view.own.lon)
  const [near, far] = reach(box, own)
  const rings = rangeRings(ringStep(span / M_PER_NM), near / M_PER_NM, far / M_PER_NM)

  // ---- what is under the aircraft ----
  const has = view.layers ?? {}
  const offered = offeredLayers(has)
  const on = (name: LayerName): boolean => layers[name] && (name === 'cities' || has[name] === true)
  const flip = (name: LayerName): void => {
    const next = { ...layers, [name]: !layers[name] }
    setLayers(next)
    try {
      localStorage.setItem(LAYERS_KEY, JSON.stringify(next))
    } catch {
      // Without storage the choice lasts until the window closes.
    }
  }
  const flipInfo = (): void => {
    setInfo(!info)
    try {
      localStorage.setItem(INFO_KEY, info ? 'off' : 'on')
    } catch {
      // Without storage the choice lasts until the window closes.
    }
  }
  const [ground, water, borders, airspace] = [on('terrain'), on('water'), on('borders'), on('airspace')]
  const bounds = viewBounds(box, centre)
  const inView = ground || water ? tilesIn(bounds) : []
  const detail = tileSize(unit)
  // The tiles in view that are not here yet, or were made for a map further out than this one.
  const missing = inView.filter(([lat, lon]) => {
    const kept = tiles[`${lat},${lon}`]
    return (
      (ground && !(kept?.ground && kept.ground.size >= detail)) ||
      (water && !(kept?.water && kept.water.size >= detail))
    )
  })
  const tilesAsk =
    onAsk && missing.length > 0
      ? JSON.stringify({
          cmd: 'map_tiles',
          tiles: missing,
          size: detail,
          terrain: ground,
          water
        } satisfies TilesCommand)
      : ''
  const served =
    linesServe(lines?.box, bounds) && (!borders || Boolean(lines?.borders)) && (!airspace || Boolean(lines?.airspace))
  const around = (borders || airspace) && !served ? linesBox(bounds) : null
  const linesAsk =
    onAsk && around ? JSON.stringify({ cmd: 'map_lines', box: around, borders, airspace } satisfies LinesCommand) : ''

  // Tiles come one at a time, and each one that comes changes what is missing: what is already on its way is not
  // asked for again, and a map being dragged asks a few times a second, not on every move.
  useEffect(() => {
    if (!onAsk || !tilesAsk) {
      due.current = null
      return
    }
    const command = JSON.parse(tilesAsk) as TilesCommand
    const made = `@${command.size}${command.terrain ? 'g' : ''}${command.water ? 'w' : ''}`
    const keys = command.tiles.map(([lat, lon]) => `${lat},${lon}${made}`)
    const now = Date.now()
    if (now - asked.current.at < ASK_AGAIN_MS && keys.every((key) => asked.current.keys.has(key))) {
      due.current = null
      return
    }
    due.current ??= now + ASK_AFTER_MS
    const timer = setTimeout(
      () => {
        due.current = null
        asked.current = { keys: new Set(keys), at: Date.now() }
        onAsk(command)
      },
      Math.max(due.current - now, 0)
    )
    return () => clearTimeout(timer)
  }, [tilesAsk, beat, onAsk])

  // The lines come in one answer, for a box on a grid: the same question until the map has moved a good way.
  useEffect(() => {
    if (!onAsk || !linesAsk) return
    const timer = setTimeout(() => onAsk(JSON.parse(linesAsk) as LinesCommand), ASK_AFTER_MS)
    return () => clearTimeout(timer)
  }, [linesAsk, beat, onAsk])

  // The flight plan: its points are asked for once, and again when the engine says they have changed (a new plan,
  // the departure as cleared, an approach). Until the new ones are here nothing of it is drawn.
  const following = on('route') ? (view.route ?? null) : null
  const routeAsk = onAsk ? routeWanted(following, route) : ''
  useEffect(() => {
    if (!onAsk || !routeAsk) return
    const timer = setTimeout(() => onAsk({ cmd: 'map_route' }), ASK_AFTER_MS)
    return () => clearTimeout(timer)
  }, [routeAsk, beat, onAsk])
  const waypoints = following && route?.id === following.id ? route.points : null

  const waiting = Boolean(tilesAsk || linesAsk || routeAsk)
  useEffect(() => {
    if (!waiting) return
    const timer = setInterval(() => setBeat((count) => count + 1), ASK_AGAIN_MS)
    return () => clearInterval(timer)
  }, [waiting])

  const shown = inView.map(([lat, lon]) => tiles[`${lat},${lon}`]).filter((tile): tile is KeptTile => Boolean(tile))
  const corner = lines ? { lat: lines.box[0], lon: lines.box[1] } : null

  const targets = view.targets
    .map((target) => ({ ...target, at: at(target.lat, target.lon) }))
    .sort((a, b) => layer(a) - layer(b))
  const named = labelled(targets, box)
  const here = view.airports.find((one) => one.ident === airport)
  const finals = here ? finalLines(here.runways, runways, centre) : []
  // An airport of the flight plan has its code written with the airport, however small it is or far out the map.
  const planned = new Set((waypoints ?? []).filter((point) => point[3] === 'airport').map((point) => point[0]))
  const drawnAirports = new Set(view.airports.map((one) => one.ident))
  const path = waypoints ? routeLines(waypoints, following?.next ?? null, centre) : null
  const marks = waypoints ? routeMarks(waypoints, following?.next ?? null, box, centre, unit, drawnAirports) : []
  const cities = (on('cities') ? placesShown(allPlaces(), bounds, centre, unit) : []).filter((place) =>
    clearOfRoute(marks, place.at, [-3, -7], [5 + place.name.length * 6.5, 7], unit)
  )
  const readout = following ? routeReadout(following, limitText(waypoints?.[following.next ?? -1]?.[4])) : []
  const caption = trafficCaption(view.status, info)
  const off = view.status.off === true

  return (
    <div className="map tmap" ref={frame}>
      <svg
        viewBox={`${box.x} ${box.y} ${box.w} ${box.h}`}
        preserveAspectRatio="xMidYMid meet"
        onWheel={wheel}
        onPointerDown={down}
        onPointerMove={move}
        onPointerUp={up}
        onPointerCancel={up}
      >
        {ground &&
          shown.map((tile) => {
            if (!tile.ground?.image) return null
            const place = tilePlace(tile.lat, tile.lon, centre)
            // Half a pixel over its neighbours, so that no line of the panel shows between two tiles.
            return (
              <image
                key={`${tile.lat},${tile.lon}`}
                className="tmap-ground"
                href={tile.ground.image}
                x={place.x - unit / 2}
                y={place.y - unit / 2}
                width={place.w + unit}
                height={place.h + unit}
                preserveAspectRatio="none"
              />
            )
          })}
        {water &&
          shown.map((tile) => {
            const here = tile.water
            if (!here) return null
            return (
              <g key={`${tile.lat},${tile.lon}`} transform={degreesTransform(tile.lat, tile.lon, centre)}>
                <path className="tmap-water" d={pathOf(here, () => waterPath(here.shapes, tile.lat, tile.lon))} />
              </g>
            )
          })}
        {corner && borders && lines?.borders && (
          <g transform={degreesTransform(corner.lat, corner.lon, centre)}>
            {lines.borders.map((border, index) => (
              <path
                key={index}
                className="tmap-border"
                d={pathOf(border, () => degreesPath(border.points, corner.lat, corner.lon, false))}
              />
            ))}
          </g>
        )}
        {corner && airspace && lines?.airspace && (
          <g transform={degreesTransform(corner.lat, corner.lon, centre)}>
            {lines.airspace.map((space, index) => (
              <path
                key={index}
                className={`tmap-airspace tmap-airspace-${space.kind.toLowerCase()}`}
                d={pathOf(space, () => degreesPath(space.points, corner.lat, corner.lon, true))}
              >
                <title>{airspaceTitle(space)}</title>
              </path>
            ))}
          </g>
        )}

        {rings.map((nm) => {
          const radius = nm * M_PER_NM
          // The distance is written where the ring is in view: at its top if that is, else to a side or below.
          const spots: XY[] = [
            [own[0], own[1] - radius],
            [own[0] + radius, own[1]],
            [own[0], own[1] + radius],
            [own[0] - radius, own[1]]
          ]
          const spot = spots.find((point) => inBox(box, point))
          return (
            <g key={nm}>
              <circle className="tmap-ring" cx={own[0]} cy={own[1]} r={radius} />
              {spot && (
                <text className="map-label tmap-ring-name" y={-3} transform={pixels(spot)}>
                  {nm} nm
                </text>
              )}
            </g>
          )
        })}

        {finals.map((final) => {
          const from = screen(final.from)
          const to = screen(final.to)
          return (
            <g key={final.end}>
              <line
                className="tmap-final"
                x1={from[0]}
                y1={from[1]}
                x2={to[0]}
                y2={to[1]}
                strokeWidth={1.2 * unit}
                strokeDasharray={`${7 * unit} ${5 * unit}`}
              />
              <text className="map-label tmap-final-name" y={4} transform={pixels(to)}>
                {final.end}
              </text>
            </g>
          )
        })}

        {path && (
          <g className="tmap-route">
            {path.flown.length > 1 && <polyline className="tmap-route-flown" points={screenLine(path.flown)} />}
            {path.ahead.length > 1 && <polyline className="tmap-route-ahead" points={screenLine(path.ahead)} />}
          </g>
        )}

        {view.airports.map((one) => {
          const current = one.ident === airport
          const ours = current || planned.has(one.ident)
          const place = at(one.lat, one.lon)
          const half = one.ident.length * 3
          const room = ours || clearOfRoute(marks, place, [-half, 8], [half, 19], unit)
          return (
            <g key={one.ident} className={current ? 'tmap-airport tmap-here' : 'tmap-airport'}>
              <title>{`${one.ident} ${one.name}`}</title>
              {one.runways.map(([a, b]) => {
                const from = at(a[1], a[2])
                const to = at(b[1], b[2])
                return (
                  <line
                    key={`${a[0]}/${b[0]}`}
                    className="tmap-runway"
                    x1={from[0]}
                    y1={from[1]}
                    x2={to[0]}
                    y2={to[1]}
                  />
                )
              })}
              {room && showsIdent(longestRunway(one.runways), span, ours) && (
                <text className="map-label tmap-ident" y={17} transform={pixels(place)}>
                  {one.ident}
                </text>
              )}
            </g>
          )
        })}

        {cities.map((place) => (
          <g key={`${place.name} ${place.lat} ${place.lon}`} className="tmap-city" transform={pixels(place.at)}>
            <circle r={1.6} />
            <text className="map-label" x={5} y={3.5}>
              {place.name}
            </text>
          </g>
        ))}

        {marks.map((mark) => (
          <g key={mark.index} className={`tmap-waypoint tmap-waypoint-${mark.when}`} transform={pixels(mark.at)}>
            <title>{waypointTitle(mark)}</title>
            <circle className="tmap-hit" r={7} />
            {mark.kind === 'airport' || mark.kind === 'runway' || mark.kind === 'start' ? (
              <circle className="tmap-waypoint-mark" r={mark.when === 'next' ? 4 : 2.5} />
            ) : (
              <polygon
                className="tmap-waypoint-mark"
                points={mark.when === 'next' ? '0,-6 5.2,3.6 -5.2,3.6' : '0,-4 3.5,2.4 -3.5,2.4'}
              />
            )}
            {mark.named && (
              <text className="tmap-text tmap-waypoint-name" x={7} y={-4}>
                {mark.name}
              </text>
            )}
            {mark.limited && (
              <text className="tmap-text tmap-waypoint-limit" x={7} y={7}>
                {mark.limit}
              </text>
            )}
          </g>
        ))}

        {targets.map((target) => {
          const [name, level] = targetLabel(target)
          // A minute of flight ahead of an aircraft in the air, in pixels: where it is going, and how fast. Zoomed in,
          // a jet's minute is longer than the map: the line stops at 60 pixels.
          const minute = !target.ground && target.hdg !== null ? ((target.gs / 60) * M_PER_NM) / unit : 0
          const ahead = Math.min(minute, 60)
          const turn = ((target.hdg ?? 0) * Math.PI) / 180
          return (
            <g key={target.id} className={`tmap-target ${tone(target)}`} transform={pixels(target.at)}>
              <title>{targetTitle(target)}</title>
              <circle className="tmap-hit" r={10} />
              {target.role && <circle className="tmap-halo" r={11} />}
              {target.talking && !target.role && <circle className="tmap-talking" r={11} />}
              {ahead > 8 && (
                <line className="tmap-vector" x1={0} y1={0} x2={Math.sin(turn) * ahead} y2={-Math.cos(turn) * ahead} />
              )}
              {target.hdg === null ? (
                <circle className="tmap-mark" r={3} />
              ) : (
                <polygon
                  className="tmap-mark"
                  points={CHEVRON}
                  transform={`rotate(${target.hdg})${target.ground ? ' scale(0.8)' : ''}`}
                />
              )}
              {named.has(target.id) && (
                <>
                  <text className="tmap-text tmap-name" x={target.role ? 15 : 10} y={-2}>
                    {name}
                  </text>
                  <text className="tmap-text tmap-level" x={target.role ? 15 : 10} y={9}>
                    {level}
                  </text>
                </>
              )}
            </g>
          )
        })}

        <polygon
          className="map-aircraft"
          points="0,-11 7,9 0,5 -7,9"
          strokeWidth={1.5}
          transform={`translate(${own[0]} ${own[1]}) rotate(${view.own.heading}) scale(${unit})`}
        />
      </svg>
      {(caption.length > 0 || readout.length > 0) && (
        <div className="map-title tmap-caption">
          {caption.map((line, index) => (
            <div key={index} className={`tmap-${line.tone}`}>
              {line.text}
            </div>
          ))}
          {readout.length > 0 && (
            <div
              className="tmap-readout"
              title="Your flight plan: the waypoint you are flying to, and how far you are from the line between waypoints"
            >
              {readout.map((line, index) => (
                <div key={index}>{line}</div>
              ))}
            </div>
          )}
        </div>
      )}
      <div className="map-tools">
        {onAirport && (
          <button title="The airport map, with your taxi route" onClick={onAirport}>
            Airport
          </button>
        )}
        <button
          className={mode === 'follow' ? 'on' : ''}
          title="Keep your aircraft in the middle"
          onClick={() => setMode('follow')}
        >
          Follow
        </button>
        <button
          className={info ? 'on' : ''}
          title="The text in the corner of the map. Without it the aircraft stay on the map"
          aria-pressed={info}
          onClick={flipInfo}
        >
          Info
        </button>
        <button
          className={choosing ? 'on' : ''}
          title="What the map shows under the aircraft"
          aria-expanded={choosing}
          onClick={() => setChoosing((open) => !open)}
        >
          Layers
        </button>
        <button title="Closer" onClick={() => zoom(0.7)}>
          +
        </button>
        <button title="Further" onClick={() => zoom(1.4)}>
          −
        </button>
      </div>
      {choosing && (
        <div className="tmap-layers" role="group" aria-label="Map layers">
          {offered.map(({ name, label, title }) => (
            <label key={name} title={title}>
              <input type="checkbox" checked={layers[name]} onChange={() => flip(name)} />
              {label}
            </label>
          ))}
          {inView.length === 0 && (ground || water) && (
            <div className="tmap-layers-note">Zoom in for terrain and water</div>
          )}
        </div>
      )}
      <div className="tmap-foot">
        <div className="tmap-legend">
          {!off && (
            <span title="A real aircraft, from the live feed">
              <Swatch look="tmap-real" />
              Real
            </span>
          )}
          <span title="One of X-Plane's own aircraft">
            <Swatch look="tmap-sim" />
            Sim
          </span>
          <span title="The controller is fitting you in with this aircraft: holding you for it, or putting you behind it">
            <Swatch look={off ? 'tmap-sim tmap-acting' : 'tmap-real tmap-acting'} />
            Affects you
          </span>
          {!off && (
            <span title="Shown, but left out by the controllers: point at one to see why">
              <Swatch look="tmap-real tmap-ignored" />
              Left out
            </span>
          )}
          {waypoints && (
            <span title="Your flight plan: the part ahead of you, and fainter, the part behind">
              <svg className="tmap-swatch tmap-route" viewBox="-9 -9 18 18" aria-hidden="true">
                <line className="tmap-route-ahead" x1={-8} y1={0} x2={8} y2={0} />
              </svg>
              Route
            </span>
          )}
        </div>
        {view.status.attribution && <div className="tmap-credit">{view.status.attribution}</div>}
      </div>
    </div>
  )
}
