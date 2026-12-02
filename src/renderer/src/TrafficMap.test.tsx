import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { MapLines, TrafficTarget, TrafficView } from '../../shared/protocol'
import type { KeptTile } from './store'
import { TrafficMap } from './TrafficMap'

const target = (id: string, over: Partial<TrafficTarget>): TrafficTarget => ({
  id,
  lat: 47.5,
  lon: -122.3,
  alt: 4500,
  hdg: 160,
  gs: 180,
  vs: 0,
  ground: false,
  callsign: '',
  kind: '',
  nm: 5,
  ignored: '',
  role: '',
  ...over
})

// An invented airfield with every kind of aircraft the engine sends around it.
const view: TrafficView = {
  status: {
    source: 'adsb.lol',
    attribution: 'adsb.lol contributors, ODbL 1.0',
    recorded: false,
    count: 8,
    age_s: 12,
    error: '',
    radius_nm: 40,
    requests_left: 62,
    waiting: { 'departure KTST 16/34': 85 },
    runways: {}
  },
  own: { lat: 47.45, lon: -122.31, heading: 340, altitude_ft: 425, on_ground: true },
  targets: [
    target('a00001', { callsign: 'N123AB', kind: 'C172', lat: 47.451, lon: -122.312, alt: null, ground: true, gs: 6 }),
    target('a00002', { callsign: 'N456CD', lat: 47.452, lon: -122.309, alt: null, hdg: null, ground: true, gs: 0 }),
    target('a00003', {
      callsign: 'TST456',
      kind: 'A320',
      lat: 47.53,
      lon: -122.31,
      alt: 1800,
      vs: -700,
      gs: 140,
      role: 'holding you'
    }),
    target('sim3', { kind: 'B744', lat: 47.6, lon: -122.2, alt: 6000, gs: 0, sim: true }),
    target('a00004', { callsign: 'TST123', kind: 'B738', lat: 47.3, lon: -122.5, alt: 12000, vs: 1500, gs: 310 }),
    target('a00005', { callsign: 'TST789', lat: 47.2, lon: -122.0, alt: 9000, ignored: 'position jumps' }),
    target('a00006', { callsign: 'TST321', lat: 47.7, lon: -122.6, hdg: null, gs: 90, ignored: 'no heading' }),
    target('a00007', { lat: 47.38, lon: -122.7, alt: 35000, hdg: 5, gs: 450 })
  ],
  airports: [
    {
      ident: 'KTST',
      name: 'Testfield Intl',
      lat: 47.45,
      lon: -122.31,
      runways: [
        [
          ['16', 47.465, -122.31],
          ['34', 47.435, -122.31]
        ]
      ]
    },
    {
      ident: 'KTSU',
      name: 'Testfield Municipal',
      lat: 47.9,
      lon: -122.28,
      runways: [
        [
          ['07', 47.899, -122.29],
          ['25', 47.901, -122.27]
        ]
      ]
    }
  ]
}

