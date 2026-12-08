import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import type { EngineState } from '../../shared/protocol'
import { ControllerRail, ControllerTimeline } from './Controllers'
import { FlightStrip, stripAlert, stripCells } from './FlightStrip'

const engine = (over: Record<string, unknown>): EngineState => over as unknown as EngineState

const CLEARED = engine({
  aircraft: { callsign: 'N123AB', aircraft_type: 'A20N' },
  flight: {
    phase: 'holding point',
    flight_rules: 'IFR',
    assigned_squawk: '4521',
    assigned_runway: '27R',
    sid: 'DET2J',
    cleared_altitude_ft: 6000,
    hold_short: '27R'
  },
  plan: { origin: 'EGLL', destination: 'LFPG', cruise_ft: 23000 }
})

describe('the flight strip', () => {
  it('has the flight’s own cells from the start, with a dash until they are known', () => {
    expect(stripCells(null)).toEqual([
      { label: 'Callsign', value: '—' },
      { label: 'Type', value: '—' },
      { label: 'Cleared', value: '—' },
      { label: 'Squawk', value: '—' },
      { label: 'Runway', value: '—' }
    ])
  })

  it('fills in from the plan and the clearances', () => {
    expect(stripCells(CLEARED).map((cell) => `${cell.label} ${cell.value}`)).toEqual([
      'Callsign N123AB',
      'Type A20N',
      'From EGLL',
      'To LFPG',
      'SID DET2J',
      'Cleared 6,000 ft',
      'Squawk 4521',
      'Runway 27R',
      'Cruise FL230'
    ])
  })

  it('gives the level as the controller said it', () => {
    const level = engine({ flight: { cleared_altitude_ft: 15000, cleared_level: '15,000 ft' } })
    expect(stripCells(level).find((cell) => cell.label === 'Cleared')?.value).toBe('15,000 ft')
  })

  it('says whether the approach is cleared or only to be expected, and the frequency to call next', () => {
    const expected = engine({ flight: { approach: 'I L S runway 01L', next_frequency: '118.800' } })
    const cells = stripCells(expected).map((cell) => `${cell.label} ${cell.value}`)
    expect(cells).toContain('Approach ILS 01L (expect)')
    expect(cells).toContain('Next 118.800')
    const cleared = engine({ flight: { approach: 'I L S runway 01L', approach_cleared: true } })
    expect(stripCells(cleared).map((cell) => cell.value)).toContain('ILS 01L')
    expect(stripAlert(engine({ flight: { holding_for_traffic: true } }))).toBe('HELD FOR TRAFFIC')
  })

  it('says first what must not be missed', () => {
    expect(stripAlert(CLEARED)).toBe('HOLD SHORT 27R')
    expect(stripAlert(engine({ flight: { hold_short: '27R', emergency: 'mayday' } }))).toBe('MAYDAY')
    expect(stripAlert(engine({ flight: { holding: 'BIG' } }))).toBe('HOLD BIG')
    expect(stripAlert(engine({ flight: { phase: 'cruise' } }))).toBe('')
  })

  it('is drawn with the phase at its head, and before any flight', () => {
    const page = renderToStaticMarkup(<FlightStrip engine={CLEARED} />)
    expect(page).toContain('<label>holding point</label><span>HOLD SHORT 27R</span>')
    expect(page).toContain('class="fstrip-head alert"')
    expect(renderToStaticMarkup(<FlightStrip engine={null} />)).toContain('<label>no flight</label>')
  })
})

describe('the controllers, drawn', () => {
  const steps = [
    { name: 'Heathrow Ground', mhz: '121.705', state: 'done' as const },
    { name: 'Heathrow Tower', mhz: '118.505', state: 'here' as const },
    { name: 'London Control', mhz: '135.180', state: 'next' as const }
  ]

  it('are a row across the top that is not there before the first', () => {
    const page = renderToStaticMarkup(<ControllerRail steps={steps} />)
    expect(page.match(/class="rail-step rail-(done|here|next)"/g)).toHaveLength(3)
    expect(page).toContain('You are here')
    expect(renderToStaticMarkup(<ControllerRail steps={[]} />)).toBe('')
  })

  it('are a list down a card that says what it is for while it is empty', () => {
    expect(renderToStaticMarkup(<ControllerTimeline steps={steps} />)).toContain('class="timeline-step timeline-next"')
    expect(renderToStaticMarkup(<ControllerTimeline steps={[]} />)).toContain('are listed here')
  })
})
