// The flight plan's briefing (src/proatc/briefing.py) in the words and figures the window shows.

import type { Briefing, BriefingPoint, EngineState } from '../../shared/protocol'
import { formatLevel } from './layout'

/** "17:05Z" from a Unix time. */
export function zulu(time: number | undefined): string {
  return time === undefined ? '' : `${new Date(time * 1000).toISOString().slice(11, 16)}Z`
}

/** "8:24" from seconds. */
export function duration(seconds: number | undefined): string {
  if (seconds === undefined) return ''
  const minutes = Math.round(seconds / 60)
  return `${Math.floor(minutes / 60)}:${String(minutes % 60).padStart(2, '0')}`
}

export function amount(value: number | undefined, units: string): string {
  return value === undefined ? '' : `${value.toLocaleString('en-US')}${units ? ` ${units}` : ''}`
}

/** "12 kt headwind": SimBrief writes a headwind as a minus. */
export function windComponent(knots: number | undefined): string {
  if (knots === undefined) return ''
  return knots === 0 ? 'none' : `${Math.abs(knots)} kt ${knots < 0 ? 'headwind' : 'tailwind'}`
}

/** "FL360, FL380 from DAG": the cruise with its steps. */
export function cruiseLevels(cruise: Briefing['cruise']): string {
  const steps = cruise?.steps ?? []
  if (!steps.length) return cruise?.level_ft ? formatLevel(cruise.level_ft) : ''
  return steps.map((step, index) => formatLevel(step.level_ft) + (index ? ` from ${step.from}` : '')).join(', ')
}

/** Wind as pilots write it: "270/045". */
export function wind(point: BriefingPoint): string {
  if (point.wind_dir === undefined || point.wind_kt === undefined) return ''
  return `${String(point.wind_dir).padStart(3, '0')}/${String(point.wind_kt).padStart(3, '0')}`
}

export type Row = [label: string, value: string, note?: string]

/** The rows that have something to say. */
function said(rows: Row[]): Row[] {
  return rows.filter((row) => row[1] !== '')
}

export function flightRows(plan: Briefing): Row[] {
  const { cruise, aircraft } = plan
  return said([
    ['Aircraft', [aircraft?.name || aircraft?.type, aircraft?.registration].filter(Boolean).join(' · ')],
    ['Cruise', cruiseLevels(cruise)],
    ['Speed', cruise?.mach ? `M${cruise.mach.toFixed(2)}` : cruise?.tas_kt ? `${cruise.tas_kt} kt` : ''],
    ['Cost index', cruise?.cost_index === undefined ? '' : String(cruise.cost_index)],
    ['Distance', cruise?.distance_nm ? `${cruise.distance_nm.toLocaleString('en-US')} NM` : ''],
    ['Average wind', windComponent(cruise?.wind_component_kt)],
    [
      'Temperature',
      cruise?.isa_dev_c === undefined ? '' : `ISA ${cruise.isa_dev_c < 0 ? '−' : '+'}${Math.abs(cruise.isa_dev_c)} °C`
    ]
  ])
}

export function timeRows(plan: Briefing): Row[] {
  const times = plan.times
  return said([
    ['Off blocks', zulu(times?.out)],
    ['Takeoff', zulu(times?.off)],
    ['Landing', zulu(times?.on)],
    ['On blocks', zulu(times?.in)],
    ['In the air', duration(times?.airborne_s)],
    ['Block time', duration(times?.block_s)]
  ])
}

export function fuelRows(plan: Briefing): Row[] {
  const { fuel, units } = plan
  const some = (value: number | undefined): string => (value ? amount(value, units) : '') // a zero is not worth a row
  return said([
    ['Trip', some(fuel?.trip)],
    ['Contingency', some(fuel?.contingency)],
    ['Alternate', some(fuel?.alternate)],
    ['Reserve', some(fuel?.reserve)],
    ['ETOPS', some(fuel?.etops)],
    ['Extra', some(fuel?.extra)],
    ['Taxi', some(fuel?.taxi)],
    ['Block fuel', some(fuel?.ramp)],
    ['Left at landing', some(fuel?.landing)]
  ])
}

export function weightRows(plan: Briefing): Row[] {
  const { weights, units } = plan
  const most = (value: number | undefined): string => (value ? `max ${value.toLocaleString('en-US')}` : '')
  return said([
    ['Passengers', weights?.passengers === undefined ? '' : String(weights.passengers)],
    ['Cargo', weights?.cargo ? amount(weights.cargo, units) : ''],
    ['Zero fuel', amount(weights?.zfw, units), most(weights?.max_zfw)],
    ['Takeoff', amount(weights?.tow, units), most(weights?.max_tow)],
    ['Landing', amount(weights?.ldw, units), most(weights?.max_ldw)]
  ])
}

/** Said over the plan when it is not today's: the weather and the winds in it were those of when it was made. */
export function planAge(plan: Briefing, now: number): string {
  if (!plan.made) return ''
  const hours = (now / 1000 - plan.made) / 3600
  if (hours < 12) return ''
  const old = hours < 48 ? `${Math.round(hours)} hours` : `${Math.round(hours / 24)} days`
  return `This plan was made ${old} ago: its weather, winds and fuel are from then.`
}

/** Said over the plan when the flight no longer goes where it was planned to. */
export function planChanged(plan: Briefing, engine: EngineState | null): string {
  const going = engine?.plan?.destination
  if (!going || !plan.destination.ident || going === plan.destination.ident) return ''
  return `The flight now goes to ${going}. This is the plan as it was made.`
}

/** The waypoint being flown to, as an index into the log: from the route on the map, which follows the flight. */
export function nextPoint(plan: Briefing, engine: EngineState | null): number {
  const to = engine?.traffic?.route?.to
  return to ? (plan.points ?? []).findIndex((point) => point.ident === to) : -1
}
