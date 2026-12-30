import { describe, expect, it } from 'vitest'
import type { EngineMessage, MapTile } from '../../shared/protocol'
import {
  askFor,
  filled,
  initialStore,
  MAX_CHATTER,
  MAX_LINES,
  MAX_MAP_TILES,
  reduce,
  stillOffered,
  withTile,
  type Store
} from './store'

function feed(messages: EngineMessage[], start: Store = initialStore): Store {
  return messages.reduce((store, message) => reduce(store, { type: 'message', message }), start)
}

describe('store', () => {
  it('builds the conversation with annotations on the right lines', () => {
    const store = feed([
      { type: 'pilot', text: 'Heathrow Ground, request taxi', source: 'clicked' },
      { type: 'understood', intent: 'request_taxi' },
      {
        type: 'atc',
        station: 'Heathrow Ground',
        text: 'Taxi to holding point runway two seven right',
        unprompted: false
      },
      { type: 'timings', listen: 0, think: 0.9, voice: 1.04, total: 1.94 },
      { type: 'silent' },
      { type: 'atis', airport: 'EGLL', mhz: '128.080', text: 'Heathrow information Kilo' },
      { type: 'info', text: 'nobody answers: no station in range on 123.450' },
      { type: 'error', text: 'OpenRouter returned 429' }
    ])
    expect(store.log.map((line) => [line.kind, line.who, line.meta])).toEqual([
      ['pilot', 'You', 'request taxi'],
      ['atc', 'Heathrow Ground', '1.9 s'],
      ['note', '', undefined],
      ['atis', 'EGLL ATIS 128.080', undefined],
      ['note', '', undefined],
      ['error', '', undefined]
    ])
    expect(store.lastInstruction).toEqual({
      station: 'Heathrow Ground',
      text: 'Taxi to holding point runway two seven right'
    })
    expect(new Set(store.log.map((line) => line.id)).size).toBe(6)
  })

  it('keeps the calls being made, and forgets them all when the engine has gone', () => {
    const calling = (store: Store): string[] => store.calling
    let store = reduce(initialStore, { type: 'clicked', label: 'Request taxi' })
    expect(calling(reduce(store, { type: 'clicked', label: 'Request taxi' }))).toEqual(['Request taxi'])
    expect(calling(reduce(store, { type: 'click_forgotten', label: 'Request taxi' }))).toEqual([])
    store = feed([{ type: 'calling', labels: ['Request taxi', 'Radio check'] }], store)
    expect(calling(store)).toEqual(['Request taxi', 'Radio check'])
    expect(calling(reduce(store, { type: 'link', link: 'closed' }))).toEqual([])
  })

  it('tracks transmit state, start-up progress and the link', () => {
    let store = feed([
      { type: 'status', text: 'Loading speech models (first run downloads the speech-to-text model)...' },
      { type: 'loading', percent: 55 },
      { type: 'status', text: 'Speech-to-text on CUDA.' },
      { type: 'tx', on: true }
    ])
    // What the engine is loading is for its log and the journal: the window has only the percentage.
    expect(store.loading.percent).toBe(55)
    expect(store.log).toEqual([])
    expect(store.transmitting).toBe(true)
    store = reduce(store, { type: 'link', link: 'open' })
    store = reduce(store, { type: 'fatal', text: 'The engine stopped.' })
    expect([store.link, store.fatal]).toEqual(['open', 'The engine stopped.'])
  })

  it("measures the first run's downloads from the engine's output, and says a failure of them", () => {
    let store = initialStore
    for (const line of [
      'Setting up the engine. The first run downloads Python and the speech libraries (about 2 GB).',
      'Downloading torch (300MiB)',
      'Downloading numpy (100MiB)',
      ' Downloaded numpy'
    ])
      store = reduce(store, { type: 'engine_log', line })
    expect(store.loading.percent).toBe(10) // a quarter of the set-up's share
    expect(store.log).toEqual([])
    store = reduce(store, { type: 'engine_log', line: 'error: Failed to download `torch==2.9.0`' })
    store = reduce(store, { type: 'engine_log', line: 'error: Failed to download `torch==2.9.0`' })
    expect(store.log.map((line) => [line.kind, line.text])).toEqual([
      ['error', 'error: Failed to download `torch==2.9.0`']
    ])
    store = reduce(store, { type: 'fatal', text: 'Engine setup failed (exit code 2).' })
    expect(store.fatal).toBe('Engine setup failed (exit code 2).')
  })

  it('shows the specific cause of a first-run build failure rather than just its headline', () => {
    const lines = [
      'error: Failed to build proatc',
      'cause: Failed to resolve requirements from build-system.requires',
      'hint: Packages were unavailable'
    ]
    let store = initialStore
    for (const line of [...lines, ...lines]) store = reduce(store, { type: 'engine_log', line })
    store = reduce(store, { type: 'fatal', text: 'Engine setup failed (exit code 2).' })
    expect(store.log.map((line) => line.text)).toEqual(lines)
  })

  it('shows a failed start of the engine as an error line, once', () => {
    const failure = 'Pro ATC could not start: model.bin did not download as published.'
    let store = feed([
      { type: 'loading', percent: 5 },
      { type: 'error', text: failure }
    ])
    expect(store.log.map((line) => line.kind)).toEqual(['error'])
    expect(store.loading.percent).toBe(5)
    // The engine prints it too: a window that was not connected yet hears it from there.
    store = reduce(store, { type: 'engine_log', line: failure })
    expect(store.log).toHaveLength(1)
    store = reduce(initialStore, { type: 'engine_log', line: failure })
    expect(store.log.map((line) => [line.kind, line.text])).toEqual([['error', failure]])
  })

  it('keeps only the most recent lines', () => {
    const many: EngineMessage[] = Array.from({ length: MAX_LINES + 20 }, (_, index) => ({
      type: 'info',
      text: `note ${index}`
    }))
    const store = feed(many)
    expect(store.log).toHaveLength(MAX_LINES)
    expect(store.log[0]!.text).toBe('note 20')
  })

  it('an annotation with no matching line changes nothing', () => {
    expect(feed([{ type: 'understood', intent: 'radio_check' }]).log).toEqual([])
  })

  it('shows the instructor, the copilot and a saved log', () => {
    const store = feed([
      { type: 'pilot', text: 'Taxi holding point two seven', source: 'copilot' },
      { type: 'coach', text: 'Taxi to the runway and stop before it.' },
      { type: 'log_saved', path: 'C:\\logs\\flight-1.txt' },
      { type: 'capture', active: true }
    ])
    expect(store.log.map((line) => [line.kind, line.who])).toEqual([
      ['pilot', 'Copilot'],
      ['coach', 'Instructor'],
      ['note', '']
    ])
    expect(store.savedLog).toBe('C:\\logs\\flight-1.txt')
  })

  it('shows other aircraft faintly, without replacing the last instruction', () => {
    const store = feed([
      { type: 'atc', station: 'Heathrow Tower', text: 'Speedbird 12, cleared to land', unprompted: false },
      {
        type: 'chatter',
        station: 'Heathrow Tower',
        callsign: 'Shamrock four five',
        said: 'Shamrock four five, line up and wait',
        answered: 'Line up and wait, Shamrock four five'
      }
    ])
    expect(store.log.map((line) => [line.kind, line.who])).toEqual([
      ['atc', 'Heathrow Tower'],
      ['chatter', 'Heathrow Tower']
    ])
    expect(store.log[1]?.reply).toEqual({ who: 'Shamrock four five', text: 'Line up and wait, Shamrock four five' })
    expect(store.lastInstruction?.text).toBe('Speedbird 12, cleared to land')
  })

  it('says who made a call that nobody answers', () => {
    // It was written as said by the station, with an empty line from the aircraft under it.
    const said = 'Truckee traffic, November one two three, left base runway two niner, Truckee'
    const { log } = feed([
      { type: 'chatter', station: 'Truckee Traffic', callsign: 'November one two three', said, answered: '' }
    ])
    expect(log).toHaveLength(1)
    expect(log[0]).toMatchObject({ who: 'November one two three', text: said, reply: undefined })
  })

  it("keeps the pilot's own conversation, however busy the frequency", () => {
    const own: EngineMessage = { type: 'atc', station: 'Heathrow Tower', text: 'Cleared to land', unprompted: false }
    const other = {
      type: 'chatter',
      station: 'Heathrow Tower',
      callsign: 'Shamrock',
      said: 'Go',
      answered: ''
    } as const
    const busy = Array.from({ length: MAX_LINES * 2 }, (_, index): EngineMessage => ({ ...other, said: `Go ${index}` }))
    const store = feed([own, ...busy, own])
    expect(store.log.filter((line) => line.kind === 'atc')).toHaveLength(2)
    expect(store.log.filter((line) => line.kind === 'chatter')).toHaveLength(MAX_CHATTER)
    expect(store.log.at(-2)?.text).toBe(`Go ${MAX_LINES * 2 - 1}`) // the last ones, in order
    expect(store.log.at(-1)?.kind).toBe('atc')
  })

  it('opens and closes the debrief, and asks another device for its pairing code', () => {
    const debrief = {
      type: 'debrief' as const,
      minutes: 42,
      transmissions: 18,
      controller_calls: 21,
      stations: ['Heathrow Ground'],
      readbacks: { given: 9, corrected: 1, missed: 0 },
      say_again: 0,
      findings: [{ time: '10:02:11', kind: 'readback', text: 'Readback corrected by the controller', said: '' }],
      score: 94,
      verdict: 'Good radio work, with a few things to tidy up.',
      health: [
        {
          time: '10:31:02',
          kind: 'handoff_missed',
          title: 'Hand-off not followed',
          text: 'Handed to Westfield Approach on 128.525, which was not tuned within two minutes.',
          detail: 'station: Eastland Center; frequency: 128.525'
        }
      ]
    }
    const open = feed([debrief])
    expect(open.debrief?.score).toBe(94)
    expect(open.debrief?.health[0]!.title).toBe('Hand-off not followed')
    expect(open.log).toHaveLength(0)
    expect(reduce(open, { type: 'close_debrief' }).debrief).toBeNull()

    expect(initialStore.pairing).toBe('no')
    const asked = reduce(initialStore, { type: 'pair', pairing: 'wrong' })
    expect(asked.pairing).toBe('wrong')
    expect(reduce(asked, { type: 'pair', pairing: 'no' }).pairing).toBe('no')
  })

  it('says why nobody answered a blind call', () => {
    const store = feed([
      { type: 'pilot', text: 'Santa Paula traffic, final runway two two', source: 'clicked' },
      { type: 'silent', text: 'No controller at Santa Paula: your call went out to other traffic on the frequency.' },
      { type: 'silent' }
    ])
    expect(store.log.map((line) => line.text).slice(1)).toEqual([
      'No controller at Santa Paula: your call went out to other traffic on the frequency.',
      'The controller stays silent.'
    ])
  })

  it('shows the proper call for what was typed, and keeps it for the entry box', () => {
    const worded = feed([
      {
        type: 'phrase',
        said: 'i want to go to the runway',
        text: 'Luton Ground, Golf Alfa Bravo, request taxi',
        intent: { intent: 'request_taxi' },
        note: ''
      }
    ])
    expect(worded.log.map((line) => [line.kind, line.text])).toEqual([
      ['coach', 'Say: “Luton Ground, Golf Alfa Bravo, request taxi”']
    ])
    expect(worded.phrase).toEqual({
      id: 1,
      text: 'Luton Ground, Golf Alfa Bravo, request taxi',
      intent: { intent: 'request_taxi' }
    })
    expect(worded.lastInstruction).toBeNull()
    const refused = feed(
      [{ type: 'phrase', said: 'pizza', text: '', intent: null, note: 'Ask the cabin crew.' }],
      worded
    )
    expect(refused.log[1]!.text).toBe('Ask the cabin crew.')
    expect(refused.phrase).toEqual({ id: 2, text: '', intent: null })
  })

  it('follows the sound check: one answer per question, and the verdict in the log', () => {
    expect(initialStore.soundCheck).toBeNull()
    const asking = feed([
      { type: 'sound_check', state: 'running', step: 1, total: 5, title: 'The first radio', text: 'Speaking…' },
      {
        type: 'sound_check',
        state: 'question',
        step: 1,
        total: 5,
        title: 'The first radio',
        text: 'Played on Desk speakers',
        question: 'Did you hear the controller?'
      }
    ])
    expect(asking.soundCheck?.state).toBe('question')
    expect(asking.log).toEqual([]) // the prompts are not part of the radio log
    const answered = reduce(asking, { type: 'sound_check_answered' })
    expect(answered.soundCheck?.state).toBe('running')
    expect(answered.soundCheck?.question).toBeUndefined()
    expect(reduce(answered, { type: 'sound_check_answered' })).toBe(answered) // a second click answers nothing
    expect(reduce(answered, { type: 'close_sound_check' })).toBe(answered) // it cannot be closed while it runs

    const done = feed(
      [
        {
          type: 'sound_check',
          state: 'done',
          verdict: 'Sound check found 1 problem: the microphone heard nothing.',
          steps: [{ title: 'The microphone', text: 'It heard nothing.', answer: true, problems: ['silent'] }]
        }
      ],
      answered
    )
    expect(done.log.map((line) => [line.kind, line.text])).toEqual([
      ['note', 'Sound check found 1 problem: the microphone heard nothing.']
    ])
    expect(reduce(done, { type: 'close_sound_check' }).soundCheck).toBeNull()

    const refused = feed([{ type: 'sound_check', state: 'refused', text: 'It would talk over your flight.' }])
    expect(refused.soundCheck?.text).toBe('It would talk over your flight.')
    expect(refused.log).toEqual([])
    expect(reduce(refused, { type: 'close_sound_check' }).soundCheck).toBeNull()
  })

  it('keeps the problem report to show it and the issue link', () => {
    expect(initialStore.report).toBeNull()
    const saved = feed([
      { type: 'report_saved', path: '/data/logs/reports/proatc-report-20261117-120000.zip', issue: 'https://x/new' }
    ])
    expect(saved.report).toEqual({
      path: '/data/logs/reports/proatc-report-20261117-120000.zip',
      issue: 'https://x/new'
    })
    expect(saved.log[0]!.text).toBe('Problem report saved: /data/logs/reports/proatc-report-20261117-120000.zip')
    expect(reduce(saved, { type: 'close_report' }).report).toBeNull()
  })

  it('keeps the review of a flight, and its anonymous copy until another flight is picked', () => {
    const review = {
      type: 'flight_review' as const,
      journal: 'session-20261117-100000.jsonl',
      started: '2026-11-17 10:00',
      origin: 'EGXX',
      destination: 'LFXX',
      minutes: 62,
      airborne_minutes: 48,
      calls: 31,
      findings: [
        { time: '10:42:30', kind: 'far_tower', title: 'Sent to the tower far too early', text: 'Sent.', detail: '' }
      ],
      flights: []
    }
    expect(initialStore.review).toBeNull()
    const shown = feed([review])
    expect(shown.review?.findings[0]!.kind).toBe('far_tower')
    const shared = feed(
      [{ type: 'flight_shared', path: '/data/logs/shared/proatc-flight.zip', issue: 'https://x/new' }],
      shown
    )
    expect(shared.shared).toEqual({ path: '/data/logs/shared/proatc-flight.zip', issue: 'https://x/new' })
    expect(shared.log[0]!.text).toBe('Anonymous copy of the flight saved: /data/logs/shared/proatc-flight.zip')
    // The same flight reviewed again keeps its copy; another flight has none yet.
    expect(feed([review], shared).shared).not.toBeNull()
    expect(feed([{ ...review, journal: 'session-20261116-090000.jsonl' }], shared).shared).toBeNull()
    const closed = reduce(shared, { type: 'close_review' })
    expect(closed.review).toBeNull()
    expect(closed.shared).toBeNull()
  })

  it('fills the destination into a suggested call', () => {
    const clearance = {
      label: 'Request IFR clearance…',
      text: 'Delivery, request I F R clearance to {destination}',
      intent: { intent: 'request_clearance' },
      needs: 'destination' as const
    }
    expect(filled(clearance, ' Paris ')).toEqual({
      text: 'Delivery, request I F R clearance to Paris',
      intent: { intent: 'request_clearance', destination: 'Paris' }
    })
    expect(askFor(clearance).label).toBe('Destination for the clearance request')
    expect(askFor({ ...clearance, intent: { intent: 'request_diversion' } }).label).toBe('Airport to divert to')
  })

  it('fills a waypoint or a route into a suggested call, in capitals', () => {
    const direct = {
      label: 'Direct to…',
      text: 'N123AB, request direct {fix}',
      intent: { intent: 'request_direct' },
      needs: 'fix' as const
    }
    expect(filled(direct, 'bibax ')).toEqual({
      text: 'N123AB, request direct BIBAX',
      intent: { intent: 'request_direct', fix: 'BIBAX' }
    })
    const route = { ...direct, text: 'reroute via {route}', needs: 'route' as const }
    expect(filled(route, 'bibax j45 romok').intent).toMatchObject({ route: 'BIBAX J45 ROMOK' })
    expect(askFor(direct).label).not.toBe(askFor(route).label)
  })

  it('keeps asking for the destination only while the call that needs it is offered', () => {
    const asked = {
      label: 'Request IFR clearance…',
      text: 'Delivery, N123AB, request I F R clearance to {destination}',
      intent: { intent: 'request_clearance', flight_rules: 'IFR' },
      needs: 'destination' as const
    }
    const radioCheck = {
      label: 'Radio check',
      text: 'Delivery, N123AB, radio check',
      intent: { intent: 'radio_check' }
    }
    expect(
      stillOffered(asked, [
        { ...asked, text: 'Delivery, N123AB, information B, request I F R clearance to {destination}' },
        radioCheck
      ])
    ).toBe(true)
    // the flight plan arrived: the request names its destination and needs nothing
    const named = {
      ...asked,
      label: 'Request IFR clearance',
      text: 'Delivery, N123AB, request I F R clearance to KMIA'
    }
    delete (named as { needs?: string }).needs
    expect(stillOffered(asked, [named, radioCheck])).toBe(false)
    // the clearance was given: on Ground, push and start
    expect(
      stillOffered(asked, [{ label: 'Request push and start', text: 'push', intent: { intent: 'request_pushback' } }])
    ).toBe(false)
    expect(stillOffered(asked, undefined)).toBe(true)
  })
})

