// @vitest-environment happy-dom
// The whole window, as the app opens it, before a made-up engine that says anything the protocol allows.

import { readFileSync } from 'node:fs'
import { act, type ReactElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { AppState, ChartAirport, EngineMessage, EngineState, RealAtis, Suggestion } from '../../shared/protocol'
import { FakeSocket, MESSAGES, message, pick, seeded, type Shape, state } from '../../testing/engine'

const scrolled = vi.fn()
const faults: string[] = []
let root: Root
let page: HTMLElement

/** What the preload gives the page, answering nothing in particular. */
const bridge: Record<string, unknown> = {
  connection: () => Promise.resolve({ port: 1, token: 'made-up' }),
  engineLog: () => Promise.resolve({ lines: [], failure: null }),
  updateState: () => Promise.resolve({ state: 'none' }),
  viewKey: () => Promise.resolve('Ctrl+Shift+B'),
  version: () => Promise.resolve('1.2.3')
}

async function open(window: ReactElement): Promise<FakeSocket> {
  page = document.createElement('div')
  document.body.replaceChildren(page)
  root = createRoot(page)
  await act(async () => {
    root.render(window)
    await Promise.resolve()
  })
  const socket = FakeSocket.last
  if (!socket) throw new Error('the window did not connect')
  act(() => socket.onopen?.())
  return socket
}

async function openApp(): Promise<FakeSocket> {
  const { App } = await import('./App')
  return open(<App />)
}

const say = (socket: FakeSocket, ...messages: EngineMessage[]): void => {
  act(() => {
    for (const each of messages) socket.say(each)
  })
}
const buttons = (): HTMLButtonElement[] => [...document.querySelectorAll('button')]
const button = (label: string): HTMLButtonElement | undefined =>
  buttons().find((each) => each.textContent.trim().startsWith(label))
const press = (found: HTMLButtonElement | undefined): void => {
  if (!found) throw new Error('no such button')
  act(() => found.click())
}

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  vi.stubGlobal('WebSocket', FakeSocket)
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} unobserve() {} }) // prettier-ignore
  const nothing = (): Promise<null> => Promise.resolve(null)
  window.proatc = new Proxy(bridge, { get: (known, name) => known[String(name)] ?? nothing }) as never
  Element.prototype.scrollIntoView = scrolled
  HTMLCanvasElement.prototype.getContext = (() => null) as never
  faults.length = 0
  const fault = (...said: unknown[]): void => {
    const text = said.map(String).join(' ')
    // A made-up list can have the same thing twice; and what comes later by itself is no fault of the window.
    if (!/same key|not wrapped in act/.test(text)) faults.push(text.slice(0, 300))
  }
  vi.spyOn(console, 'error').mockImplementation(fault)
  vi.spyOn(console, 'warn').mockImplementation(fault)
  localStorage.clear()
  scrolled.mockClear()
  FakeSocket.last = null
})

afterEach(() => {
  act(() => root.unmount())
  expect(faults, 'said by React or the window on the console').toEqual([])
})

