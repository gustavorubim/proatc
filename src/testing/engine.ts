// A made-up engine for the window's tests: messages as protocol.ts allows them (tests/protocol.json, made from it), and
// the connection they come by.

import protocol from '../../tests/protocol.json'
import type { Command, EngineMessage, EngineState } from '../shared/protocol'

export type Shape =
  | string
  | { is: string | number | boolean }
  | { any: Shape[] }
  | { list: Shape }
  | { tuple: Shape[]; least?: number }
  | { record: Shape }
  | { fields: Record<string, Shape> }

export const MESSAGES = protocol.messages as Record<string, Shape>
export type Random = () => number

/** The same numbers for the same seed. */
export function seeded(seed: number): Random {
  let state = seed + 1
  return () => {
    state = (state * 1103515245 + 12345) % 2147483648
    return state / 2147483648
  }
}

export function pick<T>(random: Random, from: readonly T[]): T {
  return from[Math.floor(random() * from.length)] as T
}

const WORDS = ['', 'EGXX', '121.700', 'Testfield Tower', 'zz\u00e9', '27R']
const NUMBERS = [0, 1, 7, 47.5, 36000]

/** Something `shape` allows: with everything there can be in it, when `whole`. */
export function example(shape: Shape, random: Random, whole = false): unknown {
  if (shape === 'string') return whole ? `word ${Math.floor(random() * 1e6)}` : pick(random, WORDS)
  if (shape === 'number') return whole ? 10 + Math.floor(random() * 80) : pick(random, NUMBERS)
  if (typeof shape === 'string') return shape === 'anything' ? {} : null
  if ('is' in shape) return shape.is
  if ('any' in shape) {
    const real = whole ? shape.any.filter((each) => each !== 'null') : shape.any
    return example(pick(random, real), random, whole)
  }
  if ('list' in shape)
    return Array.from({ length: whole ? 2 : Math.floor(random() * 3) }, () => example(shape.list, random, whole))
  if ('tuple' in shape) {
    const least = shape.least ?? shape.tuple.length // the ones after it may be left out
    const length = whole ? shape.tuple.length : least + Math.floor(random() * (shape.tuple.length - least + 1))
    return shape.tuple.slice(0, length).map((each) => example(each, random, whole))
  }
  if ('record' in shape) return whole ? { EGXX: example(shape.record, random, whole) } : {}
  return Object.fromEntries(
    Object.entries(shape.fields)
      .filter(([name]) => whole || !name.endsWith('?') || random() < 0.5)
      .map(([name, of]) => [name.replace('?', ''), example(of, random, whole)])
  )
}

export function message(type: string, random: Random, whole = false): EngineMessage {
  return example(MESSAGES[type] as Shape, random, whole) as EngineMessage
}

export function state(random: Random, whole = false, over: Partial<EngineState> = {}): EngineState {
  return { ...(message('state', random, whole) as EngineState), ...over }
}

/** In place of the browser's: what the window sends is kept in `sent`, and the test speaks for the engine. */
export class FakeSocket {
  static readonly OPEN = 1
  static last: FakeSocket | null = null
  readyState = 1
  sent: Command[] = []
  onopen: (() => void) | null = null
  onmessage: ((event: { data: string }) => void) | null = null
  onclose: ((event: { code: number }) => void) | null = null

  constructor() {
    FakeSocket.last = this
  }

  send(text: string): void {
    this.sent.push(JSON.parse(text) as Command)
  }

  close(): void {
    this.readyState = 3
  }

  say(said: EngineMessage): void {
    this.onmessage?.({ data: JSON.stringify(said) })
  }
}