describe("the traffic map's background, as kept", () => {
  const tile = (over: Partial<MapTile>): MapTile => ({
    type: 'map_tile',
    lat: 53,
    lon: -2,
    size: 256,
    terrain: true,
    image: 'data:image/png;base64,AAAA',
    water: [[[53.2, -1.8, 53.2, -1.6, 53.4, -1.6]]],
    ...over
  })

  it('keeps a tile by its corner, each part with the size it was made for', () => {
    const store = feed([tile({}), tile({ lat: 40, lon: -30, image: null, water: 'sea' })])
    expect(Object.keys(store.mapTiles)).toEqual(['53,-2', '40,-30'])
    expect(store.mapTiles['53,-2']).toEqual({
      lat: 53,
      lon: -2,
      ground: { size: 256, image: 'data:image/png;base64,AAAA' },
      water: { size: 256, shapes: [[[53.2, -1.8, 53.2, -1.6, 53.4, -1.6]]] }
    })
    expect(store.mapTiles['40,-30']).toEqual({
      lat: 40,
      lon: -30,
      ground: { size: 256, image: null }, // asked for, and there is none: open sea
      water: { size: 256, shapes: 'sea' }
    })
    expect(store.log).toEqual([]) // nothing of it is said in the conversation
  })

  it('keeps what a tile had of the layer an answer does not hold', () => {
    const first = feed([tile({})])
    const water = feed([tile({ size: 512, terrain: false, image: null, water: [] })], first)
    expect(water.mapTiles['53,-2']!.ground).toEqual({ size: 256, image: 'data:image/png;base64,AAAA' })
    expect(water.mapTiles['53,-2']!.water).toEqual({ size: 512, shapes: [] })
    const ground = feed([tile({ size: 64, image: 'data:image/png;base64,BBBB', water: null })], water)
    expect(ground.mapTiles['53,-2']!.ground).toEqual({ size: 64, image: 'data:image/png;base64,BBBB' })
    expect(ground.mapTiles['53,-2']!.water).toBe(water.mapTiles['53,-2']!.water) // the same: its path is not made again
    const only = feed([tile({ lat: 1, lon: 1, terrain: false, image: null })])
    expect(only.mapTiles['1,1']!.ground).toBeNull() // not asked for yet
  })

  it('keeps only so many tiles, the newest', () => {
    let tiles = {}
    for (let lon = 0; lon < MAX_MAP_TILES + 5; lon += 1) tiles = withTile(tiles, tile({ lat: 0, lon }))
    expect(Object.keys(tiles)).toHaveLength(MAX_MAP_TILES)
    expect(Object.keys(tiles)[0]).toBe('0,5')
    expect(Object.keys(tiles).at(-1)).toBe(`0,${MAX_MAP_TILES + 4}`)
    tiles = withTile(tiles, tile({ lat: 0, lon: 5, size: 512 })) // sent again: it is the newest now
    expect(Object.keys(tiles)).toHaveLength(MAX_MAP_TILES)
    expect(Object.keys(tiles).at(-1)).toBe('0,5')
    expect(Object.keys(withTile(tiles, tile({ lat: 9, lon: 9 })))[0]).toBe('0,7')
  })

  it('keeps the borders and the airspace sent last', () => {
    const lines = (south: number): EngineMessage => ({
      type: 'map_lines',
      box: [south, -4, south + 2, 1],
      borders: [{ name: 'North Land', points: [54.5, -3, 54.5, -1.5] }],
      airspace: null
    })
    expect(initialStore.mapLines).toBeNull()
    expect(feed([lines(52), lines(53)]).mapLines).toEqual(lines(53))
  })

  it('keeps the controllers heard from, with the frequency when it is the tuned one, until a new flight', () => {
    const tuned = (callsign: string, mhz: string) =>
      ({
        type: 'state',
        radio: { mhz, station: { callsign, kind: 'ground', airport: 'EGLL', distance_nm: 1 } }
      }) as never
    const store = feed([
      tuned('Heathrow Delivery', '121.980'),
      { type: 'atc', station: 'Heathrow Delivery', text: 'Cleared to Paris', unprompted: false },
      { type: 'atc', station: 'Heathrow Delivery', text: 'Readback correct', unprompted: false },
      tuned('Heathrow Ground', '121.705'),
      { type: 'atc', station: 'Heathrow Ground', text: 'Taxi to holding point', unprompted: false },
      // Other aircraft and the ATIS are heard, not spoken to; a call from a controller not tuned has no frequency.
      { type: 'chatter', station: 'Heathrow Ground', callsign: 'Speedbird 12', said: 'Taxi', answered: 'Taxi' },
      { type: 'atis', airport: 'EGLL', mhz: '128.080', text: 'Heathrow information Kilo' },
      { type: 'atc', station: 'London Control', text: 'Datalink message', unprompted: true }
    ])
    expect(store.contacts).toEqual([
      { station: 'Heathrow Delivery', mhz: '121.980' },
      { station: 'Heathrow Ground', mhz: '121.705' },
      { station: 'London Control', mhz: null }
    ])
    const again = feed([{ type: 'info', text: 'New flight: clearances and contacts cleared.' }], store)
    expect(again.contacts).toEqual([])
    expect(store.lastInstruction).not.toBeNull()
    expect(again.lastInstruction).toBeNull() // the "Now" line was the last flight's
    expect(feed([{ type: 'info', text: 'COM1 tuned to 119.450' }], store).contacts).toHaveLength(3)
  })
})

