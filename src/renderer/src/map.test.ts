import { describe, expect, it } from 'vitest'
import type { Chart, RoutePoint, RouteProgress, TaxiView, TrafficTarget, TrafficView } from '../../shared/protocol'
import {
  between,
  beyondEnd,
  centred,
  clampSpan,
  clearOfRoute,
  degreesPath,
  degreesTransform,
  finalLines,
  fitBox,
  fitPoints,
  labelled,
  levelText,
  linesBox,
  linesServe,
  longestRunway,
  offeredLayers,
  parsePlaces,
  placesShown,
  polyline,
  project,
  rangeRings,
  reach,
  ringPath,
  ringStep,
  routeLines,
  routeMarks,
  type RouteMark,
  routeReadout,
  limitText,
  waypointTitle,
  routeWanted,
  sameRunwayEnd,
  savedLayers,
  screen,
  screenLine,
  segmentsPath,
  showsIdent,
  targetLabel,
  targetName,
  targetTitle,
  tilePlace,
  tileSize,
  tilesIn,
  trafficCaption,
  unproject,
  viewBounds,
  waitingText,
  waterPath,
  zoomBox,
  M_PER_NM,
  MAX_SPAN_M,
  MAX_TRAFFIC_SPAN_M,
  MIN_SPAN_M,
  MIN_TRAFFIC_SPAN_M,
  TRAFFIC_OFF
} from './map'
import { PLACES } from './places'
import { initialStore, reduce } from './store'

const chart: Chart = {
  ident: 'EGXX',
  name: 'Testfield',
  runways: [
    {
      name: '09/27',
      width: 45,
      ends: [
        ['09', -1000, 0],
        ['27', 1000, 0]
      ]
    }
  ],
  pavement: [],
  taxiways: [{ name: 'A', lines: [0, 0, 0, -400] }],
  labels: [{ name: 'A', at: [0, -200] }],
  stands: [{ name: '5', at: [0, -400] }],
  bounds: [-1000, -400, 1000, 0]
}

describe('airport map geometry', () => {
  it('fits points into a box of the window’s shape, with a margin', () => {
    const box = fitBox(
      [
        [0, 0],
        [1000, 100]
      ],
      2,
      0.1
    )
    expect(box.w / box.h).toBeCloseTo(2)
    expect(box.w).toBeCloseTo(1200)
    expect(box.x + box.w / 2).toBeCloseTo(500)
    expect(box.y + box.h / 2).toBeCloseTo(50)
    const tall = fitBox(
      [
        [0, 0],
        [10, 2000]
      ],
      2,
      0
    )
    expect(tall.h).toBeCloseTo(2000)
    expect(tall.w).toBeCloseTo(4000)
    expect(fitBox([[5, 5]], 1).w).toBe(300) // one point still gets a view
    expect(fitBox([], 2).w).toBe(1000)
  })

  it('shows the route when there is one, otherwise the airport', () => {
    const parked: TaxiView = { ident: 'EGXX', position: [0, -400], heading: 0 }
    expect(fitPoints(chart, parked)).toEqual([
      [-1000, 400],
      [1000, -0]
    ])
    const taxiing: TaxiView = {
      ...parked,
      route: {
        cleared: [
          [0, -400],
          [0, -75]
        ],
        beyond: [
          [0, -75],
          [0, 0]
        ],
        goal: { label: 'Holding point 27', at: [0, 0] },
        hold: { runway: '09', at: [0, -75] }
      }
    }
    const points = fitPoints(chart, taxiing)
    expect(points[0]).toEqual([0, 400]) // north is up: the engine's north becomes the screen's minus y
    expect(points).toHaveLength(6)
  })

  it('zooms about a point and stops at its limits', () => {
    const box = { x: 0, y: 0, w: 1000, h: 500 }
    const closer = zoomBox(box, 0.5, [250, 250])
    expect(closer).toEqual({ x: 125, y: 125, w: 500, h: 250 })
    // The point under the cursor stays where it was on screen.
    expect((250 - closer.x) / closer.w).toBeCloseTo((250 - box.x) / box.w)
    expect(zoomBox(box, 0.0001, [0, 0]).w).toBe(MIN_SPAN_M)
    expect(centred([100, 100], 400, 2)).toEqual({ x: -100, y: 0, w: 400, h: 200 })
  })

  it('writes paths with north up', () => {
    expect(ringPath([0, 0, 10, 0, 10, 5], true)).toBe('M0 0L10 0L10 -5Z')
    expect(ringPath([], true)).toBe('')
    expect(segmentsPath([0, 0, 0, 10, 5, 5, 6, 6])).toBe('M0 0L0 -10M5 -5L6 -6')
    expect(
      polyline([
        [1, 2],
        [3, 4]
      ])
    ).toBe('1,-2 3,-4')
    expect(beyondEnd([1000, 0], [-1000, 0], 50)).toEqual([1050, 0])
    expect(beyondEnd([0, 0], [0, 0], 50)).toEqual([0, 0])
  })

  it('keeps the map the engine sends', () => {
    const store = reduce(initialStore, { type: 'message', message: { type: 'chart', ...chart } })
    expect(store.chart?.ident).toBe('EGXX')
    expect(store.log).toHaveLength(0)
  })
})

