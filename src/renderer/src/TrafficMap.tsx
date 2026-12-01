import { type PointerEvent, type WheelEvent, useEffect, useRef, useState } from 'react'
import type { TrafficTarget, TrafficView } from '../../shared/protocol'
import {
  type LatLon,
  type XY,
  M_PER_NM,
  MAX_TRAFFIC_SPAN_M,
  MIN_TRAFFIC_SPAN_M,
  centred,
  clampSpan,
  finalLines,
  inBox,
  labelled,
  longestRunway,
  project,
  rangeRings,
  reach,
  ringStep,
  screen,
  showsIdent,
  targetLabel,
  targetTitle,
  trafficCaption,
  unproject,
  zoomBox
} from './map'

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
 * airports nearby and the finals of the runways in use.
 */
export function TrafficMap({
  view,
  airport = '',
  runways = [],
  onAirport
}: {
  view: TrafficView
  /** The airport the flight is at or talking to: its runways in use get their finals drawn. */
  airport?: string
  /** The runway ends in use there, and the one assigned. */
  runways?: string[]
  /** When the airport map can be shown instead: switches to it. */
  onAirport?: () => void
}) {
  const frame = useRef<HTMLDivElement | null>(null)
  const [size, setSize] = useState({ w: 800, h: 320 })
  const [mode, setMode] = useState<Mode>('follow')
  const [span, setSpan] = useState(() =>
    clampSpan(2 * Math.min(view.status.radius_nm, 25) * M_PER_NM, MIN_TRAFFIC_SPAN_M, MAX_TRAFFIC_SPAN_M)
  )
  const [free, setFree] = useState<LatLon | null>(null)
  const drag = useRef<{ x: number; y: number; centre: LatLon } | null>(null)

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

  const targets = view.targets
    .map((target) => ({ ...target, at: at(target.lat, target.lon) }))
    .sort((a, b) => layer(a) - layer(b))
  const named = labelled(targets, box)
  const here = view.airports.find((one) => one.ident === airport)
  const finals = here ? finalLines(here.runways, runways, centre) : []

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

        {view.airports.map((one) => {
          const current = one.ident === airport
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
              {showsIdent(longestRunway(one.runways), span, current) && (
                <text className="map-label tmap-ident" y={17} transform={pixels(at(one.lat, one.lon))}>
                  {one.ident}
                </text>
              )}
            </g>
          )
        })}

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
      <div className="map-title tmap-caption">
        {trafficCaption(view.status).map((line, index) => (
          <div key={index} className={`tmap-${line.tone}`}>
            {line.text}
          </div>
        ))}
      </div>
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
        <button title="Closer" onClick={() => zoom(0.7)}>
          +
        </button>
        <button title="Further" onClick={() => zoom(1.4)}>
          −
        </button>
      </div>
      <div className="tmap-foot">
        <div className="tmap-legend">
          <span title="A real aircraft, from the live feed">
            <Swatch look="tmap-real" />
            Real
          </span>
          <span title="One of X-Plane's own aircraft">
            <Swatch look="tmap-sim" />
            Sim
          </span>
          <span title="The controller is fitting you in with this aircraft: holding you for it, or putting you behind it">
            <Swatch look="tmap-real tmap-acting" />
            Affects you
          </span>
          <span title="Shown, but left out by the controllers: point at one to see why">
            <Swatch look="tmap-real tmap-ignored" />
            Left out
          </span>
        </div>
        <div className="tmap-credit">{view.status.attribution}</div>
      </div>
    </div>
  )
}
