import { useState } from 'react'
import type { Command, EngineState, PlanFiles } from '../../shared/protocol'
import { formatLevel } from './layout'
import { PlanCycle, PlanWarning } from './PlanAirac'
import type { PlanTab } from './PlanDialog'
import { PlanFileForm } from './PlanFileForm'
import { type PlanFrom, rememberPlanFrom, savedPlanFrom, whenSaved } from './planFiles'
import { RulesChoice } from './RulesChoice'

/** Where the plan shown came from, after its title. */
const PLAN_SOURCE: Record<string, string> = {
  simbrief: ' · SimBrief',
  file: ' · from a file',
  clearance: ' · from the clearance'
}

const FROM: { id: PlanFrom; label: string }[] = [
  { id: 'simbrief', label: 'SimBrief' },
  { id: 'file', label: 'Plan file' },
  { id: 'hand', label: 'By hand' }
]

interface Props {
  engine: EngineState | null
  files: PlanFiles | null
  send: (command: Command) => void
  onOpen: (tab: PlanTab) => void
}

/** The flight plan, or the three ways to give one. */
export function PlanCard({ engine, files, send, onOpen }: Props) {
  const plan = engine?.plan
  const [user, setUser] = useState('')
  const [destination, setDestination] = useState('')
  const [cruise, setCruise] = useState('')
  const [route, setRoute] = useState('')
  const [from, setFrom] = useState<PlanFrom>(savedPlanFrom)
  const saved = engine?.simbrief_user ?? ''
  const ready = Boolean(engine?.ready)

  if (plan) {
    return (
      <section className="card">
        <div className="eyebrow">
          Flight plan{PLAN_SOURCE[plan.source ?? ''] ?? ''}
          <button className="link" onClick={() => send({ cmd: 'clear_plan' })}>
            clear
          </button>
        </div>
        <div className="route-ends">
          <span className="mono">{plan.origin ?? '····'}</span>
          <span className="arrow">→</span>
          <span className="mono">{plan.destination}</span>
          {plan.cruise_ft ? <span className="chip">{formatLevel(plan.cruise_ft)}</span> : null}
        </div>
        {plan.route && <div className="route mono">{plan.route}</div>}
        <RulesChoice engine={engine} send={send} />
        <PlanCycle engine={engine} />
        <PlanWarning engine={engine} />
        {plan.not_found?.length ? (
          <div className="plan-warning" role="note">
            Not found in the sim’s navigation data and left out of the route: {plan.not_found.join(', ')}
          </div>
        ) : null}
        {plan.saved_again && (
          <div className="plan-warning" role="note">
            {plan.saved_again.name} was saved again ({whenSaved(plan.saved_again.saved)}).{' '}
            <button
              className="link"
              onClick={() => plan.saved_again && send({ cmd: 'plan_file', file: plan.saved_again.file, cruise: '' })}
            >
              load it again
            </button>
          </div>
        )}
        {(plan.briefing || plan.charts) && (
          <div className="plan-open">
            {plan.briefing && (
              <button
                className="ghost"
                title="Times, fuel, waypoints and weather, from SimBrief"
                onClick={() => onOpen('overview')}
              >
                Open plan
              </button>
            )}
            {plan.charts && (
              <button
                className="ghost"
                title="The FAA's charts of the airports of this flight in the United States"
                onClick={() => onOpen('charts')}
              >
                Charts
              </button>
            )}
          </div>
        )}
      </section>
    )
  }
  return (
    <section className="card">
      <div className="eyebrow">Flight plan</div>
      <div className="segmented plan-from" role="radiogroup" aria-label="Flight plan from">
        {FROM.map((each) => (
          <button
            key={each.id}
            type="button"
            role="radio"
            aria-checked={from === each.id}
            className={from === each.id ? 'on' : ''}
            onClick={() => setFrom(each.id)}
          >
            {each.label}
          </button>
        ))}
      </div>
      {from === 'file' && (
        <PlanFileForm
          engine={engine}
          files={files}
          send={send}
          onElsewhere={window.proatc?.choosePlan}
          onLoad={() => rememberPlanFrom('file')}
        />
      )}
      {from === 'hand' && (
        <form
          className="plan-form"
          onSubmit={(event) => {
            event.preventDefault()
            if (!destination.trim()) return
            send({ cmd: 'plan', destination, cruise, route })
            rememberPlanFrom('hand')
          }}
        >
          <input
            placeholder="Destination, e.g. LFPG"
            value={destination}
            onChange={(e) => setDestination(e.target.value)}
          />
          <input placeholder="Cruise, e.g. FL360" value={cruise} onChange={(e) => setCruise(e.target.value)} />
          <input
            placeholder="Route, e.g. WLDKT4.HOTTT J50 PXR (optional)"
            value={route}
            onChange={(e) => setRoute(e.target.value)}
          />
          <RulesChoice engine={engine} send={send} planned={Boolean(destination.trim())} />
          <div className="row">
            <span />
            <button type="submit" className="primary" disabled={!ready || !destination.trim()}>
              Set
            </button>
          </div>
        </form>
      )}
      {from === 'simbrief' && (
        <form
          className="plan-form"
          onSubmit={(event) => {
            event.preventDefault()
            send({ cmd: 'simbrief', user: user.trim() || saved })
            rememberPlanFrom('simbrief')
          }}
        >
          <input
            placeholder={saved ? `SimBrief user (${saved})` : 'SimBrief username or pilot ID'}
            value={user}
            onChange={(e) => setUser(e.target.value)}
          />
          <div className="row">
            <span />
            <button type="submit" className="primary" disabled={!ready || !(user.trim() || saved)}>
              Load from SimBrief
            </button>
          </div>
        </form>
      )}
      {from === 'simbrief' && <RulesChoice engine={engine} send={send} />}
    </section>
  )
}
