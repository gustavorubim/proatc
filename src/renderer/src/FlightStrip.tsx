import type { EngineState } from '../../shared/protocol'
import { formatLevel } from './layout'
import { approachLabel } from './status'

/** The cells of the strip: the flight's own, then what the plan and the clearances have given so far. */
export function stripCells(engine: EngineState | null): { label: string; value: string }[] {
  const flight = engine?.flight
  const plan = engine?.plan
  const destination = plan?.destination ?? flight?.destination
  const cleared = flight?.cleared_altitude_ft
    ? (flight.cleared_level ?? formatLevel(flight.cleared_altitude_ft))
    : undefined
  const cells: [string, string | undefined, boolean][] = [
    ['Callsign', engine?.aircraft?.callsign || engine?.callsign_set, true],
    ['Type', engine?.aircraft?.aircraft_type, true],
    ['From', plan?.origin, false],
    ['To', destination, false],
    ['SID', flight?.sid, false],
    ['Cleared', cleared, true],
    ['Squawk', flight?.assigned_squawk, true],
    ['Runway', flight?.assigned_runway, true],
    ['STAR', flight?.star, false],
    [
      'Approach',
      flight?.approach ? `${approachLabel(flight.approach)}${flight.approach_cleared ? '' : ' (expect)'}` : undefined,
      false
    ],
    ['Next', flight?.next_frequency, false],
    ['Cruise', plan?.cruise_ft ? formatLevel(plan.cruise_ft) : undefined, false]
  ]
  // The flight's own cells are always there, with a dash until they are known; the others once they are.
  return cells.filter(([, value, always]) => always || value).map(([label, value]) => ({ label, value: value || '—' }))
}

/** What the flight must not miss, said at the head of the strip. */
export function stripAlert(engine: EngineState | null): string {
  const flight = engine?.flight
  if (flight?.emergency) return flight.emergency.toUpperCase()
  if (flight?.radio_failure) return 'RADIO FAILURE'
  if (flight?.hold_short) return `HOLD SHORT ${flight.hold_short}`
  if (flight?.holding_for_traffic) return 'HELD FOR TRAFFIC'
  if (flight?.holding) return `HOLD ${flight.holding}`
  if (flight?.minimum_fuel) return 'MINIMUM FUEL'
  return ''
}

/** The flight as a controller's strip, across the top of the window. */
export function FlightStrip({ engine }: { engine: EngineState | null }) {
  const alert = stripAlert(engine)
  return (
    <section className="fstrip" aria-label="Your flight">
      <div className={alert ? 'fstrip-head alert' : 'fstrip-head'}>
        <label>{engine?.flight?.phase ?? 'no flight'}</label>
        <span>{alert || (engine?.flight?.flight_rules ?? '—')}</span>
      </div>
      {stripCells(engine).map((cell) => (
        <div key={cell.label} className="fstrip-cell">
          <label>{cell.label}</label>
          <span>{cell.value}</span>
        </div>
      ))}
    </section>
  )
}