/** What a person can never have been meant to read. */
const NOT_WORDS = /undefined|\bNaN\b|\[object |\bnull\b|Infinity/

describe('the window, whatever the engine sends', () => {
  it.each([1, 2, 3, 4, 5, 6])('shows it without failing (%i)', async (seed) => {
    const random = seeded(seed)
    const socket = await openApp()
    const types = Object.keys(MESSAGES)
    for (let round = 0; round < 40; round += 1) {
      const next = round % 2 ? message(pick(random, types), random) : state(random)
      say(socket, next)
      expect(page.querySelector('.app'), `the window after ${JSON.stringify(next).slice(0, 400)}`).toBeTruthy()
      const wrong = NOT_WORDS.exec(document.body.textContent)
      expect(wrong && document.body.textContent.slice(Math.max(wrong.index - 60, 0), wrong.index + 40)).toBeNull()
      if (random() < 0.3) {
        const found = buttons().filter((each) => !each.disabled)
        if (found.length) press(pick(random, found))
      }
    }
  })

  it('has every call that is offered within reach', async () => {
    // A box asking for one thing is closed when that thing is no longer asked for: it hid the calls that came next.
    const random = seeded(3)
    const socket = await openApp()
    const offers: Suggestion[] = ['Request clearance', 'Ready for taxi', 'Radio check'].map((label, index) => ({
      label,
      text: `${label}, please`,
      intent: { intent: 'other', needs: index },
      primary: index === 0,
      ...(index === 0 ? { needs: 'destination' } : {})
    }))
    for (let round = 0; round < 60; round += 1) {
      const offered = offers.filter(() => random() < 0.5)
      say(socket, state(random, false, { ready: true, suggestions: offered }))
      const asked = page.querySelector('.composer form.ask')
      if (asked)
        expect(
          offered.some((offer) => offer.needs),
          'a box for a call that is not offered now'
        ).toBe(true)
      else for (const { label } of offered) expect(button(label), label).toBeTruthy()
      const first = button('Request clearance')
      if (first && !first.disabled) press(first)
    }
  })
})

// ---- everything in the state is on the screen ---------------------------------------------------------------------------

/** The parts of the state that these screens do not show, and why. A new one is shown, or is put here with a reason. */
const NOT_SHOWN: [path: RegExp, why: string][] = [
  [/^status\.stt_device$|^navdata\.source$/, 'for reports'],
  [/^aircraft\.(?!callsign$|aircraft_type$)/, 'for reports and the language model: the cockpit shows it'],
  [/^status\.xplane\.connected$/, 'status.sim says it'],
  [/^settings\.values\.atc\.copilot_help$/, 'status.copilot_help says it'],
  [/\.id$|^map\.ident$|\.models\.0\.key$|\.models\.0\.page$/, 'tells things apart: not to be read'],
  [/^radio\.off$|^radio\.second\.kind$|^airport\.frequencies\.0\.kind$/, 'shown when the station has no name'],
  [/^airport\.atis\.0\.value$/, 'its first row is the letter, said by atis_name'],
  [/^flight\.rules_(taken|said)$/, 'before a clearance only: RulesChoice.test.tsx'],
  [/^plan\.source$/, 'of three words, each with its own: PLAN_SOURCE in App.tsx'],
  [/^plan\.(sid|star)$/, 'the flight’s own are shown instead'],
  [
    /^navdata\.|^simbrief_user$|^callsign_set$|^plan\.callsign$/,
    'in the plan’s dialogs: PlanAirac, PlanDialog and CallsignForm.test.tsx'
  ],
  [/^map\.|^traffic\./, 'drawn: map.test.ts and TrafficMap.test.tsx'],
  [/^settings\.(values\.(audio|tts|llm|sim|hotkeys)|options)\b/, 'chosen in a list that has only what there is'],
  [
    /^(hotkeys|builtin|model_test|remote|datalink)\./,
    'with a part of the settings: LanguageModel, HotkeySettings.test.tsx'
  ],
  [/^suggestions\.0\.needs$/, 'asked for once the call is clicked: the test above']
]

type Path = (string | number)[]

/** Every value in the state and what the protocol says it can be, one of each list. */
function* leaves(shape: Shape, value: unknown, at: Path = []): Generator<[Path, Shape]> {
  if (typeof shape === 'string') {
    yield [at, shape]
  } else if ('any' in shape) {
    const inside = shape.any.find((each) => typeof each === 'object' && !('is' in each))
    if (inside) yield* leaves(inside, value, at)
    else yield [at, shape]
  } else if ('list' in shape) {
    if (value !== undefined) yield* leaves(shape.list, (value as unknown[])[0], [...at, 0])
  } else if ('fields' in shape) {
    for (const [name, of] of Object.entries(shape.fields)) {
      const key = name.replace('?', '')
      yield* leaves(of, (value as Record<string, unknown>)[key], [...at, key])
    }
  }
}

function changed(whole: EngineState, path: Path, to: unknown): EngineState {
  const copy = structuredClone(whole) as unknown as Record<string | number, unknown>
  let inside = copy
  for (const step of path.slice(0, -1)) inside = inside[step] as typeof inside
  inside[path.at(-1) ?? ''] = to
  return copy as unknown as EngineState
}

/** Other values than the one there, of the kinds the protocol has for it. */
function others(shape: Shape, now: unknown): unknown[] {
  if (shape === 'string') return ['Otherwise', '']
  if (shape === 'number') return [3, 0, 77777]
  if (typeof shape !== 'object' || !('any' in shape)) return []
  const all = shape.any.flatMap((each) => (typeof each === 'object' && 'is' in each ? [each.is] : others(each, now)))
  return all.filter((each) => each !== now)
}

/** A flight with everything there can be in it. */
function everything(seed: number, on_ground: boolean): EngineState {
  const whole = state(seeded(seed), true, { ready: true })
  if (whole.aircraft) whole.aircraft.on_ground = on_ground
  whole.status.sim = true
  return whole
}

/** What is on the screen: the words, and what is chosen and typed in the fields. */
const screen = (): string =>
  document.body.innerHTML +
  [...document.querySelectorAll('input, select')]
    .map((each) => (each as HTMLInputElement).value + String((each as HTMLInputElement).checked))
    .join('|')

interface Look {
  layout?: 'strip' | 'panels'
  air?: boolean
  open?: string
  /** What this flight is like, where it matters to what is shown. */
  with?: (flight: EngineState) => unknown
}

/** The settings, which the app's own window always has. */
const own = (flight: EngineState): AppState['settings'] => {
  if (!flight.settings) throw new Error('no settings')
  return flight.settings
}

/** The screens there are to look at, and the flights whose window has them. */
const SCREENS: Look[] = [
  { layout: 'strip' },
  {},
  { air: true },
  { with: ({ airport }) => airport && (airport.atis = undefined) },
  { with: (flight) => void (flight.status.sim = false) },
  { with: ({ radio }) => radio && (radio.off = null) },
  { with: (flight) => void (flight.status.provider = 'builtin') },
  { open: 'Settings', with: (flight) => void (own(flight).values.llm.provider = 'local') },
  { open: 'Settings', with: (flight) => void (own(flight).values.llm.provider = 'builtin') },
  { open: 'Settings', with: (flight) => void (own(flight).values.llm.provider = 'openrouter') },
  { open: 'Read' }
]

describe('everything the engine tells the window', () => {
  it('is on a screen, and changes there when it changes', { timeout: 60_000 }, async () => {
    // An approach only to be expected looked like one cleared: the engine said which, and nothing showed it.
    const left = new Set<string>()
    const seen = new Set<string>()
    for (const [index, look] of SCREENS.entries()) {
      if (index) act(() => root.unmount())
      localStorage.setItem('proatc-layout', look.layout ?? 'panels')
      const socket = await openApp()
      const whole = everything(index + 1, !look.air)
      look.with?.(whole)
      say(socket, whole)
      if (look.open) press(button(look.open))
      const before = screen()
      for (const [path, shape] of leaves(MESSAGES.state as Shape, whole)) {
        const at = path.join('.')
        if (seen.has(at) || NOT_SHOWN.some(([known]) => known.test(at))) continue
        const now = path.reduce<unknown>(
          (value, step) => (value as Record<string | number, unknown> | undefined)?.[step],
          whole
        )
        const shown = others(shape, now).some((other) => {
          say(socket, changed(whole, path, other))
          const after = screen()
          say(socket, whole)
          return after !== before
        })
        if (shown) seen.add(at)
        else left.add(at)
      }
    }
    const silent = [...left].filter((at) => !seen.has(at))
    expect(silent, 'said by the engine and on no screen: show it, or say in NOT_SHOWN why not').toEqual([])
  })
})

describe('the release notes', () => {
  const notes = { version: '1.2.3', since: '1.2.2', notes: [{ version: '1.2.3', date: '', body: '## Something new' }] }
  const seen = vi.fn(() => Promise.resolve())
  const asked = { whatsNew: () => Promise.resolve(notes), recentNotes: () => Promise.resolve(notes), notesSeen: seen }
  const opened = (): Element | null => document.querySelector('.whats-new')
  beforeEach(() => void seen.mockClear())
  afterEach(() => {
    for (const name of Object.keys(asked)) delete bridge[name]
  })

  it('open by themselves after an upgrade, and are seen once they are closed', async () => {
    Object.assign(bridge, asked)
    await openApp()
    expect(opened()?.textContent).toContain('Something new')
    expect(seen).not.toHaveBeenCalled()
    press(button('Done'))
    expect(opened()).toBeNull()
    expect(seen).toHaveBeenCalledOnce()
  })

  it.each([
    ['read', notes, 'Something new'],
    ['out of reach', null, 'could not be read']
  ])('open from the settings, when nothing is new (%s)', async (_name, found, says) => {
    Object.assign(bridge, asked, { whatsNew: () => Promise.resolve(null), recentNotes: () => Promise.resolve(found) })
    const socket = await openApp()
    expect(opened()).toBeNull()
    say(socket, state(seeded(1)))
    press(button('Settings'))
    await act(async () => {
      button('Show')?.click()
      await Promise.resolve()
    })
    expect(opened()?.textContent).toContain(says)
  })
})

describe('someone reading back in the conversation', () => {
  /** The conversation's box, `up` this far from its end: a page made up has no sizes of its own. */
  const scroll = (up: number): void => {
    const box = page.querySelector('.log')
    if (!box) throw new Error('no conversation')
    Object.defineProperties(box, {
      scrollHeight: { value: 5000, configurable: true },
      clientHeight: { value: 500, configurable: true },
      scrollTop: { value: 4500 - up, configurable: true }
    })
    act(() => void box.dispatchEvent(new Event('scroll', { bubbles: true })))
  }
  const line = (index: number): EngineMessage => ({ type: 'coach', text: `line ${index}` })

  it('is left where they are, and one at its end is not left behind, however long the flight', async () => {
    const random = seeded(5)
    const socket = await openApp()
    say(socket, state(random, false, { ready: true }))
    let atEnd = true
    let missed = 0
    for (let index = 0; index < 150; index += 1) {
      if (random() < 0.2) {
        atEnd = random() < 0.5
        scroll(atEnd ? 0 : 900)
        if (atEnd) missed = 0
      }
      scrolled.mockClear()
      say(socket, line(index))
      if (!atEnd) missed += 1
      expect(scrolled.mock.calls.length > 0, `line ${index}: moved to the end`).toBe(atEnd)
      expect(page.querySelector('.unread')?.textContent ?? '', `line ${index}`).toMatch(
        missed ? new RegExp(`^${missed} new line`) : /^$/
      )
    }
  })
})

describe('the other aircraft in the radio log', () => {
  const own: EngineMessage = { type: 'atc', station: 'Reno Tower', text: 'hold short runway one', unprompted: false }
  const other: EngineMessage = {
    type: 'chatter',
    station: 'Reno Tower',
    callsign: 'Skywest nine',
    said: 'Skywest nine, wind calm',
    answered: 'Cleared to land'
  }
  const log = (): string[] => [...page.querySelectorAll('.log .line')].map((line) => line.textContent)

  it('take one entry, and leave it when they are not wanted there', async () => {
    const { rememberOthersShown } = await import('./otherAircraft')
    const socket = await openApp()
    say(socket, state(seeded(5), false, { ready: true }), own, other)
    expect(log()).toHaveLength(2)
    expect(log()[1]).toMatch(/Reno Tower.*wind calm.*Skywest nine.*Cleared to land/)

    act(() => rememberOthersShown(false))
    expect(log()).toEqual([expect.stringContaining('hold short')])
    scrolled.mockClear()
    say(socket, other)
    expect(log()).toHaveLength(1)
    expect(scrolled).not.toHaveBeenCalled() // the log does not move for what is not in it
    expect(page.querySelector('.unread')).toBeNull()

    act(() => rememberOthersShown(true))
    expect(log()).toHaveLength(3) // what was said meanwhile is there again
  })
})

describe('the microphone in the sound check', () => {
  const step = { type: 'sound_check', step: 5, total: 5, title: 'The microphone' } as const
  const answers = (socket: FakeSocket): unknown[] =>
    socket.sent
      .map((each) => each as { cmd: string; heard?: unknown })
      .filter((each) => each.cmd === 'sound_check_answer')

  it('waits for the person, counts down, and can be recorded again', async () => {
    // It was recorded at once, for two seconds, while the person was still reading what to do.
    const socket = await openApp()
    say(socket, state(seeded(1), false, { ready: true }))
    press(button('Settings'))
    say(socket, { ...step, state: 'record', text: 'Click Record, then say a few words.' })
    expect(button('Yes')).toBeUndefined()
    press(button('Record'))
    expect(answers(socket)).toEqual([{ cmd: 'sound_check_answer', heard: 'record' }])
    expect(button('Record')).toBeUndefined() // one click, one recording

    vi.useFakeTimers()
    say(socket, { ...step, state: 'running', text: 'Recording: say a few words now.', seconds: 4 })
    expect(page.querySelector('.recording')?.textContent).toContain('4 s')
    act(() => void vi.advanceTimersByTime(2500))
    expect(page.querySelector('.recording')?.textContent).toContain('2 s')
    vi.useRealTimers()

    say(socket, {
      ...step,
      state: 'question',
      text: 'It heard nothing.',
      question: 'Did you say something?',
      again: true
    })
    expect(page.querySelector('.recording')).toBeNull()
    press(button('Record again'))
    expect(answers(socket)).toHaveLength(2)
    say(socket, { ...step, state: 'question', text: 'It heard you.', question: 'Did you say something?', again: true })
    press(button('Yes'))
    expect(answers(socket).at(-1)).toEqual({ cmd: 'sound_check_answer', heard: true })
  })
})

describe('the real ATIS of the airport', () => {
  const real: RealAtis = {
    broadcasts: [
      { kind: 'ATIS', letter: 'K', time: '1414Z', special: false, weather: '', notes: [], text: 'INFO K', old: false }
    ],
    used: true,
    landing: [],
    departing: [],
    expected: '',
    closed: []
  }
  const at = (ident: string, real_atis?: RealAtis): EngineState =>
    state(seeded(5), false, {
      airport: { ident, name: 'Testfield', frequencies: [], real_atis } as unknown as EngineState['airport']
    })
  const opened = (): Element | null => document.querySelector('.real-atis-dialog')

  it('opens over the page and not inside a card, where the map would cover it', async () => {
    const socket = await openApp()
    say(socket, at('KTST', real))
    press(button('Read'))
    expect(opened()?.textContent).toContain('KTST · real ATIS')
    expect(opened()?.closest('.body')).toBeNull()
    press(button('Done'))
    expect(opened()).toBeNull()
  })

  it.each([
    ['at another airport', at('KOTH', real)],
    ['once there is none to read', at('KTST')]
  ])('closes %s, and does not come back by itself', async (_when, then) => {
    const socket = await openApp()
    say(socket, at('KTST', real))
    press(button('Read'))
    expect(opened()).not.toBeNull()
    say(socket, then)
    expect(opened()).toBeNull()
    say(socket, at('KTST', real))
    expect(opened()).toBeNull()
  })
})

describe('the text on the traffic map', () => {
  it('is hidden and shown with Info, and stays as it was left', async () => {
    const traffic: EngineState['traffic'] = {
      status: {
        source: 'adsb.lol',
        attribution: '',
        recorded: false,
        count: 7,
        age_s: 3,
        error: '',
        radius_nm: 40,
        requests_left: null,
        waiting: {},
        runways: {}
      },
      own: { lat: 47, lon: -122, heading: 0, altitude_ft: 3000, on_ground: false },
      targets: [],
      airports: []
    }
    const socket = await openApp()
    say(socket, state(seeded(5), false, { traffic, map: null }))
    const caption = (): string => document.querySelector('.tmap-caption')?.textContent ?? ''
    expect(caption()).toContain('7 aircraft')
    press(button('Info'))
    expect(document.querySelector('.tmap-caption')).toBeNull()
    act(() => root.unmount())
    const again = await openApp()
    say(again, state(seeded(5), false, { traffic, map: null }))
    expect(document.querySelector('.tmap-caption')).toBeNull()
    press(button('Info'))
    expect(caption()).toContain('7 aircraft')
  })
})

/** Written in a field as a person does it. */
const write = (field: HTMLInputElement | null, text: string): void => {
  if (!field) throw new Error('no such field')
  act(() => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set?.call(field, text)
    field.dispatchEvent(new Event('input', { bubbles: true }))
  })
}

