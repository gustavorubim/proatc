import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import type { EngineState } from '../../shared/protocol'
import { PlanCycle, planAirac, PlanWarning } from './PlanAirac'

const engine = (over: Record<string, unknown>): EngineState => over as unknown as EngineState

const SIM = { cycle: '2612', from: '2026-11-26', to: '2026-12-23', current: '2612', behind: 0, source: 'custom' }
const WARNING =
  "This flight plan was made on AIRAC 2613, newer than the sim's navigation data (AIRAC 2612). A waypoint or a " +
  'procedure in the plan can be missing or different in the sim.'

describe('the plan card and the navigation data cycle', () => {
  it('says nothing for a plan that does not say its cycle', () => {
    const typed = engine({ plan: { destination: 'LFPG' }, navdata: { ...SIM, plan: '', warning: '' } })
    expect(planAirac(typed)).toBeNull()
    expect(renderToStaticMarkup(<PlanCycle engine={typed} />)).toBe('')
    expect(renderToStaticMarkup(<PlanWarning engine={typed} />)).toBe('')
    expect(planAirac(null)).toBeNull()
  })

  it('shows the plan’s cycle, unmarked when the sim’s data is from the same one', () => {
    const same = engine({
      plan: { destination: 'LFPG', airac: '2612' },
      navdata: { ...SIM, plan: '2612', warning: '' }
    })
    const chip = renderToStaticMarkup(<PlanCycle engine={same} />)
    expect(chip).toContain('AIRAC 2612')
    expect(chip).not.toContain('plan-cycle-differs')
    expect(chip).toContain('from the same cycle')
    expect(renderToStaticMarkup(<PlanWarning engine={same} />)).toBe('')
  })

  it('marks the cycle and shows the engine’s sentence when the sim’s data is from another one', () => {
    const other = engine({
      plan: { destination: 'LFPG', airac: '2613' },
      navdata: { ...SIM, plan: '2613', warning: WARNING }
    })
    const chip = renderToStaticMarkup(<PlanCycle engine={other} />)
    expect(chip).toContain('plan-cycle-differs')
    expect(chip).toContain('AIRAC 2613')
    expect(chip).toContain('navigation data is AIRAC 2612')
    const warning = renderToStaticMarkup(<PlanWarning engine={other} />)
    expect(warning).toContain('plan-warning')
    expect(warning).toContain('newer than the sim')
  })

  it('shows the plan’s cycle alone when the sim’s data does not say its own', () => {
    const unknown = engine({ plan: { destination: 'LFPG', airac: '2612' }, navdata: null })
    expect(planAirac(unknown)).toEqual({
      cycle: '2612',
      differs: false,
      hint: 'The navigation data cycle this plan was made on',
      warning: ''
    })
    const undated = engine({
      plan: { destination: 'LFPG', airac: '2612' },
      navdata: { ...SIM, cycle: '', plan: '2612', warning: '' }
    })
    expect(planAirac(undated)?.differs).toBe(false)
  })
})
