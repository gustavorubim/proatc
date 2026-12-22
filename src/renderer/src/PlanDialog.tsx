import { useEffect, useRef, useState } from 'react'
import type { Briefing, BriefingAirport, ChartPage, Charts, Command, EngineState } from '../../shared/protocol'
import { formatLevel } from './layout'
import { PlanCharts } from './PlanCharts'
import {
  amount,
  duration,
  flightRows,
  fuelRows,
  nextPoint,
  planAge,
  planChanged,
  type Row,
  timeRows,
  weightRows,
  wind,
  zulu
} from './plan'

export type PlanTab = 'overview' | 'route' | 'weather' | 'charts'

const TABS: [PlanTab, string][] = [
  ['overview', 'Overview'],
  ['route', 'Route'],
  ['weather', 'Weather'],
  ['charts', 'Charts']
]

function Rows({ title, rows }: { title: string; rows: Row[] }) {
  if (!rows.length) return null
  return (
    <section className="ofp-card">
      <h3>{title}</h3>
      <dl>
        {rows.map(([label, value, note]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd className="mono">
              {value}
              {note && <small>{note}</small>}
            </dd>
          </div>
        ))}
      </dl>
    </section>
  )
}

function Overview({ plan }: { plan: Briefing }) {
  return (
    <>
      <div className="ofp-cards">
        <Rows title="Flight" rows={flightRows(plan)} />
        <Rows title="Times" rows={timeRows(plan)} />
        <Rows title="Fuel" rows={fuelRows(plan)} />
        <Rows title="Weights" rows={weightRows(plan)} />
      </div>
      {(plan.alternates ?? []).map((alternate) => (
        <section key={alternate.ident} className="ofp-card ofp-alternate">
          <h3>Alternate</h3>
          <div>
            <strong className="mono">{alternate.ident}</strong> {alternate.name}
          </div>
          <div className="mono muted">
            {[
              alternate.distance_nm === undefined ? '' : `${alternate.distance_nm} NM`,
              alternate.level_ft ? formatLevel(alternate.level_ft) : '',
              duration(alternate.time_s),
              amount(alternate.fuel, plan.units)
            ]
              .filter(Boolean)
              .join(' · ')}
          </div>
          {alternate.route && <div className="mono ofp-text">{alternate.route}</div>}
        </section>
      ))}
      {plan.remarks && (
        <section className="ofp-card">
          <h3>Remarks</h3>
          <div className="mono ofp-text">{plan.remarks}</div>
        </section>
      )}
    </>
  )
}

