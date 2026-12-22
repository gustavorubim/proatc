import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import type { Briefing, EngineState } from '../../shared/protocol'
import {
  cruiseLevels,
  duration,
  fuelRows,
  nextPoint,
  planAge,
  planChanged,
  timeRows,
  windComponent,
  zulu
} from './plan'
import { PlanDialog, type PlanTab } from './PlanDialog'
import { initialStore, reduce } from './store'

const MADE = 1797333151 // 2026-12-15 11:12:31Z

const PLAN: Briefing = {
  type: 'briefing',
  id: 'a1',
  units: 'kg',
  callsign: 'BAW123',
  route: 'ALFAX UL9 BRAVO',
  origin: { ident: 'EGXX', name: 'WESTFIELD', runway: '27', metar: 'EGXX 151120Z 25009KT 9999 Q1013', taf: 'TAF EGXX' },
  destination: { ident: 'LFXX', name: 'EASTFIELD', runway: '09L' },
  alternates: [
    { ident: 'EGYY', name: 'NORTHFIELD', distance_nm: 185, level_ft: 26000, time_s: 2762, fuel: 8163, route: 'DCT' }
  ],
  points: [
    { ident: 'ALFAX', via: 'ALFA1W', stage: 'CLB', altitude_ft: 6100, distance_nm: 12, time_s: 240, fuel: 11200 },
    {
      ident: 'BRAVO',
      name: 'BRAVO POINT',
      via: 'UL9',
      altitude_ft: 36000,
      track: 87,
      wind_dir: 5,
      wind_kt: 45,
      time_s: 1500,
      fuel: 9800
    }
  ],
  times: { out: 1797338700, off: 1797339900, on: 1797369348, in: 1797370248, airborne_s: 29448, block_s: 31548 },
  fuel: { trip: 93969, reserve: 4561, etops: 0, extra: 0, ramp: 110510 },
  weights: { passengers: 0, zfw: 325768, max_zfw: 369000 },
  cruise: {
    steps: [
      { from: 'EGXX', level_ft: 36000 },
      { from: 'BRAVO', level_ft: 38000 }
    ],
    mach: 0.8,
    wind_component_kt: -64
  },
  made: MADE,
  airac: '2612'
}

const NOW = (MADE + 3600) * 1000
const shown = (tab: PlanTab, plan: Briefing | null = PLAN, engine: EngineState | null = null): string =>
  renderToStaticMarkup(<PlanDialog plan={plan} engine={engine} now={NOW} tab={tab} onClose={() => {}} />)
const flying = (to: string, destination = 'LFXX'): EngineState =>
  ({ plan: { destination }, traffic: { route: { to } } }) as unknown as EngineState

describe('the flight plan’s briefing', () => {
  it('writes times, durations and winds as pilots do', () => {
    expect(zulu(1797338700)).toBe('12:45Z')
    expect(duration(29448)).toBe('8:11')
    expect(duration(3599)).toBe('1:00') // never "0:60"
    expect(windComponent(-64)).toBe('64 kt headwind')
    expect(windComponent(12)).toBe('12 kt tailwind')
    expect(cruiseLevels(PLAN.cruise)).toBe('FL360, FL380 from BRAVO')
    expect(cruiseLevels({ level_ft: 8000 })).toBe('8,000 ft')
    expect([zulu(undefined), duration(undefined), windComponent(undefined), cruiseLevels(undefined)]).toEqual([
      '',
      '',
      '',
      ''
    ])
  })

  it('shows the times, the fuel in the plan’s own unit, the weights and the alternate', () => {
    const html = shown('overview')
    expect(html).toContain('EGXX / 27 → LFXX / 09L')
    expect(html).toContain('BAW123')
    expect(html).toContain('110,510 kg')
    expect(html).toContain('max 369,000')
    expect(html).toContain('EGYY')
    expect(html).toContain('185 NM · FL260 · 0:46 · 8,163 kg')
    expect(html).not.toContain('ETOPS') // none on this flight
  })

  it('leaves out what the briefing does not say, and never shows a missing figure as a number', () => {
    const bare: Briefing = {
      type: 'briefing',
      id: 'b',
      units: '',
      callsign: '',
      route: '',
      origin: { ident: 'EGXX' },
      destination: { ident: 'LFXX' },
      times: { out: 1797338700 }
    }
    for (const tab of ['overview', 'route', 'weather'] as const) {
      const html = shown(tab, bare)
      expect(html).toContain('EGXX → LFXX')
      expect(html).not.toMatch(/undefined|NaN|null/)
    }
    expect(fuelRows(bare)).toEqual([])
    expect(timeRows(bare)).toEqual([['Off blocks', '12:45Z']])
    expect(shown('weather', bare)).toContain('The plan came without weather reports.')
  })

  it('lists the waypoints and marks the one being flown to', () => {
    const html = shown('route', PLAN, flying('BRAVO'))
    expect(html).toContain('ALFAX UL9 BRAVO')
    expect(html).toMatch(/class="behind"[^>]*><td>ALFAX/)
    expect(html).toMatch(/class="next"[^>]*><td>BRAVO/)
    expect(html).toContain('005/045')
    expect(html).toContain('087°')
    expect(nextPoint(PLAN, flying(''))).toBe(-1)
    expect(nextPoint(PLAN, flying('ELSEWHERE'))).toBe(-1) // vectored, or on a procedure not in the plan
    expect(shown('route')).not.toMatch(/class="(next|behind)"/) // not flying: nothing is marked
  })

  it('gives the weather with when it is from, and says the controllers go by the sim’s', () => {
    const html = shown('weather')
    expect(html).toContain('EGXX 151120Z 25009KT 9999 Q1013')
    expect(html).toContain('TAF EGXX')
    expect(html).toContain('11:12Z')
    expect(html).toContain('The controllers go by the weather in the sim')
  })

  it('says when the plan is old, and when the flight now goes elsewhere', () => {
    expect(planAge(PLAN, NOW)).toBe('')
    expect(planAge(PLAN, (MADE + 20 * 3600) * 1000)).toContain('20 hours ago')
    expect(planAge(PLAN, (MADE + 5 * 86400) * 1000)).toContain('5 days ago')
    expect(planChanged(PLAN, flying('', 'LFXX'))).toBe('')
    expect(planChanged(PLAN, flying('', 'EGYY'))).toContain('now goes to EGYY')
    expect(planChanged(PLAN, null)).toBe('')
  })

  it('waits for the plan, and keeps the one the engine sends', () => {
    expect(shown('overview', null)).toContain('Loading the plan')
    expect(reduce(initialStore, { type: 'message', message: PLAN }).briefing?.id).toBe('a1')
  })
})