describe('the traffic map', () => {
  const markup = renderToStaticMarkup(<TrafficMap view={view} airport="KTST" runways={['34', '34']} />)

  it('draws every aircraft the engine sends', () => {
    expect(markup.match(/class="tmap-target /g)).toHaveLength(8)
    expect(markup).toContain('>TST123</text>')
    expect(markup).toContain('>120↑ B738</text>')
    expect(markup).toContain('>a00007</text>') // no callsign and no type: its address
    expect(markup).toContain('>B744</text>') // the sim's own aircraft has no callsign: its type
    expect(markup).toContain('tmap-sim')
    expect(markup).toContain('rotate(160)')
    // An aircraft without a heading is a dot.
    expect(markup.match(/<circle class="tmap-mark"/g)).toHaveLength(2)
  })

  it('marks the aircraft the controller acts on, and says what it is to the flight', () => {
    expect(markup).toContain('>TST456 · holding you</text>')
    expect(markup).toContain('>018↓ A320</text>')
    expect(markup).toContain('tmap-real tmap-acting')
    expect(markup.match(/<circle class="tmap-halo" r="11"/g)).toHaveLength(1)
  })

  it('dims an aircraft the controllers leave out, with the reason in its tooltip', () => {
    expect(markup).toContain('tmap-real tmap-ignored')
    expect(markup).toContain('Left out by the controllers: position jumps</title>')
    expect(markup).toContain('Left out by the controllers: no heading</title>')
  })

  it('leaves aircraft on the ground without a label until zoomed in', () => {
    expect(markup).toContain('<title>N123AB · C172 · on the ground · 6 kt · 5 nm away</title>')
    expect(markup).not.toContain('>N123AB</text>')
    expect(markup).not.toContain('>N456CD</text>')
  })

  it('draws the airports, the final of the runway in use and the range rings', () => {
    expect(markup).toContain('>KTST</text>')
    expect(markup).toContain('>KTSU</text>')
    expect(markup).toContain('<title>KTSU Testfield Municipal</title>')
    expect(markup.match(/class="tmap-runway"/g)).toHaveLength(2)
    expect(markup.match(/class="tmap-final"/g)).toHaveLength(1)
    expect(markup).toContain('tmap-final-name')
    expect(markup).toContain('>10 nm</text>')
    expect(markup).toContain('class="map-aircraft"')
    expect(markup).toContain('rotate(340)')
  })

  it('says where the traffic comes from, how fresh it is and what is held for it', () => {
    expect(markup).toContain('adsb.lol contributors, ODbL 1.0')
    expect(markup).toContain('Real traffic · 8 aircraft · 12s ago')
    expect(markup).toContain('62 requests left today')
    expect(markup).toContain('Holding your departure for real traffic, KTST 16/34: given anyway in 85 s')
    expect(markup).toContain('>Follow</button>')
    expect(markup).not.toContain('>Airport</button>') // nothing to switch to
  })

  it('offers the airport map when there is one, and survives a feed with nothing in it', () => {
    const both = renderToStaticMarkup(<TrafficMap view={view} onAirport={() => undefined} />)
    expect(both).toContain('>Airport</button>')
    expect(both).not.toContain('tmap-final"')
    const empty: TrafficView = {
      ...view,
      status: { ...view.status, count: 0, age_s: null, error: 'ConnectTimeout', recorded: true, waiting: {} },
      targets: [],
      airports: []
    }
    const bare = renderToStaticMarkup(<TrafficMap view={empty} />)
    expect(bare).toContain('Saved feed')
    expect(bare).toContain('adsb.lol: ConnectTimeout')
    expect(bare).toContain('class="map-aircraft"')
  })
})

describe('what the traffic map draws under the aircraft', () => {
  const everything: TrafficView = { ...view, layers: { terrain: true, water: true, borders: true, airspace: true } }
  // The view is 50 miles wide around 47.45 north, 122.31 west: it touches these two tiles.
  const tiles: Record<string, KeptTile> = {
    '47,-123': {
      lat: 47,
      lon: -123,
      ground: { size: 256, image: 'data:image/png;base64,AAAA' },
      water: { size: 256, shapes: [[[47.3, -122.6, 47.3, -122.4, 47.5, -122.4]]] }
    },
    '47,-122': { lat: 47, lon: -122, ground: { size: 256, image: null }, water: { size: 256, shapes: 'sea' } },
    '10,10': { lat: 10, lon: 10, ground: { size: 64, image: 'data:image/png;base64,FAR' }, water: null }
  }
  const lines: MapLines = {
    type: 'map_lines',
    box: [47, -123.5, 48, -121.5],
    borders: [{ name: 'North Land', points: [47.5, -123, 47.5, -122] }],
    airspace: [
      { kind: 'B', name: 'Testfield', floor_ft: 0, ceiling_ft: 10000, points: [47.2, -122.6, 47.2, -122, 47.7, -122] },
      {
        kind: 'CTR',
        name: 'Small Zone',
        floor_ft: 1500,
        ceiling_ft: null,
        points: [47.4, -122.4, 47.4, -122.2, 47.5, -122.2]
      }
    ]
  }
  /** The switches as a person left them the last time the map was open. */
  const left = (layers: Record<string, boolean>): void => {
    vi.stubGlobal('localStorage', { getItem: () => JSON.stringify(layers), setItem: () => undefined })
  }
  const draw = (shown: TrafficView = everything): string =>
    renderToStaticMarkup(<TrafficMap view={shown} tiles={tiles} lines={lines} />)

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('draws the ground, the water, the borders and the cities, and leaves the airspace until asked', () => {
    const markup = draw()
    expect(markup.match(/<image class="tmap-ground"/g)).toHaveLength(1) // the tile of open sea has no picture
    expect(markup).toContain('href="data:image/png;base64,AAAA"')
    expect(markup).toContain('preserveAspectRatio="none"')
    expect(markup).not.toContain('base64,FAR') // a tile kept from elsewhere is not in view
    expect(markup.match(/class="tmap-water"/g)).toHaveLength(2)
    expect(markup).toContain('d="M0.4 -0.3L0.6 -0.3L0.6 -0.5Z"')
    expect(markup).toContain('d="M0 0H1V-1H0Z"')
    expect(markup.match(/class="tmap-border"/g)).toHaveLength(1)
    expect(markup).toContain('d="M0.5 -0.5L1.5 -0.5"')
    expect(markup).not.toContain('tmap-airspace')
    expect(markup).toContain('class="tmap-city"')
    expect(markup).toContain('>Seattle</text>')
    expect(markup).toContain('>Layers</button>')
    // Everything is under the aircraft: drawn before the first of them.
    const first = markup.indexOf('class="tmap-target ')
    for (const under of ['tmap-ground', 'tmap-water', 'tmap-border', 'tmap-city', 'tmap-ring']) {
      expect(markup.indexOf(under)).toBeGreaterThan(-1)
      expect(markup.indexOf(under)).toBeLessThan(first)
    }
    expect(markup.match(/class="tmap-target /g)).toHaveLength(8)
  })

  it('draws the airspace when it is switched on, and says what each outline is', () => {
    left({ airspace: true })
    const markup = draw()
    expect(markup).toContain('class="tmap-airspace tmap-airspace-b"')
    expect(markup).toContain('class="tmap-airspace tmap-airspace-ctr"')
    expect(markup).toContain('<title>Testfield, class B, surface to 10000 ft</title>')
    expect(markup).toContain('<title>Small Zone, control zone, 1500 ft to no upper limit</title>')
    expect(markup).toContain('d="M0.9 -0.2L1.5 -0.2L1.5 -0.7Z"')
  })

  it('draws no layer that is switched off', () => {
    left({ terrain: false, water: false, borders: false, airspace: false, cities: false })
    const markup = draw()
    for (const gone of ['tmap-ground', 'tmap-water', 'tmap-border', 'tmap-airspace', 'tmap-city', 'Seattle']) {
      expect(markup).not.toContain(gone)
    }
    expect(markup.match(/class="tmap-target /g)).toHaveLength(8)
    left({ terrain: false, cities: false })
    const some = draw()
    expect(some).not.toContain('tmap-ground')
    expect(some.match(/class="tmap-water"/g)).toHaveLength(2)
    expect(some).toContain('tmap-border')
  })

  it('draws only the cities where X-Plane has none of the files', () => {
    left({ airspace: true })
    for (const shown of [
      view,
      { ...view, layers: { terrain: false, water: false, borders: false, airspace: false } }
    ]) {
      const markup = draw(shown)
      for (const gone of ['tmap-ground', 'tmap-water', 'tmap-border', 'tmap-airspace'])
        expect(markup).not.toContain(gone)
      expect(markup).toContain('>Seattle</text>')
    }
  })

  it('is the map it was when it is given nothing to draw under the aircraft', () => {
    const markup = renderToStaticMarkup(<TrafficMap view={everything} />)
    for (const gone of ['tmap-ground', 'tmap-water', 'tmap-border', 'tmap-airspace']) expect(markup).not.toContain(gone)
    expect(markup.match(/class="tmap-target /g)).toHaveLength(8)
  })
})