describe('a flight plan typed in', () => {
  it('is filled in from the top, with Set last, and choosing VFR does not send it', async () => {
    const socket = await openApp()
    const flight = { rules_taken: 'VFR' as const }
    say(socket, state(seeded(5), false, { ready: true, plan: null, flight }))
    press(button('enter by hand'))
    const form = page.querySelector<HTMLFormElement>('.plan-form')
    const chosen = (): string | undefined => form?.querySelector('[aria-checked="true"]')?.textContent
    expect([...(form?.querySelectorAll('button') ?? [])].map((each) => each.textContent)).toEqual([
      'IFR',
      'VFR',
      'use SimBrief',
      'Set'
    ])
    expect(page.querySelectorAll('.rules')).toHaveLength(1)
    write(page.querySelector('input[placeholder^="Destination"]'), 'KDAB')
    expect(chosen(), 'what the plan will make of it').toBe('IFR')
    socket.sent.length = 0
    press(button('VFR'))
    expect(socket.sent).toEqual([{ cmd: 'rules', rules: 'VFR' }])
    say(socket, state(seeded(5), false, { ready: true, plan: null, flight: { ...flight, rules_said: 'VFR' } }))
    expect(chosen()).toBe('VFR')
    press(form?.querySelector<HTMLButtonElement>('button[type="submit"]') ?? undefined)
    expect(socket.sent.at(-1)).toEqual({ cmd: 'plan', destination: 'KDAB', cruise: '', route: '' })
  })
})

