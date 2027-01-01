import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import type { ChartAirport, Charts, EngineState } from '../../shared/protocol'
import { chartGroups, chartSearch, cycleNote, findChart, noCharts } from './charts'
import { fromBase64 } from './pdf'
import { PlanDialog } from './PlanDialog'
import { initialStore, reduce } from './store'

const KDEN: ChartAirport = {
  ident: 'KDEN',
  role: 'Destination',
  name: 'DENVER INTL',
  us: true,
  charts: [
    { kind: 'airport', name: 'AIRPORT DIAGRAM', files: ['AD.PDF'] },
    { kind: 'arrival', name: 'AALLE FOUR (RNAV)', files: ['A.PDF', 'A_C.PDF'] },
    { kind: 'approach', name: 'ILS OR LOC RWY 16R', files: ['I16R.PDF'] },
    { kind: 'approach', name: 'ILS OR LOC RWY 34L', files: ['I34L.PDF'] }
  ],
  needed: [
    { chart: 1, note: 'The FAA’s chart is of AALLE4, the flight has AALLE3' },
    { chart: 2 },
    { note: 'No chart of X' }
  ]
}
const EGLL: ChartAirport = { ident: 'EGLL', role: 'Departure', name: '', us: false, charts: [], needed: [] }
const CHARTS: Charts = {
  type: 'charts',
  id: 'c1',
  cycle: '2612',
  current: true,
  sim_cycle: '2612',
  airports: [EGLL, KDEN]
}
const engine = (plan: object): EngineState => ({ plan }) as unknown as EngineState
const shown = (charts: Charts | null, plan: object = { origin: 'EGLL', destination: 'KDEN', charts: 'c1' }): string =>
  renderToStaticMarkup(
    <PlanDialog plan={null} engine={engine(plan)} now={0} tab="charts" charts={charts} onClose={() => {}} />
  )

describe('the FAA’s charts', () => {
  it('shows the charts the flight needs, with what is not quite right about one', () => {
    const page = shown(CHARTS)
    expect(page).toContain('AALLE FOUR (RNAV)')
    expect(page).toContain('the flight has AALLE3')
    expect(page).toContain('No chart of X')
    expect(page).toContain('ILS OR LOC RWY 16R')
    expect(page).not.toContain('ILS OR LOC RWY 34L') // of the airport, not of the flight
    expect(page).toContain('All 4 charts')
    expect(page).toContain('For flight simulation only')
  })

  it('says why an airport has none', () => {
    expect(shown(CHARTS)).toContain('Outside the United States')
    expect(noCharts({ ...KDEN, charts: [] })).toContain('no charts of this airport')
    expect(noCharts(KDEN)).toBeNull()
  })

  it('says what is wrong instead of loading for ever', () => {
    expect(shown(null)).toContain('Loading the charts')
    const refused = shown({ type: 'charts', error: 'No connection.' })
    expect(refused).toContain('No connection.')
    expect(refused).toContain('Try again')
  })

  it('opens for a plan with no briefing, and leaves the tab out where there are no charts', () => {
    expect(shown(CHARTS)).not.toContain('Weather')
    expect(shown(CHARTS)).toContain('EGLL → KDEN')
    const abroad = shown(null, { destination: 'LFPG', briefing: 'b' })
    expect(abroad).not.toContain('>Charts<')
    expect(abroad).toContain('Weather')
  })

  it('finds a chart by any part of its title', () => {
    expect(chartGroups(KDEN).map(([title]) => title)).toEqual(['Airport', 'Arrivals', 'Approaches'])
    expect(chartGroups(KDEN, ' rwy 34l ').flatMap(([, charts]) => charts.map((chart) => chart.name))).toEqual([
      'ILS OR LOC RWY 34L'
    ])
    expect(chartGroups(KDEN, 'nothing')).toEqual([])
  })

  it('finds an airport of the flight by its code, and a chart of it', () => {
    const KJAX: ChartAirport = { ...KDEN, ident: 'KJAX', role: 'Departure' }
    const search = (filter: string): [string[], string] => {
      const { airports, title } = chartSearch([KJAX, KDEN], filter)
      return [airports.map((airport) => airport.ident), title]
    }
    expect(search('kjax ')).toEqual([['KJAX'], ''])
    expect(search('JAX')).toEqual([['KJAX'], ''])
    expect(search('ils  KDEN rwy 16R')).toEqual([['KDEN'], 'ILS RWY 16R'])
    expect(search('rwy 16r')).toEqual([['KJAX', 'KDEN'], 'RWY 16R'])
    expect(search('KATL')).toEqual([['KJAX', 'KDEN'], 'KATL'])
    expect(search('')).toEqual([['KJAX', 'KDEN'], ''])
  })

  it('keeps the chart shown when the list comes again, and drops one that is gone', () => {
    const here = { ident: 'KDEN', name: 'ILS OR LOC RWY 16R', sheet: 0 }
    expect(findChart({ ...CHARTS, id: 'c2' }, here)?.files).toEqual(['I16R.PDF'])
    expect(findChart({ ...CHARTS, airports: [EGLL] }, here)).toBeNull()
    expect(findChart(null, here)).toBeNull()
  })

  it('names a cycle that is not the one everything else is on', () => {
    expect(cycleNote(CHARTS)).toBeNull()
    expect(cycleNote({ ...CHARTS, sim_cycle: '' })).toBeNull()
    expect(cycleNote({ ...CHARTS, sim_cycle: '2406' })).toContain('2406')
    expect(cycleNote({ ...CHARTS, current: false })).toContain('could not be downloaded')
  })

  it('keeps what the engine sends, and reads a file as it was', () => {
    const page = { type: 'chart_page' as const, file: 'A.PDF', pdf: btoa('%PDF-\u00ff') }
    const listed = reduce(initialStore, { type: 'message', message: CHARTS })
    const store = reduce(listed, { type: 'message', message: page })
    expect(store.charts).toBe(CHARTS)
    expect(store.chartPage).toBe(page)
    expect([...fromBase64(page.pdf)]).toEqual([37, 80, 68, 70, 45, 255])
  })
})
