import { describe, expect, it } from 'vitest'
import type { Chart, TaxiView, TrafficTarget, TrafficView } from '../../shared/protocol'
import {
  beyondEnd,
  centred,
  clampSpan,
  finalLines,
  fitBox,
  fitPoints,
  labelled,
  levelText,
  longestRunway,
  polyline,
  project,
  rangeRings,
  reach,
  ringPath,
  ringStep,
  sameRunwayEnd,
  screen,
  segmentsPath,
  showsIdent,
  targetLabel,
  targetName,
  targetTitle,
  trafficCaption,
  unproject,
  waitingText,
  zoomBox,
  M_PER_NM,
  MAX_SPAN_M,
  MAX_TRAFFIC_SPAN_M,
  MIN_SPAN_M,
  MIN_TRAFFIC_SPAN_M
} from './map'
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
    expect(final.end).toBe('27')
    expect(final.from[0]).toBeCloseTo(0.6 * M_PER_NM) // the 27 threshold, east of the middle
    expect(final.to[0]).toBeCloseTo(10.6 * M_PER_NM) // and ten miles further east: landing 27 comes from the east
    expect(final.to[1]).toBeCloseTo(0)
    expect(finalLines(runways, ['9'], centre)[0].to[0]).toBeCloseTo(-10.6 * M_PER_NM)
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
    expect(trafficCaption(status())).toEqual([{ text: 'Real traffic · 12 aircraft · 8s ago', tone: 'plain' }])
    expect(trafficCaption(status({ recorded: true, source: 'recording' }))[0].text).toBe(
      'Saved feed · 12 aircraft · 8s ago'
    )
    expect(trafficCaption(status({ age_s: null, count: 0 }))[0].text).toBe(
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
      'Real traffic · 12 aircraft · 95s ago',
      "adsb.lol: today's requests are used up",
      '0 requests left today',
      'Holding your departure for real traffic, KTST 07L/25R: given anyway in 85 s',
      'Holding your runway crossing for real traffic, KTST 09/27: given anyway in 12 s'
    ])
    expect(trafficCaption(status({ requests_left: 99 }))[1].text).toBe('99 requests left today')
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
})
