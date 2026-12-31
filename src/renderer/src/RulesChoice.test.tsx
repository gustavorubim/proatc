import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import type { EngineState } from '../../shared/protocol'
import { RulesChoice } from './RulesChoice'

const draw = (flight: EngineState['flight'], planned = false): string =>
  renderToStaticMarkup(
    <RulesChoice engine={{ flight } as unknown as EngineState} send={() => undefined} planned={planned} />
  )

describe('IFR or VFR', () => {
  it('is a choice until a controller has cleared the flight, and shows what it is taken for', () => {
    const page = draw({ rules_taken: 'VFR' })
    expect(page).toContain('role="radiogroup"')
    expect(page).toMatch(/aria-checked="false"[^>]*>IFR</)
    expect(page).toMatch(/aria-checked="true"[^>]*>VFR</)
  })

  it('is what the clearance says from then on, with nothing to press', () => {
    const page = draw({ flight_rules: 'IFR' })
    expect(page).toContain('IFR')
    expect(page).not.toContain('<button')
  })

  it('shows what the flight will be with the plan being typed, and keeps to what was chosen', () => {
    expect(draw({ rules_taken: 'VFR' }, true)).toMatch(/aria-checked="true"[^>]*>IFR</)
    expect(draw({ rules_taken: 'VFR', rules_said: 'VFR' }, true)).toMatch(/aria-checked="true"[^>]*>VFR</)
    expect(draw({ flight_rules: 'VFR' }, true)).not.toContain('<button')
  })

  it('is not there with no flight', () => {
    expect(draw(null)).toBe('')
  })
})
