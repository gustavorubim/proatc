import type { ChartAirport, ChartKind, Charts, FaaChart } from '../../shared/protocol'

export const KIND_TITLES: [ChartKind, string][] = [
  ['airport', 'Airport'],
  ['departure', 'Departures'],
  ['arrival', 'Arrivals'],
  ['approach', 'Approaches']
]

/** The chart shown: its airport and title, which stay the same when the list comes again. */
export interface Shown {
  ident: string
  name: string
  /** Which of its files. */
  sheet: number
}

export function findChart(charts: Charts | null, shown: Shown | null): FaaChart | null {
  const airport = shown && charts?.airports?.find((airport) => airport.ident === shown.ident)
  return (airport && airport.charts.find((chart) => chart.name === shown.name)) || null
}

/** An airport's charts by kind, those with the text looked for in their title. */
export function chartGroups(airport: ChartAirport, filter = ''): [string, FaaChart[]][] {
  const wanted = filter.trim().toUpperCase()
  return KIND_TITLES.map(([kind, title]): [string, FaaChart[]] => [
    title,
    airport.charts.filter((chart) => chart.kind === kind && chart.name.toUpperCase().includes(wanted))
  ]).filter(([, charts]) => charts.length > 0)
}

/** What is looked for: the airports of the flight the text names, by their code with or without the K, and the words
 * left, which are looked for in the titles. "KJAX" is all the charts of Jacksonville, "KJAX ILS" those of its ILS. */
export function chartSearch(airports: ChartAirport[], filter: string): { airports: ChartAirport[]; title: string } {
  const words = filter.trim().toUpperCase().split(/\s+/)
  const named = (airport: ChartAirport, word: string): boolean =>
    word === airport.ident || (airport.ident.length === 4 && `K${word}` === airport.ident)
  const wanted = airports.filter((airport) => words.some((word) => named(airport, word)))
  return {
    airports: wanted.length ? wanted : airports,
    title: words.filter((word) => !wanted.some((airport) => named(airport, word))).join(' ')
  }
}

/** What to say of the charts' cycle, when it is not the one everything else is on. */
export function cycleNote(charts: Charts): string | null {
  if (charts.current === false)
    return `The current charts could not be downloaded. These are of an earlier cycle${charts.cycle ? `, ${charts.cycle}` : ''}.`
  if (charts.sim_cycle && charts.cycle && charts.sim_cycle !== charts.cycle)
    return `The charts are of cycle ${charts.cycle} and the sim's navigation data of ${charts.sim_cycle}: a procedure can differ between them.`
  return null
}

/** Why an airport has no charts to show; null when it has some. */
export function noCharts(airport: ChartAirport): string | null {
  if (!airport.us) return 'Outside the United States: the FAA has no charts of it.'
  return airport.charts.length ? null : 'The FAA publishes no charts of this airport.'
}