describe('a connection made again', () => {
  it('starts the conversation anew: the engine sends it from the start', () => {
    const said: EngineMessage[] = [{ type: 'info', text: 'nobody answers' }]
    const engine = { ...initialStore, engine: {} as Store['engine'] }
    const before = feed(said, engine)
    expect(before.log).toHaveLength(1)
    const again = feed(said, reduce(before, { type: 'link', link: 'open' }))
    expect(again.log).toHaveLength(1)
  })

  it('keeps what a first connection found there', () => {
    const before = feed([{ type: 'error', text: 'error: Failed to download' }])
    expect(reduce(before, { type: 'link', link: 'open' }).log).toHaveLength(1)
  })
})

describe('the X-Plane folder and the key', () => {
  it('asks for the folder, says why one was not taken, and stops asking', () => {
    const wanted = feed([{ type: 'xplane_folder', wanted: true }])
    expect(wanted.folderWanted).toBe(true)
    const refused = feed([{ type: 'error', text: 'X-Plane 12 is not in C:\\' }], wanted)
    expect(refused.folderProblem).toContain('is not in')
    const found = feed([{ type: 'xplane_folder', wanted: false }], refused)
    expect([found.folderWanted, found.folderProblem]).toEqual([false, null])
  })

  it('keeps what became of the key until it is read', () => {
    const checked = feed([{ type: 'key_checked', saved: false, works: false, text: 'OpenRouter does not know it' }])
    expect(checked.keyChecked?.saved).toBe(false)
    expect(reduce(checked, { type: 'forget_key_check' }).keyChecked).toBeNull()
  })
})