const target = (over: Partial<TrafficTarget> = {}): TrafficTarget => ({
  id: 'a1b2c3',
  lat: 0,
  lon: 0,
  alt: 4500,
  hdg: 270,
  gs: 180,
  vs: 0,
  ground: false,
  callsign: 'TST123',
  kind: 'B738',
  nm: 4.2,
  ignored: '',
  role: '',
  ...over
})

const status = (over: Partial<TrafficView['status']> = {}): TrafficView['status'] => ({
  source: 'adsb.lol',
  attribution: 'adsb.lol contributors, ODbL 1.0',
  recorded: false,
  count: 12,
  age_s: 8,
  error: '',
  radius_nm: 40,
  requests_left: 430,
  waiting: {},
  runways: {},
  ...over
})

describe('traffic map geometry', () => {
  it('turns latitude and longitude into metres east and north of the middle', () => {
    const centre = { lat: 60, lon: 10 }
    const [east, north] = project({ lat: 60 + 1 / 60, lon: 10 + 1 / 60 }, centre)
    expect(north).toBeCloseTo(M_PER_NM) // a minute of latitude is a nautical mile
    expect(east).toBeCloseTo(M_PER_NM / 2, 0) // and a minute of longitude half of one at sixty north
    expect(project(centre, centre)).toEqual([0, 0])
    // North is up on screen, as on the airport map.
    expect(screen(project({ lat: 61, lon: 10 }, centre))[1]).toBeLessThan(0)
    // Across the date line the short way: a little to the west, not most of the way round the world.
    const [west] = project({ lat: 0, lon: 179.9 }, { lat: 0, lon: -179.9 })
    expect(west).toBeCloseTo(-0.2 * 60 * M_PER_NM)
  })

  it('finds the latitude and longitude of a point on the map again', () => {
    const centre = { lat: 47.5, lon: -122.3 }
    const there = { lat: 47.9, lon: -121.1 }
    const back = unproject(project(there, centre), centre)
    expect(back.lat).toBeCloseTo(there.lat)
    expect(back.lon).toBeCloseTo(there.lon)
    expect(unproject([-1000, 0], { lat: 0, lon: -179.999 }).lon).toBeGreaterThan(179)
    expect(unproject([0, 0], { lat: 90, lon: 0 }).lat).toBe(89) // the pole itself has no east
  })

  it('zooms between two and three hundred nautical miles', () => {
    const box = centred([0, 0], 50 * M_PER_NM, 2)
    expect(zoomBox(box, 0.0001, [0, 0], MIN_TRAFFIC_SPAN_M, MAX_TRAFFIC_SPAN_M).w).toBe(2 * M_PER_NM)
    expect(zoomBox(box, 1000, [0, 0], MIN_TRAFFIC_SPAN_M, MAX_TRAFFIC_SPAN_M).w).toBe(300 * M_PER_NM)
    expect(zoomBox(box, 1000, [0, 0]).w).toBe(MAX_SPAN_M) // the airport map's limits when none are given
    const closer = zoomBox(box, 0.5, [box.x, box.y], MIN_TRAFFIC_SPAN_M, MAX_TRAFFIC_SPAN_M)
    expect(closer.w / closer.h).toBeCloseTo(2)
    expect([closer.x, closer.y]).toEqual([box.x, box.y]) // the corner under the cursor stays put
    expect(clampSpan(10)).toBe(MIN_SPAN_M)
    expect(clampSpan(40 * M_PER_NM, MIN_TRAFFIC_SPAN_M, MAX_TRAFFIC_SPAN_M)).toBe(40 * M_PER_NM)
  })

  it('draws range rings at round distances, the ones in view', () => {
    expect(ringStep(50)).toBe(10)
    expect(ringStep(2)).toBe(0.5)
    expect(ringStep(12)).toBe(2)
    expect(ringStep(300)).toBe(50)
    expect(ringStep(5000)).toBe(100)
    expect(rangeRings(10, 0, 27)).toEqual([10, 20])
    expect(rangeRings(0.5, 0, 1.2)).toEqual([0.5, 1])
    expect(rangeRings(10, 34, 61)).toEqual([40, 50, 60]) // looking away from the aircraft: only what crosses the view
    expect(rangeRings(1, 0, 1000)).toHaveLength(12)
    const box = { x: -400, y: -300, w: 800, h: 600 }
    expect(reach(box, [0, 0])).toEqual([0, 500])
    expect(reach(box, [700, 0])).toEqual([300, Math.hypot(1100, 300)])
  })

  it('extends the centreline of a runway in use out along its approach', () => {
    // A runway along the equator: 09 at its west end, 27 at its east end.
    const runways: TrafficView['airports'][number]['runways'] = [
      [
        ['09', 0, -0.01],
        ['27', 0, 0.01]
      ],
      [
        ['07L', 0.01, -0.01],
        ['25R', 0.01, 0.01]
      ]
    ]
    const centre = { lat: 0, lon: 0 }
    const [final] = finalLines(runways, ['27'], centre)
    expect(final!.end).toBe('27')
    expect(final!.from[0]).toBeCloseTo(0.6 * M_PER_NM) // the 27 threshold, east of the middle
    expect(final!.to[0]).toBeCloseTo(10.6 * M_PER_NM) // and ten miles further east: landing 27 comes from the east
    expect(final!.to[1]).toBeCloseTo(0)
    expect(finalLines(runways, ['9'], centre)[0]!.to[0]).toBeCloseTo(-10.6 * M_PER_NM)
    expect(finalLines(runways, ['7L', '27', '27'], centre).map((line) => line.end)).toEqual(['27', '07L'])
    expect(finalLines(runways, [], centre)).toEqual([])
    expect(sameRunwayEnd('RWY 07L', '7l')).toBe(true)
    expect(sameRunwayEnd('07L', '07R')).toBe(false)
    expect(sameRunwayEnd('', '')).toBe(false)
    expect(longestRunway(runways)).toBeCloseTo(1.2 * M_PER_NM)
    expect(longestRunway([])).toBe(0)
  })

  it('writes the codes of small airports only close in', () => {
    expect(showsIdent(900, 40 * M_PER_NM, false)).toBe(true)
    expect(showsIdent(900, 100 * M_PER_NM, false)).toBe(false)
    expect(showsIdent(900, 100 * M_PER_NM, true)).toBe(true) // the airport the flight is at, always
    expect(showsIdent(2600, 100 * M_PER_NM, false)).toBe(true)
    expect(showsIdent(2600, 250 * M_PER_NM, false)).toBe(false)
    expect(showsIdent(3600, 250 * M_PER_NM, false)).toBe(true)
  })

  it('labels an aircraft like a radar does', () => {
    expect(levelText(target())).toBe('045')
    expect(levelText(target({ alt: 35025, vs: 300 }))).toBe('350↑')
    expect(levelText(target({ alt: 1250, vs: -1200 }))).toBe('013↓')
    expect(levelText(target({ vs: 200 }))).toBe('045')
    expect(levelText(target({ alt: -50 }))).toBe('000')
    expect(levelText(target({ alt: null, ground: true }))).toBe('GND')
    expect(levelText(target({ alt: null }))).toBe('---')
    expect(targetName(target())).toBe('TST123')
    expect(targetName(target({ callsign: ' ' }))).toBe('B738')
    expect(targetName(target({ callsign: '', kind: '' }))).toBe('a1b2c3')
    expect(targetLabel(target({ vs: -800 }))).toEqual(['TST123', '045↓ B738'])
    expect(targetLabel(target({ role: 'holding you' }))).toEqual(['TST123 · holding you', '045 B738'])
    expect(targetLabel(target({ callsign: '', id: 'sim3', sim: true }))).toEqual(['B738', '045']) // the type is not said twice
    expect(targetLabel(target({ callsign: '', kind: '', alt: null, ground: true }))).toEqual(['a1b2c3', 'GND'])
  })

  it('says in the tooltip why the controllers leave an aircraft out', () => {
    expect(targetTitle(target())).toBe('TST123 · B738 · 4,500 ft · 180 kt · 4.2 nm away')
    expect(targetTitle(target({ ignored: 'position jumps', nm: null, gs: 0 }))).toBe(
      'TST123 · B738 · 4,500 ft. Left out by the controllers: position jumps'
    )
    expect(targetTitle(target({ ground: true, alt: null, role: 'on your runway' }))).toContain(
      'on the ground · 180 kt · 4.2 nm away. To the controller: on your runway'
    )
    expect(targetTitle(target({ sim: true, callsign: '' }))).toContain('own aircraft')
  })

  it('labels the aircraft that matter first, and those on the ground only close in', () => {
    const wide = centred([0, 0], 50 * M_PER_NM, 2)
    const seen = (id: string, at: [number, number], over: Partial<TrafficTarget> = {}) => ({ ...target(over), id, at })
    const some = [
      seen('near', [1000, 0]),
      seen('far', [30000, 0]),
      seen('out', [900000, 0]),
      seen('parked', [500, 500], { ground: true }),
      seen('acting', [2000, 0], { ground: true, role: 'on your runway' }),
      seen('jumpy', [10, 10], { ignored: 'position jumps' })
    ]
    expect([...labelled(some, wide)].sort()).toEqual(['acting', 'far', 'jumpy', 'near'])
    // Too many for the room: the nearest the middle, an aircraft left out after every other; one acted on always.
    expect([...labelled(some, wide, 1)].sort()).toEqual(['acting', 'near'])
    expect([...labelled(some, wide, 2)].sort()).toEqual(['acting', 'far', 'near'])
    const close = centred([0, 0], 4 * M_PER_NM, 2)
    expect(labelled(some, close).has('parked')).toBe(true)
    expect(labelled(some, close).has('far')).toBe(false) // out of view
  })

  it('captions the map with how fresh the traffic is and what is being held for it', () => {
    expect(trafficCaption(status())).toEqual([
      { text: 'Real traffic · 12 aircraft · 8s ago · not in the sim', tone: 'plain' }
    ])
    expect(trafficCaption(status({ recorded: true, source: 'recording' }))[0]!.text).toBe(
      'Saved feed · 12 aircraft · 8s ago · not in the sim'
    )
    expect(trafficCaption(status({ age_s: null, count: 0 }))[0]!.text).toBe(
      'Real traffic · waiting for the first answer'
    )
    expect(trafficCaption(status({ age_s: null, count: 0, error: 'ConnectTimeout' }))).toEqual([
      { text: 'Real traffic', tone: 'plain' },
      { text: 'adsb.lol: ConnectTimeout', tone: 'bad' }
    ])
    expect(
      trafficCaption(
        status({
          age_s: 95,
          error: "today's requests are used up",
          requests_left: 0,
          waiting: { 'departure KTST 07L/25R': 85, 'crossing KTST 09/27': 12 }
        })
      ).map((line) => line.text)
    ).toEqual([
      'Real traffic · 12 aircraft · 95s ago · not in the sim',
      "adsb.lol: today's requests are used up",
      '0 requests left today',
      'Holding your departure for real traffic, KTST 07L/25R: given anyway in 85 s',
      'Holding your runway crossing for real traffic, KTST 09/27: given anyway in 12 s'
    ])
    expect(trafficCaption(status({ requests_left: 99 }))[1]!.text).toBe('99 requests left today')
    expect(
      trafficCaption(
        status({
          runways: {
            KTST: { landing: ['25L', '25R'], departing: ['25R'], aircraft: 6, sure: true },
            KOTH: { landing: ['09'], departing: [], aircraft: 1, sure: false }
          }
        })
      )
        .slice(1)
        .map((line) => line.text)
    ).toEqual([
      'KTST real traffic: landing 25L 25R, departing 25R (6 aircraft)',
      'KOTH real traffic: landing 09 (1 aircraft, used if the wind allows)'
    ])
    expect(trafficCaption(status({ requests_left: null }))).toHaveLength(1)
    expect(waitingText('extend KTST 09/27', 150)).toBe(
      'Holding your base turn for real traffic, KTST 09/27: given anyway in 150 s'
    )
    expect(waitingText('something new', -3)).toBe('Holding for real traffic, something new: given anyway in 0 s')
  })

  it('keeps, without the info, only what is wrong and what the flight is held for', () => {
    const busy = status({
      error: 'ConnectTimeout',
      requests_left: 9,
      waiting: { 'departure KTST 07L/25R': 85 },
      runways: { KTST: { landing: ['25L'], departing: [], aircraft: 6, sure: true } }
    })
    expect(trafficCaption(busy)).toHaveLength(5)
    expect(trafficCaption(busy, false).map((line) => line.text)).toEqual([
      'adsb.lol: ConnectTimeout',
      'Holding your departure for real traffic, KTST 07L/25R: given anyway in 85 s'
    ])
    expect(trafficCaption(status(), false)).toEqual([])
    expect(trafficCaption(status({ off: true }), false)).toEqual([])
  })

  it('says that real-world traffic is off, and where to switch it on, in place of the state of a feed', () => {
    const off = trafficCaption(status({ off: true, source: '', attribution: '', count: 0, age_s: null }))
    expect(off).toEqual([{ text: TRAFFIC_OFF, tone: 'plain' }])
    expect(TRAFFIC_OFF).toContain('Real-world traffic is off')
    expect(TRAFFIC_OFF).toContain('Settings, Controllers')
    expect(off[0]!.text).not.toContain('waiting for the first answer') // nothing was asked: nothing is awaited
  })
})

