// What the radio bar says: worked out here, apart from the component, so that it can be tested.

import { xplaneLight } from './status'
import { isSpoken, type LineKind, NEW_FLIGHT, type Store } from './store'

export interface BarText {
  text: string
  /** Who says it: how it is drawn. 'wait' and 'problem' are the app's own. */
  tone: 'atc' | 'atis' | 'coach' | 'wait' | 'problem' | 'quiet'
  /** What came of the last call, below it: "Readback correct." */
  note?: string
  /** Something said on the radio or by the instructor, and not a message of the app's own. */
  spoken?: boolean
}

const SAID: Partial<Record<LineKind, BarText['tone']>> = {
  atc: 'atc',
  atis: 'atis',
  coach: 'coach',
  error: 'problem'
}

/**
 * The one thing to read now. What stops the radio comes first: the bar has no other place for it. Then the last
 * thing said to the pilot, kept until something else is said: their own calls, a note and the other aircraft on the
 * frequency do not take its place.
 */
export function barText(store: Store): BarText {
  const { engine, log } = store
  if (store.fatal) return { text: store.fatal, tone: 'problem' }
  if (!engine?.ready || store.link !== 'open') {
    // A failure to start is a line of its own (store.ts), and says more than "starting".
    const failed = log.filter((line) => line.kind === 'error').at(-1)
    if (failed && !engine?.ready) return { text: failed.text, tone: 'problem' }
    return { text: engine?.ready ? 'Reconnecting to the engine…' : 'Engine starting…', tone: 'wait' }
  }
  if (!engine.status.sim) {
    const light = xplaneLight(engine)
    return { text: light.detail ?? `${light.label}. Start X-Plane and load a flight.`, tone: 'problem' }
  }
  let note: string | undefined
  for (const line of [...log].reverse()) {
    if (line.kind === 'note') {
      if (line.text.startsWith(NEW_FLIGHT)) break
      note ??= line.text
    }
    const tone = SAID[line.kind]
    if (tone) return { text: line.text, tone, note: note || undefined, ...(isSpoken(line.kind) && { spoken: true }) }
    if (line.kind === 'pilot') note ??= '' // an answer to an earlier call says nothing about this one
  }
  return { text: 'Nothing said yet. Press a call to make it.', tone: 'quiet', note: note || undefined }
}