describe('the charts of a flight', () => {
  it('are found by the airport they are of, and it is said which airports there are', async () => {
    const socket = await openApp()
    const airport = (ident: string, role: string): ChartAirport => ({
      ident,
      role,
      name: '',
      us: true,
      charts: [
        { kind: 'airport', name: 'AIRPORT DIAGRAM', files: [`${ident}AD.PDF`] },
        { kind: 'approach', name: `ILS OR LOC RWY ${ident === 'KJAX' ? '08' : '07L'}`, files: [`${ident}I.PDF`] }
      ],
      needed: [{ chart: 0 }]
    })
    const plan = { origin: 'KJAX', destination: 'KDAB', charts: 'c1' }
    say(socket, state(seeded(5), false, { ready: true, plan }), {
      type: 'charts',
      id: 'c1',
      cycle: '2613',
      current: true,
      airports: [airport('KJAX', 'Departure'), airport('KDAB', 'Destination')]
    })
    press(button('Charts'))
    const list = (): string => page.querySelector('.chart-list')?.textContent ?? ''
    const find = (text: string): void => write(page.querySelector('.chart-list input'), text)
    expect(list()).toContain('KJAX')
    expect(list()).toContain('KDAB')
    find('KJAX')
    expect(list()).toContain('RWY 08')
    expect(list()).not.toContain('KDAB')
    find('ils')
    expect(list()).toContain('RWY 08')
    expect(list()).toContain('RWY 07L')
    find('KATL')
    expect(list()).toContain('No chart of that name')
    expect(list()).toContain('KJAX, KDAB')
  })
})