describe('what the traffic map draws under the aircraft', () => {
  const M_PER_DEGREE = 60 * M_PER_NM
  const east = (lat: number): number => M_PER_DEGREE * Math.cos((lat * Math.PI) / 180)

  it('starts with every layer but airspace, and keeps the switches as they were left', () => {
    const start = { route: true, terrain: true, water: true, borders: true, airspace: false, cities: true }
    // Switches left by a version that had no route: the route starts on, the others stay as they were.
    expect(savedLayers('{"terrain":false,"water":true,"borders":true,"airspace":false,"cities":true}')).toEqual({
      ...start,
      terrain: false
    })
    expect(savedLayers('{"route":false}')).toEqual({ ...start, route: false })
    expect(savedLayers(null)).toEqual(start)
    expect(savedLayers('{"terrain":false,"airspace":true,"cities":"yes","extra":true}')).toEqual({
      ...start,
      terrain: false,
      airspace: true
    })
    for (const junk of ['not json', '[false]', 'null', '7', '{"terrain":']) expect(savedLayers(junk)).toEqual(start)
  })

  it('offers only the layers this X-Plane has files for, and always the cities', () => {
    expect(offeredLayers({ terrain: true, water: true, borders: true, airspace: true }).map((one) => one.name)).toEqual(
      ['terrain', 'water', 'borders', 'airspace', 'cities']
    )
    expect(offeredLayers({ terrain: true, airspace: false }).map((one) => one.label)).toEqual(['Terrain', 'Cities'])
    expect(offeredLayers(undefined).map((one) => one.name)).toEqual(['cities'])
  })

  it('offers the route only while there is a flight plan, first of the switches', () => {
    expect(offeredLayers({ route: true, terrain: true }).map((one) => one.label)).toEqual([
      'Route',
      'Terrain',
      'Cities'
    ])
    expect(offeredLayers({ route: false, terrain: true }).map((one) => one.name)).toEqual(['terrain', 'cities'])
  })

  it('knows the corners of what is in view', () => {
    // Two degrees of latitude wide and one high, at 53 north: a degree of longitude is much shorter there.
    const [south, west, north, eastern] = viewBounds(centred([0, 0], 2 * M_PER_DEGREE, 2), { lat: 53, lon: -2 })
    expect([south, north]).toEqual([52.5, 53.5])
    expect(west).toBeCloseTo(-2 - 1 / Math.cos((53 * Math.PI) / 180), 6)
    expect(eastern).toBeCloseTo(-2 + 1 / Math.cos((53 * Math.PI) / 180), 6)
    const over = viewBounds(centred([0, 0], 2 * M_PER_DEGREE, 2), { lat: 0, lon: 179.5 })
    expect(over[1]).toBeCloseTo(178.5, 6)
    expect(over[3]).toBeCloseTo(-179.5, 6) // over the date line: west is greater than east
  })

  it('asks for the tiles a view touches, nearest the middle first', () => {
    const tiles = tilesIn([52.5, -3.66, 53.5, -0.34])
    expect(tiles).toHaveLength(8)
    expect(new Set(tiles.slice(0, 4).map(String))).toEqual(new Set(['52,-3', '52,-2', '53,-3', '53,-2']))
    expect(new Set(tiles.slice(4).map(String))).toEqual(new Set(['52,-4', '52,-1', '53,-4', '53,-1']))
    expect(tilesIn([53.2, -1.9, 53.8, -1.1])).toEqual([[53, -2]])
    expect(tilesIn([-0.5, -0.5, 0.5, 0.5]).map(String).sort()).toEqual(['-1,-1', '-1,0', '0,-1', '0,0'])
    expect(tilesIn([10.2, 179.2, 10.6, -179.5]).map(String).sort()).toEqual(['10,-180', '10,179']) // over the date line
    expect(tilesIn([88.2, 0.1, 89, 0.9])).toHaveLength(2) // up to the last tile before the pole
    expect(tilesIn([0, 0, 7.5, 9.5])).toHaveLength(80)
    expect(tilesIn([0, 0, 8.5, 9.5])).toEqual([]) // too far out for the ground to say anything
    expect(tilesIn([0, 0, 8.5, 9.5], 100)).toHaveLength(90)
    expect(tilesIn([54, 0, 53, 1])).toEqual([])
  })

  it('asks for a picture as large as the tile is on screen, or a little smaller', () => {
    const shownAt = (pixels: number): number => tileSize(M_PER_DEGREE / pixels)
    expect([40, 85, 86, 170, 171, 341, 342, 682, 5000].map(shownAt)).toEqual([
      64, 64, 128, 128, 256, 256, 512, 512, 512
    ])
  })

  it('puts a tile, and lines given in degrees, where they belong on the map', () => {
    const centre = { lat: 53.5, lon: -1.5 }
    const place = tilePlace(53, -2, centre)
    expect(place.x).toBeCloseTo(-0.5 * east(53.5), 3) // its north-west corner: half a degree west and north
    expect(place.y).toBeCloseTo(-0.5 * M_PER_DEGREE, 3)
    expect(place.w).toBeCloseTo(east(53.5), 3)
    expect(place.h).toBe(M_PER_DEGREE)
    // The tile to the east starts where this one ends: no gap and no overlap.
    expect(tilePlace(53, -1, centre).x).toBeCloseTo(place.x + place.w, 3)
    expect(tilePlace(52, -2, centre).y).toBeCloseTo(place.y + place.h, 3)
    const transform = degreesTransform(53, -2, centre)
    const [x, y, kx, ky] = (transform.match(/-?[\d.]+(?:e-?\d+)?/g) ?? []).map(Number)
    expect(transform).toMatch(/^translate\(\S+ \S+\) scale\(\S+ \S+\)$/)
    expect([x, y]).toEqual([place.x, place.y + place.h]) // the south-west corner
    expect(kx).toBeCloseTo(east(53.5), 3)
    expect(ky).toBe(M_PER_DEGREE)
    // A point drawn through the path and the group lands where project() puts it.
    const [px, py] = screen(project({ lat: 53.75, lon: -1.25 }, centre))
    expect(x! + 0.75 * kx!).toBeCloseTo(px, 3)
    expect(y! + -0.75 * ky!).toBeCloseTo(py, 3)
  })

  it('writes lines and water as paths in degrees east and south of a corner', () => {
    const ring = [53.5, -1.5, 53.25, -1.25, 53.5, -1]
    expect(degreesPath(ring, 53, -2, false)).toBe('M0.5 -0.5L0.75 -0.25L1 -0.5')
    expect(degreesPath(ring, 53, -2, true)).toBe('M0.5 -0.5L0.75 -0.25L1 -0.5Z')
    expect(degreesPath([], 53, -2, true)).toBe('')
    expect(degreesPath([53.123456789, -1.987654321], 53, -2, false)).toBe('M0.01235 -0.12346') // a metre is enough
    expect(degreesPath([10, 179.5, 10, -179.5], 10, 179, false)).toBe('M0.5 0L1.5 0') // the short way over the date line
    expect(waterPath('sea', 53, -2)).toBe('M0 0H1V-1H0Z') // the whole tile
    expect(waterPath([[ring, [53.4, -1.3, 53.4, -1.2, 53.45, -1.2]]], 53, -2)).toBe(
      'M0.5 -0.5L0.75 -0.25L1 -0.5ZM0.7 -0.4L0.8 -0.4L0.8 -0.45Z'
    )
    expect(waterPath([], 53, -2)).toBe('')
  })

  it('asks for lines in a box on a grid, so the same box serves until the map has moved a good way', () => {
    expect(linesBox([53.2, -2.9, 54.4, -0.4])).toEqual([52.5, -4, 55, 1])
    expect(linesBox([53.25, -2.85, 54.45, -0.35])).toEqual([52.5, -4, 55, 1]) // a little further on: the same
    expect(linesBox([53.6, -2.5, 54.8, 0])).toEqual([53, -4, 55.5, 2]) // a good way: the next
    const close = linesBox([53.86, -1.7, 53.88, -1.62])
    expect(close).toEqual([53.8515625, -1.75, 53.890625, -1.5625]) // at least a quarter of the view on every side
    expect(linesBox([88.3, 0, 89, 2])?.[2]).toBe(89.5)
    expect(linesBox([10, -40, 30, 10])).toBeNull() // too wide: near a pole there is nothing to outline
    expect(linesBox([10, 179, 11, -179])).toBeNull() // over the date line
    expect(linesBox([10, 178, 11, 179.9])).toBeNull() // or up against it
    expect(linesBox([54, 0, 53, 1])).toBeNull()
  })

  it('knows when the lines it has still serve the view', () => {
    const have = [52.5, -4, 55, 1]
    expect(linesServe(have, [53.2, -2.9, 54.4, -0.4])).toBe(true)
    expect(linesServe(have, [52.6, -3.9, 53.8, -1.4])).toBe(true)
    expect(linesServe(have, [52.4, -2.9, 53.6, -0.4])).toBe(false) // moved out of it
    expect(linesServe(have, [53.2, -2.9, 54.4, 1.2])).toBe(false)
    expect(linesServe(have, [53.5, -2, 53.9, -1.2])).toBe(false) // zoomed in: thinned for a map further out
    expect(linesServe(undefined, [53.2, -2.9, 54.4, -0.4])).toBe(false)
    expect(linesServe([52.5, -4, 55], [53.2, -2.9, 54.4, -0.4])).toBe(false)
  })

  it('reads the list of places, and ships one with the largest first', () => {
    expect(parsePlaces('Leeds\t53.8\t-1.55\t1500\nNowhere\tnorth\twest\t1\n\nHamlet\t1\t2\t\nNo Place\t\t\t5')).toEqual(
      [
        { name: 'Leeds', lat: 53.8, lon: -1.55, people: 1500 },
        { name: 'Hamlet', lat: 1, lon: 2, people: 0 }
      ]
    )
    const places = parsePlaces(PLACES)
    expect(places.length).toBeGreaterThan(7000)
    expect(places[0]!.name).toBe('Tokyo')
    expect(places.every((place, index) => index === 0 || place.people <= places[index - 1]!.people)).toBe(true)
    expect(places.every((place) => Math.abs(place.lat) <= 90 && Math.abs(place.lon) <= 180 && place.name.trim())).toBe(
      true
    )
  })

  it('names the largest places in view, and not one on top of another', () => {
    const places = [
      { name: 'Bigtown', lat: 53.5, lon: -1.5, people: 900 },
      { name: 'Suburb', lat: 53.501, lon: -1.49, people: 500 }, // its name would be written over Bigtown
      { name: 'Elsewhere', lat: 40, lon: 10, people: 400 },
      { name: 'Northway', lat: 53.9, lon: -1.1, people: 300 },
      { name: 'Westham', lat: 53.5, lon: -1.9, people: 200 }
    ]
    const centre = { lat: 53.5, lon: -1.5 }
    const shown = placesShown(places, [53, -2, 54, -1], centre, 100)
    expect(shown.map((place) => place.name)).toEqual(['Bigtown', 'Northway', 'Westham'])
    expect(shown[0]!.at).toEqual([0, -0])
    expect(shown[1]!.at[1]).toBeCloseTo(-0.4 * M_PER_DEGREE, 3) // north is up
    expect(placesShown(places, [53, -2, 54, -1], centre, 100, 2).map((place) => place.name)).toEqual([
      'Bigtown',
      'Northway'
    ])
    // Closer in, a pixel is less ground, and there is room for both names.
    expect(placesShown(places, [53, -2, 54, -1], centre, 5).map((place) => place.name)).toContain('Suburb')
    const far = [
      { name: 'Eastend', lat: 10, lon: 179.6, people: 5 },
      { name: 'Westend', lat: 10.3, lon: -179.8, people: 4 },
      { name: 'Meridian', lat: 10, lon: 0, people: 3 }
    ]
    expect(placesShown(far, [9, 179, 11, -179], { lat: 10, lon: 180 }, 100).map((place) => place.name)).toEqual([
      'Eastend',
      'Westend'
    ])
  })
})

