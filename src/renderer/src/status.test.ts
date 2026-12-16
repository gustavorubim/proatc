import { describe, expect, it } from 'vitest'
import type { EngineMessage, EngineState } from '../../shared/protocol'
import { ACTIVITY_LABEL, approachLabel, clearanceItems, xplaneLight } from './status'
import { activityAfter, type Activity } from './store'

const engine = (over: Record<string, unknown>): EngineState => over as unknown as EngineState
const link = (over: Record<string, unknown>) => ({
  connected: false,
  age_s: null,
  stale: false,
  problem: null,
  ...over
})

describe('the X-Plane light', () => {
  it('says why the sim cannot be read, not only that it cannot', () => {
    const tooOld = engine({
      status: {
        sim: false,
        xplane: link({ problem: { kind: 'version', text: 'X-Plane 12.1.4 is too old for Pro ATC.' } })
      }
    })
    expect(xplaneLight(tooOld)).toEqual({
      ok: false,
      label: 'X-Plane too old',
      detail: 'X-Plane 12.1.4 is too old for Pro ATC.'
    })
    const noFlight = engine({ status: { sim: false, xplane: link({ problem: { kind: 'no_flight', text: 'x' } }) } })
    expect(xplaneLight(noFlight).label).toBe('No flight loaded')
    expect(xplaneLight(null)).toEqual({ ok: false, label: 'X-Plane not connected' })
  })

  it('tells data that has stopped coming from a paused sim', () => {
    const quiet = engine({ status: { sim: true, xplane: link({ connected: true, stale: true, age_s: 12.4 }) } })
    expect(xplaneLight(quiet)).toMatchObject({ ok: 'wait', label: 'X-Plane: no data for 12 s' })
    const paused = engine({ status: { sim: true, xplane: link({ connected: true, stale: true, paused: true }) } })
    expect(xplaneLight(paused)).toMatchObject({ ok: 'wait', label: 'X-Plane paused' })
    expect(xplaneLight(engine({ status: { sim: true, xplane: link({ connected: true }) } })).ok).toBe(true)
  })
})

describe('the call under way', () => {
  const run = (messages: EngineMessage[]): Activity[] => {
    let activity: Activity = 'idle'
    return messages.map((message) => (activity = activityAfter(activity, message)))
  }

  it('goes from the key held to the answer', () => {
    expect(
      run([
        { type: 'tx', on: true },
        { type: 'tx', on: false },
        { type: 'pilot', text: 'request descent', source: 'voice' },
        { type: 'understood', intent: 'request_descent' },
        { type: 'atc', station: 'Miami Center', text: 'descend and maintain one four thousand', unprompted: false }
      ] as EngineMessage[])
    ).toEqual(['listening', 'transcribing', 'understanding', 'replying', 'idle'])
    expect(ACTIVITY_LABEL.replying).toBe('Controller replying…')
  })

  it('ends with a silence or a call too short, and is not ended by a note about something else', () => {
    expect(
      run([
        { type: 'tx', on: true },
        { type: 'tx', on: false },
        { type: 'info', text: 'too short: keep the key held while you speak' }
      ] as EngineMessage[])
    ).toEqual(['listening', 'transcribing', 'idle'])
    expect(
      run([
        { type: 'pilot', text: 'thank you', source: 'typed' },
        { type: 'info', text: 'COM1 tuned to 119.450' },
        { type: 'silent', text: 'Acknowledged.' }
      ] as EngineMessage[])
    ).toEqual(['understanding', 'understanding', 'idle'])
    // A call the controller makes unasked, or one by datalink, is not the pilot's call being answered.
    expect(
      run([
        { type: 'pilot', text: 'request descent', source: 'voice' },
        { type: 'atc', station: 'Miami Center', text: 'traffic', unprompted: true }
      ] as EngineMessage[])
    ).toEqual(['understanding', 'understanding'])
  })
})

describe('the clearance in force', () => {
  it('lists what to fly now, an approach as expected until it is cleared', () => {
    const flight = {
      cleared_altitude_ft: 14000,
      cleared_level: '14,000 ft',
      assigned_squawk: '4346',
      approach: 'I L S runway 01L',
      next_frequency: '118.800'
    }
    expect(clearanceItems(engine({ flight })).map((item) => `${item.label} ${item.value}`)).toEqual([
      'Cleared 14,000 ft',
      'Expect ILS 01L',
      'Squawk 4346',
      'Next 118.800'
    ])
    const cleared = clearanceItems(engine({ flight: { ...flight, approach_cleared: true } }))
    expect(cleared.find((item) => item.value === 'ILS 01L')?.label).toBe('Cleared')
    expect(clearanceItems(engine({ flight: { holding_for_traffic: true } }))[0]).toEqual({
      label: 'Held',
      value: 'for traffic',
      tone: 'alert'
    })
    const trouble = { emergency: 'mayday', trouble: 'engine failure', minimum_fuel: true, radio_failure: true }
    expect(clearanceItems(engine({ flight: { ...flight, ...trouble } })).slice(0, 3)).toEqual([
      { label: 'mayday', value: 'engine failure', tone: 'alert' },
      { label: 'Radio', value: 'failure', tone: 'alert' },
      { label: 'Fuel', value: 'minimum', tone: 'alert' }
    ])
    expect(clearanceItems(null)).toEqual([])
  })
})

describe('an approach as it is written', () => {
  it('joins the letters that are spelled out and leaves out the word runway', () => {
    expect(approachLabel('I L S runway 01L')).toBe('ILS 01L')
    expect(approachLabel('R NAV Z runway 21')).toBe('RNAV Z 21')
    expect(approachLabel('visual approach runway 27')).toBe('visual approach 27')
  })
})
