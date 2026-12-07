import type { EngineState } from '../../shared/protocol'

/**
 * What the plan card says about navigation data (airac.py): the AIRAC cycle the plan was made on, marked when
 * the sim's data is from another one, and then the engine's sentence about it. Nothing for a plan that does not
 * say its cycle (one typed in by hand).
 */
export function planAirac(
  engine: EngineState | null
): { cycle: string; differs: boolean; hint: string; warning: string } | null {
  const cycle = engine?.plan?.airac
  if (!cycle) return null
  const sim = engine?.navdata?.cycle ?? ''
  const differs = sim !== '' && sim !== cycle
  const hint = differs
    ? `The sim's navigation data is AIRAC ${sim}`
    : sim
      ? "The sim's navigation data is from the same cycle"
      : 'The navigation data cycle this plan was made on'
  return { cycle, differs, hint, warning: engine?.navdata?.warning ?? '' }
}

/** A line of its own under the route: the card is too narrow for one more chip beside the cruise level. */
export function PlanCycle({ engine }: { engine: EngineState | null }) {
  const airac = planAirac(engine)
  if (!airac) return null
  return (
    <div className={`plan-cycle mono${airac.differs ? ' plan-cycle-differs' : ''}`} title={airac.hint}>
      AIRAC {airac.cycle}
    </div>
  )
}

export function PlanWarning({ engine }: { engine: EngineState | null }) {
  const warning = planAirac(engine)?.warning
  return warning ? (
    <div className="plan-warning" role="note">
      {warning}
    </div>
  ) : null
}
