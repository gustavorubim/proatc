import { type ControllerStep, STEP_LABEL } from './layout'

/** The controllers of the flight across the top: the ones left, the one tuned, the one to call next. */
export function ControllerRail({ steps }: { steps: ControllerStep[] }) {
  if (steps.length === 0) return null
  return (
    <ol className="rail" aria-label="Controllers on this flight">
      {steps.map((step, index) => (
        <li key={`${index}${step.name}`} className={`rail-step rail-${step.state}`}>
          <div className="rail-name">
            <span>{step.name}</span>
            <span className="mono">{step.mhz}</span>
          </div>
          <div className="rail-state">{STEP_LABEL[step.state]}</div>
        </li>
      ))}
    </ol>
  )
}

/** The same controllers down a card, one under the other. */
export function ControllerTimeline({ steps }: { steps: ControllerStep[] }) {
  return (
    <section className="card">
      <div className="eyebrow">Your controllers</div>
      {steps.length === 0 ? (
        <div className="muted">The controllers you speak to are listed here, in order.</div>
      ) : (
        <ol className="timeline">
          {steps.map((step, index) => (
            <li key={`${index}${step.name}`} className={`timeline-step timeline-${step.state}`}>
              <span className="timeline-dot" />
              <div>
                <div className="timeline-name">
                  <span>{step.name}</span>
                  <span className="mono">{step.mhz}</span>
                </div>
                <div className="timeline-state">{STEP_LABEL[step.state]}</div>
              </div>
            </li>
          ))}
        </ol>
      )}
    </section>
  )
}