function Route({ plan, engine }: { plan: Briefing; engine: EngineState | null }) {
  const next = nextPoint(plan, engine)
  const row = useRef<HTMLTableRowElement | null>(null)
  useEffect(() => {
    row.current?.scrollIntoView({ block: 'center' })
  }, [next])
  const points = plan.points ?? []
  return (
    <>
      {plan.route && <div className="mono ofp-route">{plan.route}</div>}
      {points.length > 0 && (
        <table className="ofp-log">
          <thead>
            <tr>
              <th>Waypoint</th>
              <th>Via</th>
              <th className="figure">Level</th>
              <th className="figure">Track</th>
              <th className="figure">NM</th>
              <th className="figure">Wind</th>
              <th className="figure">Time</th>
              <th className="figure">Fuel left</th>
            </tr>
          </thead>
          <tbody>
            {points.map((point, index) => (
              <tr
                key={index}
                ref={index === next ? row : undefined}
                className={index === next ? 'next' : index < next ? 'behind' : undefined}
                title={point.name}
              >
                <td>{point.ident}</td>
                <td>{point.via}</td>
                <td className="figure">{point.altitude_ft === undefined ? '' : formatLevel(point.altitude_ft)}</td>
                <td className="figure">
                  {point.track === undefined ? '' : `${String(point.track).padStart(3, '0')}°`}
                </td>
                <td className="figure">{point.distance_nm}</td>
                <td className="figure">{wind(point)}</td>
                <td className="figure">{duration(point.time_s)}</td>
                <td className="figure">{amount(point.fuel, '')}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </>
  )
}

function AirportWeather({ label, airport }: { label: string; airport: BriefingAirport }) {
  if (!airport.metar && !airport.taf) return null
  return (
    <section className="ofp-card">
      <h3>
        {label} · {airport.ident}
      </h3>
      {airport.metar && <div className="mono ofp-text">{airport.metar}</div>}
      {airport.taf && <div className="mono ofp-text ofp-taf">{airport.taf}</div>}
    </section>
  )
}

function Weather({ plan }: { plan: Briefing }) {
  const airports: [string, BriefingAirport][] = [
    ['Departure', plan.origin],
    ['Destination', plan.destination],
    ...(plan.alternates ?? []).map((alternate): [string, BriefingAirport] => ['Alternate', alternate])
  ]
  const some = airports.some(([, airport]) => airport.metar || airport.taf)
  return (
    <>
      <p>
        {some
          ? `As it was when the plan was made${plan.made ? `, ${zulu(plan.made)}` : ''}. The controllers go by the weather in the sim.`
          : 'The plan came without weather reports.'}
      </p>
      {airports.map(([label, airport]) => (
        <AirportWeather key={`${label}${airport.ident}`} label={label} airport={airport} />
      ))}
    </>
  )
}

function end(airport: BriefingAirport): string {
  return airport.runway ? `${airport.ident} / ${airport.runway}` : (airport.ident ?? '')
}

/** The flight plan to read during the flight: what SimBrief worked out, and the FAA's charts. Nothing in it changes the
 * flight. A plan typed in has no briefing, and one outside the United States no charts: those tabs are left out. */
export function PlanDialog({
  plan,
  engine,
  now,
  tab: first = 'overview',
  charts = null,
  chartPage = null,
  connected = false,
  send = () => undefined,
  onClose
}: {
  /** null: asked for, and not here yet. */
  plan: Briefing | null
  engine: EngineState | null
  now: number
  tab?: PlanTab
  charts?: Charts | null
  chartPage?: ChartPage | null
  connected?: boolean
  send?: (command: Command) => void
  onClose: () => void
}) {
  const [chosen, setTab] = useState<PlanTab>(first)
  const chartsId = engine?.plan?.charts ?? ''
  const briefed = Boolean(plan || engine?.plan?.briefing)
  const tabs = TABS.filter(([name]) => (name === 'charts' ? chartsId !== '' : briefed || !chartsId))
  const tab = tabs.some(([name]) => name === chosen) ? chosen : tabs[0][0]
  const notes = plan ? [planChanged(plan, engine), planAge(plan, now)].filter(Boolean) : []
  return (
    <div className="scrim" onClick={onClose}>
      <div className="dialog ofp-dialog" onClick={(event) => event.stopPropagation()}>
        <div className="settings-head">
          <h2>
            {plan
              ? `${end(plan.origin)} → ${end(plan.destination)}`
              : [engine?.plan?.origin, engine?.plan?.destination].filter(Boolean).join(' → ') || 'Flight plan'}
          </h2>
          {plan?.callsign && <span className="chip">{plan.callsign}</span>}
          {plan?.airac && <span className="chip">AIRAC {plan.airac}</span>}
          <button className="ghost" onClick={onClose}>
            Done
          </button>
        </div>
        <div className="ofp-tabs" role="tablist">
          {tabs.map(([name, label]) => (
            <button key={name} role="tab" aria-selected={tab === name} onClick={() => setTab(name)}>
              {label}
            </button>
          ))}
        </div>
        <div className={`ofp-body${tab === 'charts' ? ' ofp-charts' : ''}`}>
          {(tab === 'charts' ? [] : notes).map((note) => (
            <div key={note} className="plan-warning" role="note">
              {note}
            </div>
          ))}
          {tab === 'charts' && (
            <PlanCharts chartsId={chartsId} charts={charts} page={chartPage} connected={connected} send={send} />
          )}
          {!plan && tab !== 'charts' && <p>Loading the plan…</p>}
          {plan && tab === 'overview' && <Overview plan={plan} />}
          {plan && tab === 'route' && <Route plan={plan} engine={engine} />}
          {plan && tab === 'weather' && <Weather plan={plan} />}
        </div>
      </div>
    </div>
  )
}