describe('the flight plan on the traffic map', () => {
  // Westfield to Eastfield along 51 north: out on a SID, two waypoints, in on a STAR.
  const points: RoutePoint[] = [
    ['EGXX', 51, -1, 'airport'],
    ['WMID', 51, -1.3, 'sid'],
    ['ALFAX', 51, -2, 'route'],
    ['BRAVO', 51.5, 2.5, 'route'],
    ['DELTA', 51, 7.6, 'star'],
    ['E27', 51, 6, 'star'],
    ['RW27', 51, 5.37, 'runway']
  ]
  const centre = { lat: 51, lon: -1.3 }
  const progress = (over: Partial<RouteProgress> = {}): RouteProgress => ({
    id: 'abc',
    next: 2,
    to: 'ALFAX',
    to_next_nm: 12.4,
    off_nm: 0.8,
    side: 'left',
    note: '',
    ...over
  })

  it('draws the legs behind the aircraft apart from the ones ahead, which begin with the leg being flown', () => {
    const near: RoutePoint[] = [
      ['EGXX', 51, -1, 'airport'],
      ['WMID', 51, -1.3, 'sid'],
      ['ALFAX', 51, -2, 'route'],
      ['BRAVO', 51.5, -2.5, 'route']
    ]
    const { flown, ahead } = routeLines(near, 2, centre)
    expect(flown).toHaveLength(2) // Westfield to Wmid
    expect(ahead).toHaveLength(3) // from Wmid on: the leg to Alfax is the one being flown
    expect(flown[1]).toEqual(ahead[0])
    expect(ahead[0]![0]).toBeCloseTo(0)
    expect(flown[0]![0]).toBeGreaterThan(0) // the airport is east of Wmid
    expect(ahead[2]![1]).toBeLessThan(0) // Bravo is to the north: up the screen
    // All of it is ahead before the first waypoint, and with none named as next.
    for (const next of [0, 1, null]) expect(routeLines(near, next, centre)).toMatchObject({ flown: [] })
    expect(routeLines(near, null, centre).ahead).toHaveLength(4)
    expect(routeLines(near, 99, centre).ahead).toHaveLength(1) // nonsense from the engine draws nothing odd
    expect(routeLines([], 3, centre)).toEqual({ flown: [], ahead: [] })
  })

  it('bends a long leg the way it is flown, over the date line too', () => {
    expect(between({ lat: 51, lon: 0 }, { lat: 51, lon: 1 })).toEqual([]) // 38 miles: straight is right
    expect(between({ lat: 51, lon: 0 }, { lat: 51, lon: 0 })).toEqual([])
    const ocean = between({ lat: 40.6, lon: -73.8 }, { lat: 51.5, lon: -0.5 }) // New York to London
    expect(ocean.length).toBeGreaterThan(40)
    expect(Math.max(...ocean.map((place) => place.lat))).toBeGreaterThan(52) // north of both
    const pacific = between({ lat: 50, lon: 175 }, { lat: 50, lon: -175 })
    expect(pacific.every((place) => Math.abs(place.lon) >= 175)).toBe(true) // not the long way round
    const { ahead } = routeLines(
      [
        ['A', 50, 175, 'route'],
        ['B', 50, -175, 'route']
      ],
      1,
      { lat: 50, lon: 180 }
    )
    expect(Math.max(...ahead.map(([x]) => Math.abs(x)))).toBeLessThan(250 * M_PER_NM)
  })

  it('writes a line as whole metres on the screen', () => {
    expect(
      screenLine([
        [0.4, -10.6],
        [1200.2, 35]
      ])
    ).toBe('0,-11 1200,35')
  })

  it('marks every waypoint in view, and says which is behind, which is next and which are ahead', () => {
    const box = centred([0, 0], 300 * M_PER_NM, 2)
    const marks = routeMarks(points, 2, box, centre, box.w / 800)
    expect(marks.map((mark) => mark.name)).toEqual(['EGXX', 'WMID', 'ALFAX', 'BRAVO']) // the rest are out of view
    expect(marks.map((mark) => mark.when)).toEqual(['flown', 'flown', 'next', 'ahead'])
    expect(marks.map((mark) => mark.kind)).toEqual(['airport', 'sid', 'route', 'route'])
    expect(routeMarks(points, null, box, centre, box.w / 800).every((mark) => mark.when === 'ahead')).toBe(true)
  })

  it('thins the names out when the map is zoomed far out, the next waypoint and those ahead first', () => {
    // Twelve waypoints two miles apart along a parallel, then one well clear of them.
    const row: RoutePoint[] = Array.from({ length: 12 }, (_, index) => [`WPT${index}`, 51, index / 19, 'route'])
    row.push(['CLEAR', 51.6, 0.3, 'route'])
    const middle = { lat: 51, lon: 0.3 }
    const far = centred([0, 0], 300 * M_PER_NM, 2)
    const wide = routeMarks(row, 5, far, middle, far.w / 800)
    expect(wide).toHaveLength(13) // every one is marked
    const named = wide.filter((mark) => mark.named).map((mark) => mark.name)
    expect(named).toContain('WPT5') // the one being flown to, whatever else is dropped
    expect(named).toContain('CLEAR')
    expect(named.length).toBeLessThan(6)
    expect(named).not.toContain('WPT4') // behind, and under the name of the next one
    const near = centred([0, 0], 30 * M_PER_NM, 2)
    const close = routeMarks(row, 5, near, middle, near.w / 800)
    expect(close.length).toBeGreaterThan(5)
    expect(close.every((mark) => mark.named)).toBe(true) // room for all of them
    expect(routeMarks(row, 5, near, middle, near.w / 800, new Set(), 2).filter((mark) => mark.named)).toHaveLength(2)
  })

  it('writes what is published under the name of a waypoint, where there is room, and not behind the aircraft', () => {
    const box = centred([0, 0], 60 * M_PER_NM, 2)
    const unit = box.w / 800
    const row: RoutePoint[] = [
      ['PASTT', 51, -1.4, 'sid', { above: 2000 }],
      ['NEXTT', 51, -1, 'sid', { above: 6700, kt: 250 }],
      ['PLAIN', 51, -0.6, 'route'],
      ['CLOSE', 50.8, -1, 'star', { above: 7000, below: 9000 }],
      ['UNDER', 50.8 - (14 * unit) / M_PER_NM / 60, -1, 'star', { below: 5000 }]
    ]
    const marks = routeMarks(row, 1, box, { lat: 51, lon: -1 }, unit)
    expect(marks.map((mark) => mark.limit)).toEqual([
      '2,000 or above',
      '6,700 or above · 250 kt',
      '',
      '7,000 to 9,000',
      '5,000 or below'
    ])
    expect(marks.map((mark) => mark.named)).toEqual([true, true, true, true, true])
    expect(marks.map((mark) => mark.limited)).toEqual([false, true, false, false, true]) // CLOSE's would cover UNDER
    expect(marks.map(waypointTitle).slice(1, 3)).toEqual([
      'NEXTT: your next waypoint, published: 6,700 or above · 250 kt',
      'PLAIN'
    ])
    // A city under it gives way to it, and to nothing where it is not written.
    const below = (drawn: RouteMark[]): boolean => clearOfRoute(drawn, [90 * unit, 12 * unit], [-3, -7], [50, 7], unit)
    expect(below(marks.slice(1, 2))).toBe(false)
    expect(below([{ ...marks[1]!, limited: false }])).toBe(true)
  })

  it('says what is published in few words', () => {
    expect(limitText(undefined)).toBe('')
    expect(limitText({ kt: 210 })).toBe('210 kt')
    expect(limitText({ above: 6000, below: 6000 })).toBe('at 6,000')
    expect(limitText({ above: 16000, below: 20000, kt: 280 })).toBe('16,000 to FL200 · 280 kt')
    expect(routeReadout(progress(), '6,700 or above')).toEqual([
      'Next ALFAX · 12.4 nm',
      '6,700 or above',
      '0.8 nm left of track'
    ])
  })

  it('leaves a name to the airport that already writes it, and writes none for a point without one', () => {
    const box = centred([0, 0], 60 * M_PER_NM, 2)
    const unit = box.w / 800
    const here = routeMarks(points, 1, box, { lat: 51, lon: -1 }, unit, new Set(['EGXX']))
    expect(here.find((mark) => mark.name === 'EGXX')?.named).toBe(false)
    expect(here.find((mark) => mark.name === 'WMID')?.named).toBe(true)
    const start: RoutePoint[] = [
      ['', 51, -1, 'start'],
      ['EGYY', 51.2, -1, 'airport']
    ]
    expect(routeMarks(start, 1, box, { lat: 51, lon: -1 }, unit).map((mark) => mark.named)).toEqual([false, true])
  })

  it('lets the names of cities and airports give way to the names of waypoints', () => {
    const box = centred([0, 0], 60 * M_PER_NM, 2)
    const unit = box.w / 800
    const marks = routeMarks([['ALFAX', 51, -1, 'route']], 0, box, { lat: 51, lon: -1 }, unit)
    const city = (right: number, below: number): boolean =>
      clearOfRoute(marks, [right * unit, below * unit], [-3, -7], [50, 7], unit)
    expect(city(-30, 0)).toBe(false) // its name runs into the waypoint
    expect(city(20, -6)).toBe(false) // under the waypoint's name
    expect(city(60, 0)).toBe(true)
    expect(city(0, 30)).toBe(true)
    expect(clearOfRoute([{ ...marks[0]!, named: false }], [0, 0], [-3, -7], [50, 7], unit)).toBe(true)
    expect(clearOfRoute([], [0, 0], [-3, -7], [50, 7], unit)).toBe(true)
  })

  it('reads out the next waypoint, how far it is, and how far to which side of the track the aircraft is', () => {
    expect(routeReadout(progress())).toEqual(['Next ALFAX · 12.4 nm', '0.8 nm left of track'])
    expect(routeReadout(progress({ off_nm: 3, side: 'right', to_next_nm: 136 }))).toEqual([
      'Next ALFAX · 136 nm',
      '3.0 nm right of track'
    ])
    expect(routeReadout(progress({ off_nm: 0, side: '' }))[1]).toBe('On track')
    expect(routeReadout(progress({ to_next_nm: 3.8, off_nm: null, side: '' }))).toEqual(['Next ALFAX · 3.8 nm'])
  })

  it('says why no distance off the track is given, when there is a reason', () => {
    expect(routeReadout(progress({ off_nm: null, side: '', note: 'direct' }))[1]).toBe('Direct to ALFAX')
    expect(routeReadout(progress({ off_nm: null, side: '', note: 'vectors' }))[1]).toBe(
      'On a heading from the controller'
    )
    expect(routeReadout(progress({ off_nm: null, side: '', note: 'deviating' }))[1]).toBe(
      'Off the route around weather'
    )
    expect(routeReadout(progress({ next: null, to: '', to_next_nm: null, off_nm: null, side: '' }))).toEqual([])
    expect(routeReadout(progress({ to: '', off_nm: null, side: '' }))).toEqual(['Next waypoint · 12.4 nm'])
  })

  it('asks for the points once for each route, and not with every position', () => {
    expect(routeWanted(progress(), null)).toBe('abc')
    expect(routeWanted(progress(), { id: 'abc' })).toBe('') // already here
    expect(routeWanted(progress({ id: 'def' }), { id: 'abc' })).toBe('def') // the SID as cleared, an approach
    expect(routeWanted(null, { id: 'abc' })).toBe('') // no plan, or the switch is off
    expect(routeWanted(undefined, null)).toBe('')
  })

  it('keeps the points the engine sent last', () => {
    expect(initialStore.mapRoute).toBeNull()
    const kept = reduce(initialStore, { type: 'message', message: { type: 'map_route', id: 'abc', points } })
    expect(kept.mapRoute?.points).toHaveLength(7)
    const again = reduce(kept, { type: 'message', message: { type: 'map_route', id: 'def', points: [] } })
    expect(again.mapRoute).toEqual({ type: 'map_route', id: 'def', points: [] })
  })
})
