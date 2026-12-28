import { describe, expect, it } from 'vitest'
import type { EngineState } from '../../shared/protocol'
import { controllers, MAX_CONTACTS, savedLayout, withContact, type Contact } from './layout'

const engine = (over: Record<string, unknown>): EngineState => over as unknown as EngineState

const tuned = (callsign: string, mhz: string, kind = 'tower') => ({
  mhz,
  station: { callsign, kind, airport: 'EGLL', distance_nm: 1 }
})

const SPOKEN: Contact[] = [
  { station: 'Heathrow Delivery', mhz: '121.980' },
  { station: 'Heathrow Ground', mhz: '121.705' }
]

describe('the layout of the window', () => {
  it('is the panels until the other is chosen, and where nothing can be kept', () => {
    expect(savedLayout()).toBe('panels')
  })
})

describe('the controllers heard from', () => {
  it('are kept in order, the same one never twice in a row', () => {
    let contacts = withContact([], 'Heathrow Delivery', '121.980')
    contacts = withContact(contacts, 'Heathrow Delivery', '121.980')
    contacts = withContact(contacts, 'Heathrow Ground', null)
    expect(contacts).toEqual([
      { station: 'Heathrow Delivery', mhz: '121.980' },
      { station: 'Heathrow Ground', mhz: null }
    ])
  })

  it('take the frequency once it is known, and keep it', () => {
    const known = withContact(withContact([], 'Heathrow Ground', null), 'Heathrow Ground', '121.705')
    expect(known).toEqual([{ station: 'Heathrow Ground', mhz: '121.705' }])
    expect(withContact(known, 'Heathrow Ground', null)).toBe(known)
  })

  it('are no more than a flight shows', () => {
    let contacts: Contact[] = []
    for (let index = 0; index < MAX_CONTACTS + 5; index++) contacts = withContact(contacts, `Centre ${index}`, null)
    expect(contacts).toHaveLength(MAX_CONTACTS)
    expect(contacts[contacts.length - 1]!.station).toBe(`Centre ${MAX_CONTACTS + 4}`)
  })
})

describe('the controllers of the flight', () => {
  it('are the ones left, then the one tuned', () => {
    const steps = controllers(SPOKEN, engine({ radio: tuned('Heathrow Tower', '118.505'), flight: {} }))
    expect(steps.map((step) => [step.name, step.mhz, step.state])).toEqual([
      ['Heathrow Delivery', '121.980', 'done'],
      ['Heathrow Ground', '121.705', 'done'],
      ['Heathrow Tower', '118.505', 'here']
    ])
  })

  it('name the frequency the flight was told to call next, from the airport or the centre', () => {
    const airport = { frequencies: [{ mhz: '118.505', kind: 'tower', label: 'Heathrow Tower', tuned: false }] }
    const radio = tuned('Heathrow Ground', '121.705', 'ground')
    const next = (flight: object, more: object = {}) =>
      controllers(SPOKEN, engine({ radio, airport, flight, ...more })).filter((step) => step.state === 'next')
    expect(next({ next_frequency: '118.505' })).toEqual([{ name: 'Heathrow Tower', mhz: '118.505', state: 'next' }])
    expect(
      next({ next_frequency: '135.180' }, { centre: { mhz: '135.180', callsign: 'London Control', tuned: false } })
    ).toEqual([{ name: 'London Control', mhz: '135.180', state: 'next' }])
    expect(next({ next_frequency: '124.000' })).toEqual([{ name: 'Next frequency', mhz: '124.000', state: 'next' }])
    // Once tuned it is where the flight is, not where it is going.
    expect(next({ next_frequency: '121.705' })).toEqual([])
  })

  it('count the one tuned once, though it has spoken already', () => {
    const steps = controllers(SPOKEN, engine({ radio: tuned('Heathrow Ground', '121.705', 'ground'), flight: {} }))
    expect(steps.map((step) => [step.name, step.state])).toEqual([
      ['Heathrow Delivery', 'done'],
      ['Heathrow Ground', 'here']
    ])
  })

  it('do not take an ATIS for a controller, and guess no one before the first call', () => {
    expect(controllers([], engine({ radio: tuned('Heathrow ATIS', '128.080', 'atis'), flight: {} }))).toEqual([])
    expect(controllers([], null)).toEqual([])
  })

  it('show the last few of a long flight', () => {
    const many = Array.from({ length: 9 }, (_, index) => ({ station: `Centre ${index}`, mhz: null }))
    const steps = controllers(many, engine({ radio: tuned('Tampa Approach', '118.800', 'approach'), flight: {} }))
    expect(steps.map((step) => step.name)).toEqual(['Centre 5', 'Centre 6', 'Centre 7', 'Centre 8', 'Tampa Approach'])
  })
})
