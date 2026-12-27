// How the window is arranged (a choice in the settings, kept on this device), and the controllers of the
// flight so far, which both arrangements show.

import type { EngineState, StationKind } from '../../shared/protocol'

/** 'panels': the cards on the left and the conversation beside them. 'strip': the flight as a strip across
 * the top, the conversation in the middle and the controllers down the right. */
export type Layout = 'panels' | 'strip'

export const LAYOUTS: { id: Layout; label: string }[] = [
  { id: 'panels', label: 'Panels' },
  { id: 'strip', label: 'Flight strip' }
]

const LAYOUT_KEY = 'proatc-layout'

export function savedLayout(): Layout {
  try {
    return localStorage.getItem(LAYOUT_KEY) === 'strip' ? 'strip' : 'panels'
  } catch {
    return 'panels'
  }
}

export function rememberLayout(layout: Layout): void {
  try {
    localStorage.setItem(LAYOUT_KEY, layout)
  } catch {
    // Without storage the choice lasts until the window closes.
  }
}

export const KIND_LABEL: Record<StationKind, string> = {
  atis: 'ATIS',
  delivery: 'Delivery',
  ground: 'Ground',
  tower: 'Tower',
  departure: 'Departure',
  approach: 'Approach',
  unicom: 'Unicom',
  center: 'Centre'
}

/** A controller who has spoken to the flight, and the frequency it was on when that is known. */
export interface Contact {
  station: string
  mhz: string | null
}

/** Controllers kept: a long flight shows its last few. */
export const MAX_CONTACTS = 12

/** The contacts with one more controller heard from: one after another, the same one never twice in a row. */
export function withContact(contacts: Contact[], station: string, mhz: string | null): Contact[] {
  const last = contacts[contacts.length - 1]
  if (last?.station === station) {
    return last.mhz || !mhz ? contacts : [...contacts.slice(0, -1), { station, mhz }]
  }
  return [...contacts, { station, mhz }].slice(-MAX_CONTACTS)
}

export interface ControllerStep {
  name: string
  mhz: string
  /** 'done': spoken to and left. 'here': the one tuned now. 'next': the frequency the flight was told to call. */
  state: 'done' | 'here' | 'next'
}

/** How many controllers already left are shown before the one tuned. */
const SHOWN_DONE = 4

/**
 * The controllers of the flight in order: the ones spoken to and left, the one tuned, and the one the flight
 * was told to contact next. Only what has happened and what was said: the ones further on are not guessed.
 */
export function controllers(contacts: Contact[], engine: EngineState | null): ControllerStep[] {
  const station = engine?.radio?.station
  const here = station && station.kind !== 'atis' ? station.callsign : null
  const tuned = engine?.radio?.mhz ?? ''
  const steps: ControllerStep[] = contacts
    .filter((contact) => contact.station !== here)
    .slice(-SHOWN_DONE)
    .map((contact) => ({ name: contact.station, mhz: contact.mhz ?? '', state: 'done' }))
  if (here) steps.push({ name: here, mhz: tuned, state: 'here' })
  const next = engine?.flight?.next_frequency
  if (next && next !== tuned) {
    const listed = engine.airport?.frequencies.find((frequency) => frequency.mhz === next)
    const name =
      engine.centre?.mhz === next
        ? engine.centre.callsign
        : listed
          ? listed.label || KIND_LABEL[listed.kind] || listed.kind
          : 'Next frequency'
    steps.push({ name, mhz: next, state: 'next' })
  }
  return steps
}

export const STEP_LABEL: Record<ControllerStep['state'], string> = {
  done: 'Done',
  here: 'You are here',
  next: 'Next'
}

export function formatLevel(feet: number): string {
  return feet >= 10000 ? `FL${Math.round(feet / 100)}` : `${feet.toLocaleString('en-US')} ft`
}