describe('the page of a paired phone or tablet', () => {
  /** What the engine leaves out of the state for one. */
  const kept = /PRIVATE_STATE = \(([^)]*)\)/.exec(readFileSync('src/proatc/server.py', 'utf8'))?.[1] ?? ''
  const withheld = [...kept.matchAll(/"(\w+)"/g)].map((each) => each[1])

  it.each([1, 2, 3, 4])('is shown without what is only for the computer (%i)', async (seed) => {
    expect(withheld).toContain('settings')
    vi.resetModules() // the page works out once whether the app is around it
    delete (window as { proatc?: unknown }).proatc
    localStorage.setItem('proatc-pairing-code', 'a paired one')
    const random = seeded(seed)
    const socket = await openApp()
    for (let round = 0; round < 40; round += 1) {
      const sent = Object.entries(state(random)).filter(([name]) => !withheld.includes(name))
      const now = Object.fromEntries(sent) as unknown as EngineState
      now.status.copilot = pick(random, ['off', 'readbacks', 'full'] as const)
      say(socket, now)
      expect(page.querySelector('.app'), `the page after ${JSON.stringify(now).slice(0, 400)}`).toBeTruthy()
      expect(button('Copilot')).toBeTruthy()
      const found = buttons().filter((each) => !each.disabled)
      if (found.length && random() < 0.3) press(pick(random, found))
    }
  })
})
