// What the window says about the link to X-Plane, the call under way, and the clearance in force: worked out here,
// apart from the components, so that it can be tested.

import type { EngineState, XPlaneProblem } from '../../shared/protocol'
import type { Activity } from './store'
import { formatLevel } from './layout'

export interface Light {
  ok: boolean | 'wait'
  label: string
  /** The sentence that says why, shown on hover and where the window has room for it. */
  detail?: string
}

const PROBLEM_LABEL: Record<XPlaneProblem['kind'], string> = {
  refused: 'X-Plane not running',
  version: 'X-Plane too old',
  no_flight: 'No flight loaded',
  timeout: 'X-Plane not answering',
  lost: 'X-Plane connection lost',
  other: 'X-Plane not connected'
}

/** The X-Plane light in the header: connected, paused, gone quiet, or why it cannot be read. */
export function xplaneLight(engine: EngineState | null): Light {
  const link = engine?.status.xplane
  if (engine?.status.sim) {
    if (link?.paused) return { ok: 'wait', label: 'X-Plane paused', detail: 'The sim is paused: no time passes.' }
    if (link?.stale) {
      return {
        ok: 'wait',
        label: `X-Plane: no data for ${Math.round(link.age_s ?? 0)} s`,
        detail: 'The sim is connected but has sent nothing for a while: it may be loading or frozen.'
      }
    }
    return { ok: true, label: 'X-Plane connected' }
  }
  const problem = link?.problem
  return problem
    ? { ok: false, label: PROBLEM_LABEL[problem.kind] ?? PROBLEM_LABEL.other, detail: problem.text }
    : { ok: false, label: 'X-Plane not connected' }
}

/** The call under way, as the indicator by the talk button says it; empty when there is none. */
export const ACTIVITY_LABEL: Record<Activity, string> = {
  idle: '',
  listening: 'Listening…',
  transcribing: 'Transcribing…',
  understanding: 'Understanding…',
  replying: 'Controller replying…'
}

/** An approach as it is written, not as it is said: "I L S runway 01L" is "ILS 01L", "R NAV Z runway 21" is
 * "RNAV Z 21". */
export function approachLabel(spoken: string): string {
  return spoken
    .replace(/(?<=\b[A-Z]) (?=[A-Z]\b)/g, '')
    .replace(/\bR NAV\b/g, 'RNAV')
    .replace(/\brunway /g, '')
}

export interface ClearanceItem {
  label: string
  value: string
  /** 'alert': what must not be missed (hold short, held for traffic). 'pending': given, not yet in force. */
  tone?: 'alert' | 'pending'
}

/** The clearance in force, item by item: what the pilot is flying to now. An approach is said to be expected
 * until it is cleared. Empty when nothing has been given. */
export function clearanceItems(engine: EngineState | null): ClearanceItem[] {
  const flight = engine?.flight
  if (!flight) return []
  const items: ClearanceItem[] = []
  if (flight.emergency) {
    items.push({ label: flight.emergency, value: flight.trouble ?? 'declared', tone: 'alert' })
  }
  if (flight.radio_failure) items.push({ label: 'Radio', value: 'failure', tone: 'alert' })
  if (flight.minimum_fuel) items.push({ label: 'Fuel', value: 'minimum', tone: 'alert' })
  if (flight.holding_for_traffic) items.push({ label: 'Held', value: 'for traffic', tone: 'alert' })
  if (flight.hold_short) items.push({ label: 'Hold short', value: flight.hold_short, tone: 'alert' })
  if (flight.cleared_altitude_ft) {
    items.push({ label: 'Cleared', value: flight.cleared_level ?? formatLevel(flight.cleared_altitude_ft) })
  }
  if (flight.heading) items.push({ label: 'Heading', value: String(flight.heading).padStart(3, '0') })
  if (flight.speed_kt) items.push({ label: 'Speed', value: `${flight.speed_kt} kt` })
  if (flight.direct_to) items.push({ label: 'Direct', value: flight.direct_to })
  if (flight.holding) items.push({ label: 'Hold', value: flight.holding, tone: 'alert' })
  if (flight.assigned_runway) items.push({ label: 'Runway', value: flight.assigned_runway })
  if (flight.approach) {
    items.push(
      flight.approach_cleared
        ? { label: 'Cleared', value: approachLabel(flight.approach) }
        : { label: 'Expect', value: approachLabel(flight.approach), tone: 'pending' }
    )
  }
  if (flight.assigned_squawk) items.push({ label: 'Squawk', value: flight.assigned_squawk })
  if (flight.next_frequency) items.push({ label: 'Next', value: flight.next_frequency, tone: 'pending' })
  return items
}
